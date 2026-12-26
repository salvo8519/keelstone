# 0006. Durable agent turns

Status: Proposed. Issue: #73.

## Context

A turn of the agent runs today as an asyncio task inside the WebSocket handler
(`app/services/agent_session.py`, `app/api/routes/v1/agent.py`). The turn lives and dies with
the connection:

- A disconnect cancels the turn (`AgentSession.shutdown`). A page reload, a network change or a
  restart of the API replica loses the answer, and the tokens already spent are still billed.
- A clarifying question waits on a future in memory for `AGENT_ASK_USER_TIMEOUT_SECONDS`
  (600 seconds). It cannot be answered from another connection, and it holds the turn open.
- LangGraph and Deep Agents keep their state in a `MemorySaver` created per connection, with a
  random thread id. A tool approval is lost with the connection.
- No other process can read a turn. An SSE endpoint for API keys, a second API replica and the
  channel bots (not rendered today) have nothing to subscribe to. The ingestion status already
  crosses processes with Redis pub/sub and SSE (`app/services/rag_status.py`), without replay.

Decision record 0002 fixed the wire format (AG-UI, sequence numbers, Redis Streams). It is
accepted and not yet implemented: the WebSocket still sends the upstream event names and
`ag-ui-protocol` is not installed. Block F (#73) requires resumable streams, an SSE endpoint
for API keys and a time budget per turn. The frontend has no chat screen yet.

Facts verified on a project rendered from `main` (versions locked at the dependency cutoff):

- Taskiq 0.13.0 with taskiq-redis 1.2.4: the broker is a list read with `BRPOP`
  (`PollingListQueueBroker`). A message taken by a worker that dies is lost. Celery runs with
  `task_acks_late` and `task_reject_on_worker_lost`; ARQ retries a job whose worker stopped.
  The three backends do not give the same delivery guarantee.
- Pydantic AI 2.82.0: a tool raises `CallDeferred(kind="question")` or `ApprovalRequired`, the
  run ends with a `DeferredToolRequests` output, and a later run continues with
  `message_history` and `deferred_tool_results`. `ModelMessagesTypeAdapter` serializes the
  message history. The AG-UI adapter is in `pydantic_ai.ui.ag_ui`.
- LangGraph 1.3.4 with langgraph-checkpoint 4.4.1, Deep Agents 0.7.53: `interrupt()` and
  `Command(resume=...)` need a checkpointer. `langgraph-checkpoint-postgres` 3.3.0 resolves at
  the cutoff; it uses psycopg 3, creates its own tables with `setup()`, and offers
  `adelete_thread`.
- Sessions per event loop (`LoopSessions`, `declare_home_loop`), turn admission with budget and
  quota (`usage_limits.admit_turn`, `turn_starts`) and metering per model call
  (`usage_metering.metered_turn`) exist and are kept.

## Options

1. **Keep the turn in the API process and detach it from the connection.** The task survives a
   disconnect, and events go through Redis. A restart or a deploy of the API still kills every
   running turn, a replica cannot be drained, and waits stay in memory.
2. **A durable job per turn, with a live event stream.** The turn is a row in PostgreSQL and a
   task on a dedicated queue; the worker writes events to a Redis Stream; every transport is a
   subscriber.
3. **A durable execution engine** (Temporal, DBOS, Hatchet or Prefect, which Pydantic AI
   supports in `pydantic_ai.durable_exec`). It replays a run after a crash, but adds a service
   or a second task system to every generated project, and covers one framework.
4. **Polling the job resource of block C.** Durable, but the answer arrives in steps, not
   token by token, which the interactive lane of the roadmap excludes.

## Decision

Option 2. The turn is durable; what the user sees is still a stream. The database holds the
state and the result, the queue is only a transport, and the Redis Stream is only a view.

### Execution

- **A turn resource.** A new table `agent_turns` (migration range `k0050`-`k0059`, reserved
  here for block F) holds one row per turn: organization, conversation, principal (user, or API
  key with its lineage; the administrator's session for an impersonation), status, attempt,
  lease expiry, last sequence number, idempotency key, turn options (model, effort, knowledge
  bases, language), trace context, wait data, error code and timestamps. Its id is the turn id
  of logs, spans, `turn_starts` and usage events, and the `runId` of 0002.
- **Tenancy.** The table is under row level security. A principal reads a turn when it may read
  its conversation (`conversation_access`, which already covers shares and key lineages). The
  application login only reads: every write is made by the turn service in a system session
  with a reason, after the service has authorized the caller, as for `turn_starts`. A request
  cannot forge a status or a principal.
- **Admission and enqueue.** The order of today is kept: rate limit, then one transaction that
  checks membership and access, stores the prompt, admits the turn by budget and quota and now
  also inserts the turn as `queued`. After the commit the API sends a task that carries the
  turn id and nothing else. The row is the outbox: if the API stops between the commit and the
  send, the sweep sends the task again.
- **A dedicated queue.** Turns run on the queue `agent_turns` of the chosen task backend,
  served by its own worker process, so ingestion, synchronization and e-mail never delay a
  chat and are never starved by one. Taskiq: a second broker instance on its own list. Celery:
  a routed queue and a worker started for it. ARQ: a second worker class with its own queue
  name. The runner is one function in the service layer; the three registrations stay thin.
- **Idempotency and delivery.** Delivery is at least once and execution at most once per
  attempt. A worker claims a turn with one conditional update (`queued` to `running`, attempt
  plus one, a lease of 30 seconds renewed every 10). A duplicate task finds nothing to claim and
  ends. The guarantee comes from the database, so it is the same on the three backends. A
  client may send an idempotency key (`Idempotency-Key` on HTTP, `client_turn_id` on the
  WebSocket); a repeated submission returns the same turn. A conversation has at most one turn
  that is not terminal (a partial unique index); a second prompt is refused with
  `turn_in_progress`.
- **State machine.** Terminal states are `completed`, `failed` and `cancelled`.

| From | To | When |
| --- | --- | --- |
| `queued` | `running` | A worker claims the turn |
| `queued` | `failed` (`turn_not_started`) | Not claimed within the queue timeout; the turn start is withdrawn |
| `queued` | `cancelled` | Stopped before a worker claimed it; the turn start is withdrawn |
| `running` | `completed` | The answer and its tool calls are stored |
| `running` | `waiting_for_user` | The run ended with questions or approvals; its state is stored |
| `running` | `failed` | An error, the time budget (`turn_timeout`), or a lease that expired after events were published (`turn_interrupted`) |
| `running` | `queued` | The lease expired before any event was published, and fewer than three attempts were made |
| `running` | `cancelled` | The stop control |
| `waiting_for_user` | `queued` | An answer was accepted: the continuation |
| `waiting_for_user` | `cancelled` | The stop control, or the wait expired (`ask_user_timeout`) |

- **Worker crash and deploy.** A worker that receives a termination signal stops claiming and
  lets its turns run for a grace period; a turn still running after it ends as
  `turn_interrupted`. A worker that dies leaves a lease that expires; the sweep (a scheduled
  task, every 30 seconds) applies the table above. A turn that already published events is not
  run again by the system: a second run would repeat tool calls with effects and bill the same
  answer twice. The client receives a stable, retryable error and the user sends the prompt
  again. The text produced before the failure is stored (see Events).
- **Time budget.** `AGENT_TURN_TIME_BUDGET_SECONDS` bounds the time a turn spends running;
  time spent waiting for the user does not count. The worker enforces it and the task limit of
  the backend is the budget plus a margin. A tool that can exceed the budget starts a job of
  block C and returns its id (roadmap, unchanged).
- **Rejected.** A Redis Stream broker for Taskiq (`RedisStreamBroker`): it redelivers, but only
  on Taskiq, and it cannot cover the gap between commit and send. The transactional outbox as
  the transport: a second hop before the first token.

### Events

- **Protocol.** The events are those of 0002 (AG-UI, Keelstone custom events). The worker is
  the only writer of a turn's stream, `agent:turn:<organization>:<turn>:events`.
- **Sequence numbers.** The sequence number is the id of the stream entry (`<n>-0`), counted
  from 1 for the whole turn, continuations included. Redis refuses an id that is not greater
  than the last one, so a worker that lost its lease cannot write into the stream of its
  successor. The last number is copied to the turn row at each state change.
- **Delta batching.** Consecutive text, thinking and tool argument deltas of the same part are
  joined into one event, flushed every 50 milliseconds, at 2,000 characters, or before any
  other event. Batching joins and never drops or cuts: the concatenation of the deltas equals
  the stored text, and a test asserts it. A turn writes at most 20 delta events a second.
- **Retention.** A stream is not trimmed while its turn is not terminal; its size is bounded by
  the time budget and the batching rate. It expires as a whole: 15 minutes after a terminal
  state, at the end of the wait for a waiting turn. This refines 0002, which kept events for
  the time budget only. A subscriber that asks for a stream that no longer exists, or that
  Redis lost, receives `keelstone.resync` and reloads the conversation from the API.
- **Persisted or streamed.** PostgreSQL holds what must survive: the prompt (before the turn
  is queued), the turn row, the final answer with its tool calls, thinking and citations, the
  wait data, and usage events. A turn that fails or is stopped stores the text it produced as
  an incomplete message linked to the turn, so a reload shows what the user already read and
  paid for. Deltas and lifecycle events are only streamed. If Redis is unavailable the turn
  still completes and stores its answer; only the live view is lost.
- **Logs.** Logs and spans carry the turn id, sequence numbers, event types, counts, durations
  and error codes, never text, arguments or answers. The task message carries no content.

### Delivery

- **Subscribers.** The WebSocket and the SSE endpoint read the stream from Redis, so any API
  replica serves any turn and no sticky session is needed. A subscriber gets the events after
  its last sequence number, then the live ones. The server ends a subscription after a
  terminal event or a wait event.
- **Resume.** SSE: the event id is the sequence number and a reconnect sends `Last-Event-ID`.
  WebSocket: a `subscribe` frame with the turn id and the last sequence number. The client
  drops an event whose number it already has.
- **Endpoints.** `POST /conversations/{id}/turns` creates a turn: `202` with the turn resource,
  or the event stream itself when the client accepts `text/event-stream`.
  `GET /turns/{id}/events` subscribes, `GET /turns/{id}` reads the status,
  `POST /turns/{id}/cancel` and `POST /turns/{id}/answers` are the return channel over HTTP.
- **Authorization.** A subscription is checked when it opens and every 30 seconds, as the
  ingestion stream is (0003): the session or the API key is in force, the organization is the
  active one, and the principal may read the conversation. An API key needs `agent:run` to
  create a turn and `conversations:read` to subscribe, and reaches only the turns of its
  lineage. The stream key is never taken from the client. The worker binds the principal of
  the turn row (`bind_user`, `bind_organization`, `bind_service`) before it runs, so tools read
  under the same row level security as a request, and it checks again at the claim and at each
  continuation that the member or the key is still in force.
- **Capacity.** A subscriber holds one blocking Redis connection from a pool of its own, with a
  cap per process; above the cap a subscription is refused with `503` and `Retry-After`. One
  multiplexed reader per process is the next step if load tests reach the cap.

### Waits

A question to the user and a tool approval end the job. The turn becomes `waiting_for_user`,
its state is stored, and no worker and no connection is held. The answer is authorized like a
turn (membership, access, key scopes), stored, and enqueues a continuation of the same turn. A
wait expires after `AGENT_WAIT_EXPIRES_SECONDS`.

| Framework | Wait | How the state is stored |
| --- | --- | --- |
| Pydantic AI | Questions and approvals | Deferred tools of the library. `ask_user` raises `CallDeferred(kind="question")`, a guarded tool raises `ApprovalRequired`; the run ends with `DeferredToolRequests`. The message history (`ModelMessagesTypeAdapter`) and the pending calls are stored on the turn row; the continuation passes `message_history` and `deferred_tool_results` |
| LangGraph | Questions | `interrupt()` and `Command(resume=...)` with `AsyncPostgresSaver` (`langgraph-checkpoint-postgres`) in place of `MemorySaver`. LangGraph runs the interrupted node again from its start, so the code before `interrupt()` has no effect of its own |
| Deep Agents | Approvals (`interrupt_on`) | The same checkpointer; the decisions of today's `resume` frame become the answer of the wait |
| LangChain, Pydantic Deep (experimental) | None | Turns run as jobs and stream. No durable wait in 0.2.0; the documentation says so |

The checkpoint thread is the turn, not the conversation: the history still comes from the
conversation's messages, and the checkpoint and the stored message history are deleted when
the turn is terminal. The checkpoint tables are created by the library's own migrations, run
from an Alembic migration, in a schema of their own that the application login cannot reach;
the worker reads them in a system session for a turn it has claimed. Writing a checkpointer on
SQLAlchemy was rejected: the library's is maintained upstream.

### Cancellation

The stop control sets `cancel_requested_at` on the turn row and publishes on a Redis channel.
The worker that runs the turn listens to the channel and reads the flag at every lease
renewal, so a stop takes effect at once in the normal case and within 10 seconds without
Redis. The worker then cancels the run between two events, writes the terminal event and
stores the partial answer. Model calls made before the stop are billed; a call stopped while
streaming is estimated, as today. A turn stopped before any model call is withdrawn from the
daily quota; any other stopped turn counts as one.

### Metering, budgets and rate limits

Unchanged in place and meaning. Rate limits are checked by the API before admission. Budget
and quota admit the turn and record one turn start, in the transaction of the prompt. Model
calls are metered in the worker, under the turn id. A continuation is the same turn: it
records no second start and its calls add to the same turn. A turn is counted once whatever
the number of attempts, waits and subscribers.

### Migration

- **WebSocket.** `/ws/agent` keeps its path, authentication and close codes. A `message` frame
  now admits a turn and subscribes to it; a disconnect no longer stops the turn. Server events
  become AG-UI, as 0002 decided. Client frames: `message`, `subscribe`, `stop`,
  `ask_user_response`, and `tool_decisions` in place of the Deep Agents `resume`, whose name
  would be confused with resuming a stream.
- **Compatibility.** The generated frontend has no chat client, so nothing in the template
  breaks. A project that wrote its own client against the upstream events changes it once; the
  release notes carry a table from the old events to the new ones. No compatibility layer is
  shipped: it would keep two protocols alive for clients that do not exist in the template.
- **Order.** A framework moves to the durable runner in its own slice; until then it keeps the
  path of today, and the documentation of the release lists what each framework supports.
- **The chat screen of block F** consumes one client module (`frontend/src/lib`): it creates a
  turn, subscribes, reconnects with the last sequence number, and exposes the turn status
  (`queued`, `running`, `waiting_for_user`, terminal) to the components. The channel bots, when
  they are rendered, create turns through the same service and read the same stream.

## Threat model additions

| Threat | Mitigation | Test |
| --- | --- | --- |
| A subscriber reads a turn of another organization, conversation or key | Authorization from the database on subscribe and every 30 seconds; the stream key is built by the server | A member of another organization, a member without access and a key of another lineage get `404` |
| A request forges a turn, a status or a principal | The application login only reads `agent_turns`; the task carries the id only | The application login cannot insert or update a turn |
| A forged or repeated answer continues a turn | The answer is authorized like a turn and accepted once, by a conditional update on `waiting_for_user` | A second answer and an answer from another member are refused |
| A worker acts with more rights than the caller | The principal is bound from the turn row; member and key are checked at the claim and at each continuation | A key revoked while the turn is queued runs no model call |
| Conversation content in Redis | Streams expire; Redis is private and authenticated as today; no content in logs or task messages | The log trap test runs over a whole turn |

## Slices

Each slice is one pull request of about 800 changed lines at most. Recorded model responses are
used everywhere; no slice needs a real model in the pull request gate.

| # | Slice and goal | Acceptance criteria and tests | Depends on | Tier |
| --- | --- | --- | --- | --- |
| 1 | Turn resource: `agent_turns`, policies, repository, state transitions | Every transition of the table and no other; one turn in progress per conversation; idempotency key returns the same turn. PostgreSQL tests: cross-organization and cross-lineage reads refused, application login cannot write, two concurrent claims give one winner | 0006 accepted | Security |
| 2 | Event log: writer, reader, sequence numbers, batching, expiry | Joined deltas equal the full text (property test); a stale writer is refused; replay after a number; `keelstone.resync` after expiry and after a Redis restart | None | Substantial |
| 3 | Runner on the dedicated queue, Pydantic AI: claim, lease, principal, time budget, AG-UI events, stored result; registration on Taskiq, Celery and ARQ | A turn started through the service completes in a worker with its events and its message; a duplicate task runs nothing; usage is written before the terminal state. Failure injection: worker killed mid-turn ends as `turn_interrupted` with the partial text; killed before the first event is run again once | 1, 2 | Security |
| 4 | Recovery and deployment: the sweep, graceful shutdown, the turn worker in Compose and Kubernetes | A queued turn whose task was lost is sent again; a turn never claimed fails and its start is withdrawn; a worker stopped during a deploy finishes its turn within the grace period. Render matrix on the three backends | 3 | Substantial |
| 5 | WebSocket delivery and stop: admission, `subscribe`, cancellation | A client that reconnects mid-turn receives the rest without a gap or a repeat; two API replicas: the turn starts on one and is read on the other; a disconnect does not stop the turn; a stop bills the calls made and stores the partial text; a suspended member's subscription closes | 3 | Security |
| 6 | HTTP and SSE for API keys: create, events with `Last-Event-ID`, status, cancel | A key runs the agent over SSE and receives the same events as the browser (compared event by event); scopes and lineage per route; `Idempotency-Key`; routes in the API contract | 5 | Security |
| 7 | Durable waits, Pydantic AI: deferred questions and approvals, answers, expiry | A question asked on one connection is answered on another, after a worker restart; the continuation is the same turn and one turn start; an expired wait cancels the turn; a member removed meanwhile cannot answer | 5 | Substantial |
| 8 | LangGraph and Deep Agents on the runner, with their AG-UI adapter (`ag-ui-langgraph` evaluated before an adapter is written) | The tests of slices 3 and 5 pass on both answers; usage of a turn is counted once | 3 | Substantial |
| 9 | PostgreSQL checkpointer and waits for LangGraph and Deep Agents; `MemorySaver` removed | An approval given after a worker restart continues the turn; checkpoints are deleted with the turn; the application login cannot read the checkpoint schema | 7, 8 | Security |
| 10 | Chat client module and basic chat screen | Playwright: a turn streams token by token; a reload mid-turn shows the rest of the answer; an error shows a retry. Components from `frontend/src/components` with theme tokens | 5 | Substantial |
| 11 | Chat screen: questions, approvals, stop, reconnection state; screenshots | Playwright: a question answered after a reload; a stop; the connection lost and found. `scripts/screenshots.py` adds the chat in English and Italian, light and dark; `docs/assets/showcase.png` shows a chat turn with sources | 7, 10 | Substantial |
| 12 | Release suite and documentation: failure injection on the production stack, operations page, protocol reference, migration note | Release gate, two API replicas and two turn workers: a worker killed mid-turn, a client reconnect, a Redis restart and a rolling restart of the API each end in the documented state. Italian pages and release note fragments | All | Substantial |

Slices 1 and 2 run in parallel; 4, 5 and 8 run in parallel after 3; 6, 7 and 10 after 5.

## Open questions for the maintainer

1. **Automatic retry after a crash.** Recommended: run again only a turn that published no
   event; otherwise fail with a retryable error. The alternative, replay from a checkpoint,
   exists for LangGraph only and repeats tool calls.
2. **Time values.** Recommended defaults: 300 seconds of running time per turn, 24 hours for a
   wait (600 seconds today), 60 seconds in the queue before `turn_not_started`, 15 minutes of
   stream retention after the end.
3. **Partial answers.** Recommended: store the text of a failed or stopped turn as an
   incomplete message. It adds a nullable turn reference to messages, which amends 0001.
4. **A second database driver.** The LangGraph checkpointer needs psycopg 3 next to asyncpg,
   and library-owned tables in a closed schema, on the LangGraph and Deep Agents answers only.
   Recommended: accept, for the reason given under Waits.
5. **Experimental frameworks.** Recommended: LangChain and Pydantic Deep get the runner and
   the stream in a later slice of the block, without durable waits; the project chat of
   Pydantic Deep, bound to a container, stays on its connection in 0.2.0 and says so.

## Consequences

- A reload, a network change, a deploy of the API or a second replica no longer loses an
  answer. Only the death of the worker that runs a turn does, and it ends in a stated error.
- A question can be answered hours later and from another device, without holding a worker.
- A generated project runs one more process, the turn worker, and Redis becomes necessary for
  the live view of a chat, not for its result.
- The first token crosses a queue: one Redis round trip and a claim. Slice 3 measures the time
  to the first event, and the release suite keeps the measure.
- Every transport, the browser, API keys and later the channel bots, is a subscriber of the
  same stream, so a new transport adds no agent code.
- 0001 gains a table and a migration range; 0002 gains the retention rule above; 0003 gains
  the threats above. The roadmap and the architecture map are updated when this record is
  accepted.
