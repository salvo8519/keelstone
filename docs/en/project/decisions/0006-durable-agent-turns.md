# 0006. Durable agent turns

Status: Accepted on 2026-12-27. Issue: #73.

## Context

A turn of the agent runs today as an asyncio task inside the WebSocket handler
(`app/services/agent_session.py`, `app/api/routes/v1/agent.py`). The turn lives and dies with
the connection:

- A disconnect cancels the turn (`AgentSession.shutdown`). A page reload, a network change or a
  restart of the API loses the answer, and the tokens already spent are still billed.
- A clarifying question waits on a future in memory for `AGENT_ASK_USER_TIMEOUT_SECONDS`
  (600 seconds). It cannot be answered from another connection, and it holds the turn open.
- LangGraph and Deep Agents keep their state in a `MemorySaver` created per connection, with a
  random thread id. A tool approval is lost with the connection.
- No other process can read a turn. An SSE endpoint for API keys, a second API replica and the
  channel bots (not rendered today) have nothing to subscribe to.
- Admission is two transactions: `usage_limits.admit_turn` commits the turn start in a system
  session, the prompt is committed in the request's session, and a failed commit withdraws the
  start afterwards (`_TurnStart`).
- The daily quota counts turns per user; an API key has none.

Decision record 0002 fixed the wire format (AG-UI, sequence numbers, Redis Streams). It is
accepted and not yet implemented. Block F (#73) requires resumable streams, an SSE endpoint for
API keys and a time budget per turn. The frontend has no chat screen yet.

### Components

Versions are those of a project rendered from `main` at the dependency cutoff (0004). End of
support was not verified for any of them; the monthly roadmap review checks it.

| Component | Version | Source | Used for |
| --- | --- | --- | --- |
| PostgreSQL | 16 (`postgres:16-alpine`) | PostgreSQL project | Turn state, `SKIP LOCKED` claim, `LISTEN`/`NOTIFY` |
| asyncpg | 0.32.0 | MagicStack, PyPI | `add_listener` on a dedicated connection |
| Valkey | 9 (`valkey/valkey:9-alpine`) | Valkey project | Streams, scripts, keys of a turn |
| redis-py | 8.2.1 | Redis, PyPI | Client of the worker and the API |
| pydantic-ai-slim | 2.82.0 | Pydantic, PyPI | Deferred tools, `pydantic_ai.ui.ag_ui` |
| ag-ui-protocol | 1.0.0 (not installed today; resolved through the `ag-ui` extra, to be pinned) | AG-UI, PyPI | Event types; `RunStartedEvent` has `run_id`, `parent_run_id` and `metadata` |
| langgraph, langgraph-checkpoint | 1.3.4, 4.4.1 | LangChain, PyPI | `interrupt()`, `InMemorySaver` (`aget_tuple`, `aput`, `aput_writes`, `serde`) |
| deepagents, langchain | 0.7.53, 1.7.0 | LangChain, PyPI | `interrupt_on` through `HumanInTheLoopMiddleware` |

The task backends were measured and are not used for turns: the Taskiq broker reads a list
with `BRPOP` and loses a message taken by a worker that dies; Celery and ARQ give other
guarantees; a Celery prefork process runs one turn at a time.

## Options

1. **Keep the turn in the API process and detach it from the connection.** A restart of the
   API still kills every running turn, and waits stay in memory.
2. **A durable turn in PostgreSQL, run by a dedicated worker, with a live event stream.**
3. **The turn as a task of Taskiq, Celery or ARQ.** Three delivery guarantees, three
   registrations, and a gap between the commit and the send that needs a sweep.
4. **A durable execution engine** (Temporal, DBOS, Hatchet or Prefect, supported by
   `pydantic_ai.durable_exec`). A new service in every project, for one framework.
5. **Polling the job resource of block C.** The answer arrives in steps, not token by token.

## Decision

Option 2. The turn is durable; what the user sees is still a stream. PostgreSQL holds the
state and the result and is the only arbiter of who owns a turn. The Redis Stream is a view.

### Data

- **`agent_turns`** (migration range `k0050`-`k0059`, reserved here for block F): id,
  organization, conversation (`ON DELETE CASCADE`), principal (user, or API key lineage; the
  administrator's session for an impersonation; `ON DELETE SET NULL` for the user), status,
  `attempt`, `segment`, lease expiry, last sequence number, running seconds, wait id, kind and
  expiry, cancellation request, error code, timestamps. It holds no content. A principal reads
  a turn when it may read its conversation (`conversation_access`). The application login only
  reads it.
- **`agent_turn_data`**, one row per turn: options (model, effort, knowledge bases, language,
  trace context), questions and answers of a wait, and the state needed to continue. It is a
  closed table (`CLOSED_TABLES`): the application login reaches nothing, so a member with a
  read-only share never reads questions, answers or tool arguments from it. The turn service
  reads it in a system session after it has checked that the caller may write the conversation.
- **`attempt` and `segment`.** `segment` counts the runs of a turn: 0, then one more for each
  continuation after a wait. `attempt` counts claims and is the fencing token.
- **Messages.** `messages` gains `turn_id` (`ON DELETE SET NULL`) and `status` (`complete`,
  `incomplete`). The text of a failed or stopped turn is stored as an incomplete message. An
  incomplete message is shown to the user and never sent to the model as history, so no cut
  text reaches a prompt. This amends 0001.

### Admission

Admission is one transaction on the request's session, and it is a one-way door:

1. The service checks the rate limit, then stores the prompt under row level security, as
   today.
2. It calls `app_security.admit_turn`, a definer function that the application login may
   execute. The function takes the conversation, the idempotency key with the hash of the
   request body, and the platform limits; it reads the principal and the organization from the
   transaction (`current_user_id()`, `current_organization_id()`, the key lineage), so request
   input cannot forge them. Precision (security review of #127): a compromised application
   login is outside the threat model, as for all row level security of the template; in depth,
   the month and the day are the database clock's, and a key lineage is counted only while the
   key of the transaction is usable in that lineage and organization (not yet revoked, the
   grace period of a rotation included, and not expired; security review of #162: another
   usable key of the lineage does not stand in for a revoked one). The platform limits are arguments supplied by the application:
   an accepted risk under the same trust model as the principal, since they are configuration
   of the application and have no source in the database. Under the organization's lock it
   applies the rules below, records the turn
   start, inserts the turn as `queued` with attempt 0 and no lease, writes its options, and
   calls `pg_notify`.
3. The commit makes the prompt, the turn start, the turn and the notification visible
   together. A refusal rolls everything back; `withdraw_turn` is no longer needed.

Precision (security review of #129): steps 1 and 2 run in the other order, in the same
transaction. The function locks the open turn of the conversation, and the worker and the sweep
lock a turn before they store its answer, which updates the conversation: every writer locks
the turn first, then the conversation, or a request and the end of a turn wait for each other.
An admission waits for a turn that is ending for three seconds at most, since the row is held
while the final event is written to Redis; when Redis stalls longer, the admission fails with
an error the client may retry.

Rules of the function, in order:

- **Idempotency.** A key is scoped to the principal and the organization, and expires after 24
  hours. The same key with the same body returns the same turn; with another body it is
  refused (`idempotency_key_reused`).
- **One turn per conversation.** A turn that is `queued` or `running` refuses a new prompt with
  `turn_in_progress`. A turn that is `waiting_for_user` is superseded when the new prompt comes
  from the same principal: it becomes `cancelled` with reason `superseded` in the same
  transaction. Another principal gets `turn_in_progress`. A forgotten question therefore never
  blocks a conversation.
- **Budget and quota**, as today, with a daily turn quota per API key lineage added, since keys
  had none. The rule moves from Python (`usage_limits.admit_turn`) to this function and has
  one source, in `app/db/tenancy.py`. The limits are settings, read in one place and passed to
  the function; tests compare what the function admits and refuses with the configured values.
- **Queue pressure.** More queued turns than the organization's threshold refuses with `429`;
  more than the platform's threshold refuses with `503`. Both carry `Retry-After`.

Rejected: an insert policy for the application login plus `admit_turn` on the same session
(`turn_starts` is read-only for that login, so a definer function is needed anyway); one
system session for the whole admission (the prompt would no longer be written under row level
security, which today refuses a turn the database refuses).

### Execution

- **The turn worker.** One asyncio process, independent of the task backend, started as its
  own service. It declares its home loop, holds a dedicated connection that listens to the
  notification channel, and polls every second as a fallback. `LISTEN` does not work behind
  PgBouncer in transaction mode; the poll does, with up to one second of delay.
- **Claim.** `UPDATE agent_turns SET status = 'running', attempt = attempt + 1, lease ... WHERE
  id = (SELECT id ... WHERE status = 'queued' ... ORDER BY created_at FOR UPDATE SKIP LOCKED
  LIMIT 1)`. The inner query skips organizations that already run their limit of turns, so one
  tenant cannot take every slot. A semaphore bounds the turns of a process.
- **Fencing.** Every write of the worker is conditioned on `(id, attempt, status = 'running')`.
  The final message, the terminal state, the running seconds and the last sequence number are
  one transaction. An update that changes no row means the worker no longer owns the turn: it
  stops and writes nothing more. Leases and expiries are computed with PostgreSQL's `now()`,
  never with a worker's clock. The lease lasts 30 seconds and is renewed every 10.
- **State machine.** Terminal states are `completed`, `failed` and `cancelled`.

| From | To | When |
| --- | --- | --- |
| `queued` | `running` | A worker claims the turn |
| `queued` | `failed` (`turn_not_started`) | Not claimed within the queue timeout; the turn start is withdrawn |
| `queued` | `cancelled` | Stopped before a claim; the turn start is withdrawn |
| `running` | `completed` | The answer and its tool calls are stored |
| `running` | `waiting_for_user` | The segment ended with questions or approvals |
| `running` | `failed` | An error, the time budget (`turn_timeout`), or an expired lease (`turn_interrupted`) |
| `running` | `cancelled` | The stop control |
| `waiting_for_user` | `queued` | An answer was accepted; `segment` plus one |
| `waiting_for_user` | `cancelled` | The stop control, a new prompt (`superseded`), an expired wait (`ask_user_timeout`), or a principal no longer in force (`principal_revoked`) |

- **No automatic retry.** A turn that was claimed is never run again by the system. A worker
  that dies leaves a lease that expires, and the turn ends as `turn_interrupted` with its
  partial text stored: a second run would repeat tool calls with effects and bill the answer
  twice. A turn that was never claimed stays `queued` and is claimed by the next poll; nothing
  can be lost between the commit and a send, because there is no send.
- **The sweep** is an internal task of every turn worker: expired leases, expired waits, and
  queued turns past the queue timeout. The API applies the same function to the turn a
  subscriber is reading, so a turn also ends when no worker is alive. Whoever performs a
  terminal transition writes the terminal event (see Events).
- **Time budget.** `AGENT_TURN_TIME_BUDGET_SECONDS` bounds the running time of a turn, summed
  over its segments in `running_seconds`; waiting does not count. A continuation gets what is
  left. Work that cannot fit, deep research included (not rendered today), is a job of block C
  that the tool starts and whose id it returns; it is never a turn with a larger budget.
- **Nothing runs during a wait.** Every child task of a segment, subagents included, has ended
  or been cancelled before the segment ends.
- **Shutdown.** On a termination signal the worker stops claiming and lets its turns finish.
  `stop_grace_period` in Compose and `terminationGracePeriodSeconds` in Kubernetes are the time
  budget plus a margin; a turn still running after it ends as `turn_interrupted`.

### Events

- **Protocol.** The events are those of 0002. A segment is one AG-UI run: its `runId` is new,
  its `parentRunId` is the run of the previous segment, `threadId` is the conversation, and the
  turn id, the segment and the sequence number are in the event metadata. This amends 0002,
  where the run was the turn. Precision (#130): the `runId` is a version 5 UUID of the turn id
  and the segment number, so the `parentRunId` is computed and no run id is stored. A run id
  is an identifier, not a secret: whoever may read a turn may compute it. The metadata keys
  are `turnId`, `segment` and `seq`.
- **Keys**, all under `agent:{<organization>:turn:<turn>}:`: `events` (the stream), `owner`,
  `seq` and `cancel`. The braces are a hash tag: the keys of a turn share one slot, so the
  script also runs on a Redis Cluster.
- **One script writes.** Every append is a Lua script that checks that `owner` holds the
  caller's token and that `cancel` does not exist, increments `seq`, and adds the entry with
  the id `<seq>-0`. The token of a worker is its attempt. Whoever wins a terminal transition in
  PostgreSQL (the sweep, the API, a newer attempt) takes `owner` and writes the terminal event
  with the same script. A worker that lost the turn is therefore refused in Redis as well as
  in PostgreSQL, and sequence numbers have one source. Precision: tokens are integers that only
  grow. A winner other than the worker of the segment uses the attempt plus one. Taking the keys
  refuses a lower token, or the same one once its segment has ended, so a worker whose claim
  arrives late writes nothing. Taking the keys also clears `cancel`, since the claim in
  PostgreSQL already read the stop flag.
- **The terminal write.** Whoever performs a wait or terminal transition (the worker, the
  sweep, the API) locks the turn row with `SELECT ... FOR UPDATE` and the fencing condition,
  takes the keys if it is not the worker, writes the final event to Redis while it holds the
  lock, and then commits the state and the last sequence number, the final event's included, in
  one transaction. A subscriber that reads an ended turn in PostgreSQL therefore finds its final
  event in Redis. A read that ends with the turn ended and the client at the row's last number
  closes; a client behind it without a final event to read gets `keelstone.resync`. One read
  without blocking covers an end committed while the subscriber was blocked. Residual risk: if
  the commit fails after the Redis write, the live view showed an end that was not saved; the
  sweep ends the turn later, and a later subscription reads that end or resyncs from the row.
  After a resync the client reads the turn from PostgreSQL and subscribes again only if it is
  still running; it does not retry in a loop.
- **Delta batching.** Consecutive text, thinking and tool argument deltas of the same part are
  joined into one event, flushed every 50 milliseconds, at 2,000 characters, or before any
  other event. Batching joins and never drops or cuts: the concatenation of the deltas equals
  the stored text. A turn writes at most 20 delta events a second. Precision: each part has
  its own buffer, and the buffers are flushed together, at most 20 times a second, one event per
  part per flush; 2,000 characters flush only when that rate allows. The flush forced before
  another event is outside the rate.
- **Retention.** A stream is never trimmed. Its keys expire as a whole 15 minutes after the
  turn enters a wait or a terminal state, and the expiry is removed when a continuation starts.
  A continuation whose keys have expired starts `seq` from the last number of the turn row.
  Precision: instead of no expiry, a running segment gives its keys a safety expiry (the time
  budget left, a margin and the retention), renewed by each write, so the keys of a turn whose
  terminal event was never written still expire. The worker takes the keys right after its
  claim.
- **Memory.** Valkey runs with a memory limit and the `noeviction` policy. A full instance
  evicts nothing and refuses every command that needs memory (`ZADD`, `SET NX EX`, `LPUSH`,
  the stream writes) with `OOM`: sign-in and re-authentication answer `503` (their rate limit
  fails closed) while other routes pass uncounted; refresh-token rotation and sign-out answer
  `503` `SESSION_STORE_UNAVAILABLE`; tasks cannot be queued (the broker, the result backend and
  ARQ share the instance); the cache writes nothing; a running turn completes without a live
  view, its answer in PostgreSQL, and its subscribers resync. A stream that is missing for any
  other reason (an expiry, a restart without persistence) gives subscribers
  `keelstone.resync`. A deployed turn worker refuses to start on a policy other than
  `noeviction` and on `maxmemory 0` (no limit, Valkey's default: the instance would grow until
  the out-of-memory killer ends it); managed services that default to `volatile-lru`
  (ElastiCache, Azure, Memorystore) need their parameter group changed. The operations page
  states the sizing: streams, sessions and counters, task queues and results, the cache, and
  the fork of the RDB snapshots within the container's memory.
- **Persisted or streamed.** PostgreSQL holds the prompt, the turn, the final or incomplete
  answer with its tool calls, thinking and citations, the wait data and the usage events.
  Deltas and lifecycle events are only streamed.
- **Logs.** Logs and spans carry the turn id, attempt, segment, sequence numbers, event types,
  counts, durations and error codes, never text, arguments or answers. The notification
  carries the turn id only.

### Delivery

- **Subscribers.** The WebSocket and the SSE endpoint read the stream, so any API replica
  serves any turn and no sticky session is needed. The server ends a subscription after a
  terminal event or a wait event.
- **Resume.** SSE sends the sequence number as the event id and a reconnect sends
  `Last-Event-ID`; the WebSocket sends a `subscribe` frame with the turn id and the last
  number. The server compares that number with the stream's last generated id. If the client
  is ahead, or the stream is missing while the turn is not terminal, it answers
  `keelstone.resync` and the client reloads the conversation. Otherwise it reads with one
  `XREAD BLOCK` from the client's number, which returns the backlog and then the live entries
  with no window between them. The block lasts a few seconds; between blocks the server reads
  the turn's state. Server and client both refuse a gap: an event whose number is not the last
  plus one causes a new subscription.
- **Endpoints.** `POST /conversations/{id}/turns` creates a turn: `202` with the turn resource,
  or the event stream when the client accepts `text/event-stream`. `GET /turns/{id}/events`
  subscribes, `GET /turns/{id}` reads the status and the open question,
  `POST /turns/{id}/cancel` and `POST /turns/{id}/answers` are the return channel.
- **Authorization of a subscriber.** Checked when the subscription opens and every 30 seconds,
  as for the ingestion stream (0003): the session or the key is in force, the organization is
  the active one, the principal may read the conversation. An API key needs `agent:run` to
  create a turn and `conversations:read` to subscribe, and reaches only the turns of its
  lineage. The stream key is built by the server.
- **The principal in the worker.** Each turn runs in its own asyncio task and binds the
  principal of its row there (`bind_user`, `bind_organization`, `bind_service`), so tools read
  under the row level security of a request and two turns of one process never share a
  principal. At every claim, the first and each continuation, the worker reads again from the
  database that the member is in force, that the key lineage has a usable key with its current
  scopes, and that an impersonating administrator's session is in force. Otherwise the turn
  ends as `principal_revoked` and no model call is made. A turn already running finishes its
  segment, as 0003 states.
- **Capacity.** A subscriber holds one blocking connection from a pool of its own, with a cap
  per process; above it a subscription is refused with `503` and `Retry-After`. Within the cap
  of the process, a cap per principal, counted in the process: the user for a person (every
  session of that user together), the key lineage for an API key, and the organization for a
  service credential without a key. One client cannot hold every subscription of a process; above it the
  same refusal, and the log line names which cap was reached (decision of 2026-12-28). The
  settings refuse a cap per principal that is not lower than the cap of the process, and a
  subscription with no principal bound is refused as not found before it is counted. Two
  residuals remain. All workload credentials of an organization without a key share one count.
  The cap is per principal, so many members or keys of one organization can still fill the cap
  of a process; a cap per organization was considered and not chosen for the beta (2026-12-28).

### Waits

A question to the user and a tool approval end the segment. The turn becomes
`waiting_for_user`, its state is stored in `agent_turn_data`, and no worker and no connection
is held. Each wait has an id. An answer names it, is authorized like a turn and must come from
the principal of the turn; it is accepted once by a conditional update, and a repeated
identical answer returns the first result. A wait expires after `AGENT_WAIT_EXPIRES_SECONDS`.

| Framework | 0.2.0 | How the state is stored |
| --- | --- | --- |
| Pydantic AI | Questions and approvals | Deferred tools of the library: `ask_user` raises `CallDeferred(kind="question")`, a guarded tool raises `ApprovalRequired`, the run ends with `DeferredToolRequests`. The message history (`ModelMessagesTypeAdapter`) and the pending calls are stored; the continuation passes `message_history` and `deferred_tool_results` |
| Deep Agents | Approvals (`interrupt_on`) | The last `CheckpointTuple` of the turn's `MemorySaver` (checkpoint and `pending_writes`) is serialized with the library's `serde` and stored. The continuation builds a new `MemorySaver`, restores the tuple with `aput` and `aput_writes`, and resumes with `Command(resume=...)`. The thread is the turn |
| LangGraph | No wait | Runs on the turn worker and streams. It has no question tool today |
| LangChain (experimental) | No wait | Moves to the turn worker with the LangGraph adapter in a slice after the sixteen below. Until then it keeps today's path and events |
| Pydantic Deep (experimental) | No wait | Its project chat is bound to a container and stays on its connection in 0.2.0; the documentation says so |

- **No new driver.** `langgraph-checkpoint-postgres` was rejected: it needs psycopg 3, a third
  driver next to asyncpg and psycopg2, and tables owned by a library. Its use is reconsidered
  when LangGraph needs waits.
- **Re-execution in LangGraph.** A resumed graph runs the interrupted node again from its
  start, so tools that had already completed in that node run again. Deep Agents approvals of
  the main agent are raised by `HumanInTheLoopMiddleware` in its `after_model` step, before
  any tool of that step runs, so the resumed step repeats no effect. An approval raised inside
  a subagent interrupts the parent's tool step and would repeat its parallel tools: in 0.2.0
  `interrupt_on` is applied to the main agent only, and a test asserts that a tool with an
  effect runs once across an approval.
- **Deserialization.** The stored tuple is read with the serializer's allowlist and without
  the pickle fallback. The state is deleted when the turn is terminal.

### Cancellation

The stop control sets `cancel_requested_at` on the turn and the `cancel` key in Redis. The
script that appends events checks the key, so the worker learns of the stop at its next event;
it also reads the database flag at every lease renewal, which covers a turn that is silent or
a Redis that is down (10 seconds at most). The worker cancels the run, stores the partial
answer as an incomplete message and writes the terminal event. Model calls made before the
stop are billed; a call stopped while streaming is estimated, as today. The daily quota is
given back only for `queued` to `cancelled`; a turn that was claimed counts as one.

Precision (maintainer decision, 2026-12-28, #132): only the principal that started the turn may
stop it, as for answers to waits. Another editor of the conversation gets the refusal of a turn
that does not exist, the one a caller without access gets. The request sets the flag through
the definer function `app_security.request_turn_stop`, which reads the principal from the
transaction; the application login still cannot write the flag. The flag is committed before
anything else, and a worker never claims a turn that carries it. A `queued` or
`waiting_for_user` turn is then ended as `cancelled` in a system session, under the lock of its
row; a running one is told through the `cancel` key. A turn the stop could not end is ended as
`cancelled` by the sweep.

### Metering, budgets and rate limits

Unchanged in meaning. Rate limits are checked by the API before admission. Budget and quota
admit the turn and record one turn start, now in the admission transaction. Model calls are
metered in the worker under the turn id, and written before the turn is terminal. A
continuation records no second start. A turn is counted once whatever the number of segments
and subscribers.

### Deletion and retention

- Deleting an organization or an account cancels its turns that are not terminal, in the same
  transaction, and queues an outbox event that deletes their keys in Redis; the keys are
  namespaced by organization so that the event can name them.
- Turns are deleted with their conversation. The turns of a deleted user on a conversation
  that is kept (a shared one) stay without the person, as its messages do.
- A terminal turn keeps no content: its row in `agent_turn_data` is deleted at the terminal
  transition. Terminal turns are deleted by the daily retention task after
  `AGENT_TURN_RETENTION_DAYS`; their messages stay.

Precision (security review of #145, #137): a deletion follows the lock order of Admission. A
deleted conversation takes its turns with it, and the purge of an account changes the
conversations it keeps and then takes the person from their turns: the conversation first, the
turn second, which deadlocked with the end of a turn. Whatever deletes or changes conversations
locks their turns first, in the order of their ids, through one statement
(`app_security.lock_turns`): the request that deletes a conversation, the deletion of an
organization, the purge of an account, the deletion of the last key of a lineage, the removal of
the conversations nobody reads any more, and the retention task. The application login cannot
lock a turn, so a request calls `app_security.lock_conversation_turns`, which locks only the
turns of a conversation its caller owns. Terminal turns are locked too: their retention deletes
a turn and then takes it from its messages, while a deleted conversation deletes its messages
and then its turns. Residual risk: a turn admitted and ended while the deletion of a single
conversation is between the two locks can still deadlock with it; the deletion fails and can be
repeated, and no answer is lost. The deletion of an organization excludes it, since it holds
the row of the organization, which a new turn references; the purge of an account excludes it
only in the organizations the account still belongs to. A conversation created by an API key
names that key and loses the name with it (`ON DELETE SET NULL`), which locks the conversation:
a trigger on `api_keys` locks the turns of those conversations before the key is deleted,
whatever deletes it (security review of #149). The
conversations deleted with their project are not covered: the project chat has no durable turn
in 0.2.0.

Precision (#137): one kind of outbox event removes keys (`turns.remove_keys`). The deletion of
an organization names the organization, and the worker finds its keys by their namespace with
`SCAN`; on a Redis Cluster a scan reads one node, so the worker needs a cluster client there.
The purge of an account names the turns it cancelled. A trigger on `agent_turns` names every
turn deleted with its conversation whose keys may still exist (not terminal, or ended within
the time budget, the expiry margin and the retention of the stream: the expiry the keys keep
when the final write fails), so a conversation deleted by a request leaves nothing in Redis
either. A turn cancelled by a deletion ends as `principal_revoked`; one that never ran gives
its turn start back. Once its keys are gone, a worker still writing to the turn is refused by
the append script, which finds no owner.

### Operations

- **Metrics**: queued turns and the age of the oldest, running turns per organization, time
  from admission to claim and to the first event, segment duration, terminal states by error
  code, expired leases, refused writes (fencing), failed stream writes, subscribers, resyncs,
  admissions refused for queue pressure. Precision (#131): the API computes the metrics from
  PostgreSQL when the metrics endpoint is read, after its token check; organizations appear as
  the most turns one runs and the count at the limit, never as a label; the duration is the
  running time of the ended turns (`running_seconds`, without queue and waits). The time to the
  first event (from admission and from claim), the resyncs, the refused and failed stream
  writes and the admissions refused for queue pressure are structured log lines, not metrics:
  PostgreSQL does not hold them, and a counter would live in one of the several processes of
  the API, of which a scrape reads one. Subscribers are measured with the WebSocket and SSE
  slices (#132, #133).
- **Logs**: one line per transition with turn, attempt, segment and code.
- **Secrets.** The turn worker receives the database logins, Redis, the model providers, the
  vector store and object storage. It does not receive the token signing keys, the e-mail
  provider or the OAuth client secrets; its manifest lists what it gets and a test compares the
  list with what its code reads.
- **Deployment as it is.** The Kubernetes manifests run one replica of each workload with the
  `Recreate` strategy. A deploy of the API therefore closes every connection, the turns go on
  in the turn worker, and clients resume when the API is back. A deploy of the turn worker
  waits for its turns up to the grace period. Several API replicas and several turn workers
  are supported by the design and exercised in the release suite, not by the default manifests.

### Migration

- **WebSocket.** `/ws/agent` keeps its path, authentication and close codes. A `message` frame
  admits a turn and subscribes to it; a disconnect no longer stops the turn. Server events
  become AG-UI. Client frames: `message`, `subscribe`, `stop`, `ask_user_response`, and
  `tool_decisions` in place of the Deep Agents `resume`.
- **Compatibility.** The generated frontend has no chat client, so nothing in the template
  breaks. A project with its own client changes it once; the release notes carry a table from
  the old events to the new ones. No compatibility layer is shipped.
- **Order.** A framework moves to the turn worker in its own slice and keeps today's path and
  events until then. The chat screen speaks the new protocol only, so it works with a
  framework once that framework's slice is merged.
- **The chat screen of block F** uses one client module (`frontend/src/lib`): it creates a
  turn, subscribes, resumes with the last sequence number, and exposes the turn status to the
  components. The channel bots, when rendered, create turns through the same service.

## Threat model additions

| Threat | Mitigation | Test |
| --- | --- | --- |
| A subscriber reads a turn of another organization, conversation or key | Authorization from the database on subscribe and every 30 seconds; server-built stream key | Another organization's member, a member without access and a key of another lineage get `404` |
| A member with a read-only share reads questions, answers or tool arguments | `agent_turn_data` is closed; the service requires write access | A read-share member reads the turn's status and none of its data, in SQL and over HTTP |
| A request forges a turn, a status or a principal | The application login only reads `agent_turns`; `admit_turn` takes the principal from the transaction | The application login cannot insert or update a turn; a forged principal argument does not exist |
| A forged or repeated answer continues a turn | The answer names the wait, comes from the turn's principal, and is accepted once | A second answer, an answer to an old wait and an answer from another member are refused |
| A continuation runs with rights that ended | Membership, key scopes, sessions and impersonation are read again at every claim | A key revoked or narrowed, a session revoked and an impersonation ended during a wait each end the turn with no model call |
| A worker that lost a turn writes into it | Fencing in PostgreSQL and in the append script | The lease is expired while the worker lives, the sweep ends the turn, the worker's commit and its next event change nothing |
| Two turns of one worker share a principal | The principal is bound per task | Two interleaved turns of different organizations each read only their own rows |
| One tenant or one key takes the capacity | Running limit per organization at the claim, quota per key lineage, refusal on queue pressure | A second organization's turn is claimed while the first is at its limit; `429` and `503` with `Retry-After` |
| Content outlives a deleted organization or account | Cancellation in the deletion transaction, outbox event for the Redis keys, cascade from conversations | After a deletion no turn, no data row and no key of the organization remains |
| Conversation content in Redis and logs | Expiring keys; no content in logs or notifications | The log trap test runs over a whole turn |

## Slices

Each slice is one pull request of about 800 changed lines at most, with recorded or fake model
responses. Failure injection in the pull request gate is deterministic: a test expires a lease
or a wait in the database and calls the sweep. Real process kills and Redis restarts run in the
release gate.

| # | Slice and goal | Acceptance criteria and tests | Depends on | Tier |
| --- | --- | --- | --- | --- |
| 1 | Turn tables: `agent_turns`, `agent_turn_data`, message columns, policies, grants, fenced transitions | Every transition of the table and no other; reads refused across organizations and lineages; the application login writes nothing and reads no data row; a read-share member reads the status only; incomplete messages are left out of the model history | 0006 accepted | Security |
| 2 | Admission in one transaction: `admit_turn`, idempotency, supersede, lineage quota, queue pressure, notification | Prompt, turn start and turn commit or roll back together; same key and body returns the same turn, another body is refused; a new prompt supersedes the principal's own waiting turn and another principal gets `turn_in_progress`; a key lineage over its quota is refused; `429` and `503` with `Retry-After` | 1 | Security |
| 3 | Event log: append script, owner, sequence, batching, retention, resume read | Joined deltas equal the full text (property test); a writer without the owner token is refused; a client ahead of the stream and a missing live stream get `keelstone.resync`; no entry is missed or repeated around a resume; expiry after a wait and removal on continuation | None | Substantial |
| 4 | Turn worker with a fake agent: claim, notification and poll, concurrency, lease, sweep, time budget, fenced result, principal per task | A turn completes with its events and message; the poll alone claims a turn; an organization at its limit does not block another; the budget is summed over segments; lease expired while the worker lives, sweep, the worker's commit changes nothing; a turn past the queue timeout fails and its start is withdrawn; two interleaved turns of two organizations stay apart | 1, 3 | Security |
| 5 | Pydantic AI on the worker: AG-UI adapter, run per segment, stored and incomplete answers, metering | Recorded responses produce the expected AG-UI events with `parentRunId` and metadata; usage is written before the terminal state; a failed segment stores an incomplete message | 4 | Substantial |
| 6 | Deployment and operations: the service in Compose and Kubernetes, grace periods, secrets, metrics, operations page | Render matrix; the stack starts with the turn worker; the secrets test; metrics exposed; `LISTEN` behind PgBouncer documented | 4 | Substantial |
| 7 | WebSocket delivery and stop | A client that reconnects mid-turn receives the rest without a gap or a repeat; a turn admitted on one API instance is read on another; a disconnect does not stop the turn; a stop stores the partial text, bills the calls made and returns no quota; a suspended member's subscription closes | 2, 5 | Security |
| 8 | HTTP and SSE for API keys | A key runs the agent over SSE and receives the same events as the WebSocket, compared one by one; `Last-Event-ID`; scopes and lineage on every route; routes in the API contract | 2, 3, 5 | Security |
| 9 | Durable waits, Pydantic AI | A question asked on one connection is answered on another after a worker restart; one turn start for the whole turn; answers idempotent per wait; an expired wait cancels; a key revoked or narrowed, a revoked session and an ended impersonation stop the continuation | 7 | Security |
| 10 | LangGraph on the worker, without waits (`ag-ui-langgraph` evaluated before an adapter is written) | The tests of slices 5 and 7 pass on the LangGraph answer; usage counted once | 5 | Substantial |
| 11 | Deep Agents on the worker, approvals stored from the checkpoint | An approval given after a worker restart continues the turn; a tool with an effect runs once across an approval; the stored state is read with the allowlist and deleted with the turn; `interrupt_on` on the main agent only | 9, 10 | Substantial |
| 12 | Deletion and retention | Organization and account deletion cancel turns and remove their Redis keys; cascade from conversations; turns of a deleted user on a shared conversation stay without the person; the retention task deletes old terminal turns | 4 | Security |
| 13 | Chat, part 1: client module, conversation list and thread, ported from upstream | Playwright: a turn streams token by token; a reload mid-turn shows the rest. Works with the frameworks already on the worker; the others say so | 7 | Substantial |
| 14 | Chat, part 2: tool calls, sources, model selection, errors with retry | Playwright: citations of a knowledge base answer; an interrupted turn shows its partial text and a retry. Components from `frontend/src/components` with theme tokens | 13 | Substantial |
| 15 | Chat, part 3: questions, approvals, stop, reconnection; screenshots | Playwright: a question answered after a reload; a new prompt supersedes a question; a stop. `scripts/screenshots.py` adds the chat in English and Italian, light and dark; `docs/assets/showcase.png` shows a chat turn with sources | 9, 14 | Substantial |
| 16 | Release suite and documentation | Release gate with two API replicas and two turn workers: a worker killed mid-turn, a client reconnect, a Redis restart and an API restart each end in the documented state; time to the first event recorded. Protocol reference, migration note, Italian pages, release note fragments | All | Substantial |

Slices 1 and 3 run in parallel. After 4: 5, 6 and 12. After 5: 7, 8 and 10.

## Decided by the maintainer

- A dedicated turn worker, independent of the task backend.
- No automatic retry of a claimed turn.
- Partial answers stored as incomplete messages, left out of the model history.
- No new database driver; Deep Agents approvals through the exported checkpoint; LangGraph
  without waits in 0.2.0.
- Time values: 300 seconds of running time per turn, 24 hours for a wait, 60 seconds in the
  queue, 15 minutes of stream retention.
- Admission as the definer function `app_security.admit_turn`. The budget and quota rule moves
  from Python to SQL, with one source for the rule and for the limits, and tests that compare
  the function with the configured values. It is the one-way door of this record.
- The new limits, each a setting with this default: 20 turns per worker process, 5 running
  turns per organization, 200 turns a day per API key lineage, queue thresholds of 20 per
  organization and 200 for the platform, 30 days of retention for terminal turns. The values
  are estimates, to be tuned on real use.
- Valkey with a memory limit and `noeviction`: a full instance refuses new writes, and a turn
  loses only its live view.
- Experimental frameworks: LangChain moves to the turn worker with the LangGraph adapter in a
  later slice, without waits; the Pydantic Deep project chat stays bound to its connection in
  0.2.0, and the documentation says so. Precision (#132): `admit_turn` refuses a conversation
  of a project, with the refusal of a conversation the caller may not write.
- The stop control: only the principal that started a turn stops it (Cancellation).

No question of this record is open.

## Consequences

- A reload, a network change or a restart of the API no longer loses an answer. The death of
  the worker that runs a turn ends it in a stated error, with its partial text kept.
- A question can be answered hours later and from another device, and never blocks its
  conversation.
- A generated project runs one more process. The task backends are unchanged and unused by
  chat. Redis is needed for the live view of a chat, not for its result.
- The first token waits for a notification and a claim instead of nothing. Slice 4 measures it
  and the release suite keeps the measure.
- Budget and quota rules move to SQL, where they are atomic with the turn.
- Every transport is a subscriber of the same stream, so a new one adds no agent code.
- 0001 gains two tables, two message columns and a migration range; 0002 gains the run per
  segment and the retention rule; 0003 gains the threats above. The roadmap and the
  architecture map were updated with its acceptance.
