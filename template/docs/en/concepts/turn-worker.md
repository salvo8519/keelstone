# Turn worker

The turn worker runs agent turns. The API admits a turn and its WebSocket and SSE routes read
the events of the turn; the worker claims the turn from PostgreSQL, runs the agent and writes
the events to a Redis Stream. It is one asyncio process, independent of the task queue, and runs
as a service of its own with every task queue.

```bash
python -m app.worker.turn_worker
```

## Start and stop

- **Start.** The worker refuses a database behind its code, as the API and the task workers do,
  then listens for new turns (`LISTEN`) with the application login and polls every second.
- **Claim.** A process runs `AGENT_TURN_WORKER_CONCURRENCY` turns at once. An organization runs
  `AGENT_TURN_ORGANIZATION_CONCURRENCY` turns at once over all workers.
- **Lease.** A claimed turn holds a lease of 30 seconds, renewed every 10. A worker that dies
  leaves a lease that expires; the sweep, every 5 seconds, ends the turn as
  `turn_interrupted`. A claimed turn is never run again.
- **Stop.** A termination signal (`SIGTERM`, `SIGINT`) stops the claims; the turns that run
  finish. An agent that ignores its cancellation is left behind after the cancel grace (5
  seconds), and the process exits without it.

The lease, the poll, the sweep and the cancel grace are constants of `app/core/turns.py`.

## Settings

The defaults are in the [settings reference](../reference/settings.md).

| Setting | Effect |
| --- | --- |
| `AGENT_TURN_TIME_BUDGET_SECONDS` | Running time of a turn, summed over its segments; then `turn_timeout` |
| `AGENT_TURN_QUEUE_TIMEOUT_SECONDS` | A turn not claimed within it fails with `turn_not_started` |
| `AGENT_TURN_WORKER_CONCURRENCY` | Turns one worker process runs at once |
| `AGENT_TURN_ORGANIZATION_CONCURRENCY` | Running turns of one organization, over all workers |
| `AGENT_TURN_SUBSCRIBERS_PER_PROCESS` | Subscriptions to turns one API process serves at once; above it a subscription is refused with `503` and `Retry-After` |
| `AGENT_TURN_SUBSCRIBERS_PER_PRINCIPAL` | Of them, the subscriptions of one user or one API key lineage in one process; above it the same refusal, so one client cannot take the capacity of the others. It must be lower than `AGENT_TURN_SUBSCRIBERS_PER_PROCESS`, or the API does not start |

The cap per principal leaves two limits. All workload credentials of an organization without an
API key share one count. The cap is per principal, not per organization, so many members or
many keys of one organization can still fill the cap of a process together. A cap per
organization was considered and not chosen for the beta (2026-12-28).

## Grace period

A deploy or a stop waits for the running turns. The grace period of the worker,
`stop_grace_period` in Compose and `terminationGracePeriodSeconds` in Kubernetes, is the time
budget plus the cancel grace plus a margin for the second wait and the last writes. A turn
still running when it ends is stopped with the process, and the sweep
ends it as `turn_interrupted`.

The manifests set `AGENT_TURN_TIME_BUDGET_SECONDS` on the worker next to its grace period. To
change the budget, change both together in `docker-compose.yml`, `docker-compose.dev.yml`,
`docker-compose.prod.yml` and `kubernetes/deployment.yaml`;
`backend/tests/test_turn_worker_deployment.py` fails when they disagree.

## Deployment

- **Compose.** The service `turn_worker` of every stack. `make prod` and `make prod-local` start
  it with the API.
- **Kubernetes.** The Deployment `<name>-turn-worker`, one replica with the `Recreate` strategy:
  a deploy stops the old pod, which finishes its turns within the grace period, before the new
  one claims. A deploy of the API closes the connections of the clients; the turns go on in the
  worker, and the clients resume when the API is back. Several API replicas and several turn
  workers are supported by the design, not by the default manifests.
- **PgBouncer.** `LISTEN` does not work behind PgBouncer in transaction mode. The poll does: a
  new turn is claimed within one second.

## Valkey

One Valkey instance holds the event streams of the turns, the sessions and the rate limit
counters of the API, the queue of the task backend and its results, and the cache.

- **Limit and policy.** The Compose stacks run Valkey with a memory limit (`VALKEY_MAXMEMORY`,
  default and where Compose reads it in `ENV_VARS.md`) and `maxmemory-policy noeviction`.
- **A full instance** evicts nothing and refuses every command that needs memory (`ZADD`,
  `SET NX EX`, `LPUSH` and the stream writes) with an `OOM` error. Then:
  - sign-in and re-authentication answer `503`: their rate limit fails closed; other routes pass
    without being counted;
  - refresh-token rotation and sign-out answer `503` `SESSION_STORE_UNAVAILABLE`;
  - tasks cannot be queued: the broker, the result backend and ARQ share the instance;
  - the cache writes nothing;
  - the event log refuses the writes of running turns, which complete and are stored in
    PostgreSQL; their subscribers reload the conversation (`keelstone.resync`).

  A policy that evicts would instead drop keys at random: those of running turns, sessions and
  counters.
- **The start check.** The worker reads `INFO memory`. A deployed worker refuses to start with a
  policy other than `noeviction`, and with `maxmemory 0`: without a limit `noeviction` never
  applies, and the instance grows until the out-of-memory killer ends it and every key is lost.
  `maxmemory 0` is Valkey's default, so a Valkey started without a configuration is refused. A
  wrong password or a refused connection is refused too: it is a configuration error. A
  missing or unreadable answer is logged as a warning (`stream_memory_unknown`), and a
  development worker only warns (`stream_memory_evicts`, `stream_memory_unlimited`,
  `stream_memory_unreachable`).
- **Managed services.** ElastiCache, Azure Cache for Redis and Memorystore default to
  `volatile-lru`: a deployed worker refuses them until the parameter group (or its equivalent)
  sets `noeviction`.
- **Kubernetes.** The manifests do not run Valkey: give the instance you run, or the managed
  service, a memory limit and `noeviction` (see the comment of the ConfigMap).
- **Sizing.** Add up:
  - the event streams: a stream lives while its turn runs and for 15 minutes after it ends or
    waits; its size is about the text of the answer plus a few hundred bytes per event (its
    metadata), and a turn writes at most 20 delta events a second. Count the turns of 15
    minutes at your peak;
  - the sessions and the rate limit counters;
  - the queued tasks, their results until they expire, and the cache.

  Keep the limit well below the memory of the container: Valkey forks for its RDB snapshots,
  and the copy-on-write pages of the fork count against the same container (256M in the
  production stack). Measure a real stream with
  `MEMORY USAGE agent:{<organization>:turn:<turn>}:events` and the instance with `INFO memory`.

## Secrets

The worker receives the database logins, Redis, the model, embedding and tool providers, the
vector store, object storage, `DATA_ENCRYPTION_KEYS` (the stored credentials of the MCP tools),
`CHANNEL_ENCRYPTION_KEY` (to decrypt values written before the data keys),
`LOG_REFERENCE_KEY` (the references to values in its logs) and the observability tokens. It
does not receive the token signing key `SECRET_KEY`, `AUDIT_PSEUDONYM_KEY`, the e-mail provider,
or the OAuth and single sign-on client secrets (`OIDC_PROVIDERS`).

- `APP_PROCESS=turn_worker`, set by its manifests, makes a deployed worker check only the
  secrets it receives (`TURN_WORKER_SECRETS` in `app/core/config.py`). Every entrypoint checks
  its process first (`require_process`): the API, the task workers, the schedulers and the
  command line start with `api` only, the turn worker with `turn_worker` only.
- On a deployed worker any read of `SECRET_KEY` raises: its value there would be the
  published default.
- A deployed worker decrypts stored secrets with `DATA_ENCRYPTION_KEYS` and
  `CHANNEL_ENCRYPTION_KEY` only, never with `SECRET_KEY` or a development default
  (`app/core/crypto.py`). A value no key of the worker opens raises `UndecryptableSecret`;
  re-encrypt it on the API with `rotate_secret`.
- **Compose.** The production stack gives the worker `backend/.env` with every other secret
  set to an empty value, which the settings read as unset. The development stacks give it
  `backend/.env` whole, as they do to every process, so in development the worker checks and
  decrypts as the API does.
- **Kubernetes.** The worker reads the ConfigMap and, from the Secret, only the keys of its
  list and the owner login `POSTGRES_USER`. The ConfigMap holds no secret: `OIDC_PROVIDERS`,
  which carries the client secrets, belongs in the Secret.

`backend/tests/test_turn_worker_deployment.py` compares every manifest with the list, and the
settings that the code of the worker reads with the list.

## The agent

The worker runs the agent of the project, `app/agents/turn_agent.py`.

- **Pydantic AI** runs on the worker. Its events are AG-UI events, one run for each segment
  of a turn; the prompt and the history are the complete messages of the conversation. A turn
  that fails ends with a code (`turn_failed`, `turn_timeout`): the text of an error is never
  written to the stream.
- **The other frameworks** do not run on the worker yet: a project generated with one of them
  keeps its turns in the WebSocket handler, and a turn claimed by the worker fails with
  `turn_failed`.
- **Tools and the database.** A tool of the agent reads and writes PostgreSQL only through
  `ctx.deps.sessions`, the sessions of the segment. The worker ends them with the segment, so a
  tool of a turn that timed out or was stopped writes nothing. A tool that opens a connection
  of its own is outside that guarantee: do not write one. A tool result passes only its own
  result: AG-UI events a tool returns or emits are dropped, so a tool cannot end the turn or
  put words in the answer.
- **Custom events.** A custom event a tool emits (`ctx.emit`) reaches the stream as it is, as
  a `CUSTOM` event. Its value is the tool's, not the assistant's words, and it is not stored
  with the answer: a client must never render a `CUSTOM` value as assistant text.
- **Models.** A turn runs only a model of `AI_AVAILABLE_MODELS`, or `AI_MODEL` when it names
  none. A turn stored with another model, one withdrawn since, fails with `turn_failed`.
- **Attachments.** The chat files of a prompt are linked to it when the turn is admitted, in
  the same transaction. A file of another person, one uploaded in another organization, one
  already attached to a message or one that does not exist refuses the turn with
  `attachment_not_available`, and nothing is stored. A prompt attaches 100 files at most
  (`too_many_attachments`), of 50 MB together at most (`too_many_attachment_bytes`). The
  WebSocket route applies the same limits, and links no file already attached. The agent
  reads them as the WebSocket route does: the parsed text of a file is added to the prompt, an
  image is sent to the model as it is. They are input to the model, never events of the
  stream, and they keep their own lifecycle: the retention of a turn leaves them with the
  prompt.
- **A file stays with its message.** Once attached, a file is neither moved to another message
  nor detached nor deleted by its uploader; it goes with its message. To use it again, the user
  uploads it again. The database enforces this: the uploader changes only a file attached to
  no message, and links it only to a message of a conversation they may write.
- **The content of a file is user input.** The text of an attached file, and an image, reach
  the model as the prompt does, with the same trust: a file can carry instructions meant to
  steer the agent (prompt injection). Treat it as input of the user who attached it: the tools
  of the agent act with that user's rights only, and a file grants no more.
- **The WebSocket.** With Pydantic AI, `/ws/agent` admits every prompt as a durable turn and
  delivers the turn's AG-UI events; a disconnect closes the subscription and never stops the
  turn, and a client resumes from its last sequence number. A prompt needs text: files without
  text are refused with `empty_message`.
- **Not yet.** The agent cannot ask the user a question from the worker.

## Incomplete messages

A turn that fails or is stopped keeps the text it produced as an incomplete message. The reader
sees it; it is never sent to a model as history.

- **Where the API says so.** Every response that returns a message carries `status`, `complete`
  or `incomplete`: the messages of `GET /api/v1/conversations/{id}` and
  `GET /api/v1/conversations/{id}/messages`, the answer of
  `POST /api/v1/conversations/{id}/messages`, the latest message in the administrator's list of
  conversations, and the messages of a public link (`GET /api/v1/conversations/shared/{token}`).
- **The export.** `GET /api/v1/conversations/export` carries `status` on each message too. The
  API contract does not show it: the export is described there as a list of free-form objects.
- **A client that rebuilds a history**, to send it to a model of its own or to another system,
  leaves the messages whose `status` is `incomplete` out: their text was cut.
- **Compatibility.** The field is optional in the contract and defaults to `complete`. A client
  generated before it reads the same responses and ignores the field.

## Stopping a turn

Only the person or the API key that started a turn may stop it (`stop_turn` in
`app/services/turns.py`). Anyone else, another editor of the conversation included, is told
that the turn does not exist. A stop of a turn that has ended changes nothing.

- **The flag first.** The stop sets `cancel_requested_at` through the database function
  `app_security.request_turn_stop` and commits it; from then on no worker claims the turn.
- **A queued turn** ends at once as `cancelled`, and its turn start is given back: it does not
  count toward the daily quota. **A waiting turn** ends at once as `cancelled` too.
- **A running turn** is told through Redis and stops at its next event. With Redis down, the
  worker reads the flag at its next lease renewal, 10 seconds at most. Its partial text is
  stored as an incomplete message, the model calls it made are billed, and it counts as one
  turn of the quota. A stop that arrives after the last event of the answer lets the turn
  complete.
- **A turn the stop could not end** (the database failed meanwhile) keeps its flag, and the
  sweep ends it as `cancelled`. The stop says so (`StopOutcome.DEFERRED`): until then the
  conversation still has a turn in progress.
- **A running turn whose worker died** ends as `turn_interrupted` when its lease expires, its
  stop requested or not: the interruption is counted and logged.

## Metrics and logs

The API computes the metrics of the turns from PostgreSQL when Prometheus reads the metrics
endpoint, after its token check (`PROMETHEUS_AUTH_TOKEN`): no port and no secret of their own,
and no counter kept by a worker. One read serves the scrapes of the next five seconds
(`TURN_METRICS_CACHE_SECONDS`), and one read runs at a time. The recent measures cover the last
five minutes (`TURN_METRICS_WINDOW_SECONDS`, in `app/core/turns.py`); the turns that ended are
read through an index of `finished_at` (migration `k0054`). A read that waits longer than
`TURN_METRICS_STATEMENT_TIMEOUT_MS` (a lock, a slow database) ends, and the scrape answers with
`agent_turn_metrics_up 0` before a usual scrape timeout.

| Metric | Meaning |
| --- | --- |
| `agent_turns_queued` | Turns waiting for a turn worker |
| `agent_turns_queued_oldest_age_seconds` | Age of the oldest queued turn |
| `agent_turns_running`, `agent_turns_waiting` | Turns a worker runs; turns waiting for the user |
| `agent_turns_lease_expired` | Running turns whose lease expired and that the sweep has not ended yet |
| `agent_turns_running_per_organization_max` | Most turns one organization runs |
| `agent_turns_organizations_at_running_limit` | Organizations that run `AGENT_TURN_ORGANIZATION_CONCURRENCY` turns |
| `agent_turn_claim_delay_seconds{quantile}` | Time from admission to claim of first segments, 0.5 and 0.95, recent |
| `agent_turn_running_seconds{quantile}` | Running time of the turns that ended (`running_seconds`, summed over their segments, without the time queued or waiting), 0.5 and 0.95, recent |
| `agent_turns_ended{status,error_code}` | Turns that ended recently; expired leases end as `turn_interrupted` |
| `agent_turn_metrics_up` | 0 when the last read of PostgreSQL failed; the endpoint still answers |

No label names an organization: one series per organization would grow with the tenants and
copy their ids to the monitoring system. The busiest organization and the count of those at
their limit answer the question of fairness. The labels of `agent_turns_ended` come from the
closed lists of statuses and error codes.

The time to the first event, the refused admissions, the resyncs and the stream writes refused
or failed are log lines, one structured line each, not metrics: PostgreSQL does not hold them,
and a counter would live in one process (the API runs several Uvicorn processes, and a scrape
reads one of them). The lines name the turn, never its organization.

| Log line | Written by | Fields |
| --- | --- | --- |
| `turn_first_event` | the worker, at the first event of a segment | `turn_id`, `seconds_since_claim`, and `seconds_since_admission` for a first segment |
| `turn_admission_refused` | the API, for every refused admission | `reason`: `organization_queue_full` and `platform_queue_full` are the queue pressure |
| `turn_resync` | the API, for every subscriber sent `keelstone.resync` | `turn_id`, `reason` |
| `turn_event_write_refused`, `turn_event_write_failed` | the writer of a segment | `turn_id`, `mode`, `reason` or `error` |
| `turn_event_write_error` | the writer of a segment, for an error it did not expect | `turn_id` and the traceback |
| `turn_sweep_transcript_dropped` | the sweep, for a transcript it could not keep | `turn_id`, `reason` |
| `turn_subscription_opened` | the API, when a subscriber passes its checks | `turn_id`, `transport`, `subscribers` |
| `turn_subscription_closed` | the API, when a subscription ends | `turn_id`, `transport`, `reason`, `duration_seconds`, `subscribers` |
| `turn_subscription_refused` | the API, for a subscription refused at its open | `transport`, `reason`: `process_capacity` or `principal_capacity` (the cap reached), or `not_found` with `turn_id` |
| `turn_subscription_check_unavailable` | the API, for a check that failed during a subscription | `turn_id`, `error_type` |
| `turn_channel_frame_refused` | the API, for a WebSocket frame refused before any read | `code`: `invalid_frame` or `frame_too_large` |
| `turn_channel_unavailable` | the API, for a WebSocket subscription or stop that could not be checked | `turn_id`, `error_type` |
| `turn_stop_requested` | the API, for every stop it records | `turn_id`, `state`, `principal` (`person` or `key`), `impersonated` |
| `turn_stop_deferred` | the API, for a stop it left to the sweep | `turn_id`, `error_type` |

`seconds_since_admission` compares the clock of the worker with the clock of the database, and
it includes any earlier attempt of the segment that failed before its first event.

The subscribers of a process are counted in its log lines (`subscribers`, after the change;
`transport` is `websocket` for the agent WebSocket), not in a metric: each API process has its
own cap (`AGENT_TURN_SUBSCRIBERS_PER_PROCESS`) and its own pool of Redis connections for them. The `reason` of a closed subscription is `ended` (after a
terminal or wait event), `resync` (the client was sent `keelstone.resync`), `access_revoked` (the
session, the membership or the access to the conversation ended; checked every 30 seconds, and
the turn row between two blocking reads and every 50 events), `check_unavailable` or `client_gone`.

Every transition is one line: `turn_admitted` (queued), `turn_claimed` (running) and
`turn_ended` with `from`, `to` and `code` (a wait or an end). `turn_admitted` and `turn_ended`
are written before the commit of their transaction, so a rollback after them leaves a line for
a change that was not stored. Two exceptions: the deletion of a conversation, an organization
or an account cancels its open turns with one line, `turns_cancelled_by_deletion` with their
number; and a waiting turn that a new prompt of the same person supersedes ends inside
`admit_turn`, in PostgreSQL, with no line of its own (it is counted in
`agent_turns_ended{error_code="superseded"}`).

## Known limits

- The project chat of Pydantic Deep stays bound to its connection: admission refuses a
  conversation of a project as one the caller may not write, without telling that it exists.
- The limit of running turns per organization is read at the claim without a lock. Workers
  that claim at the same instant can exceed it by the number of workers minus one, for a
  moment.
- A Taskiq worker started with the wrong `APP_PROCESS` does not exit: its supervisor restarts
  the child processes, which stop again at the check, so no task runs. The guard of the
  migrations behaves the same way.
- Flower and a hand-run Alembic do not call `require_process`. Neither runs with the
  environment of the turn worker: Flower receives the broker only, and the migrations run with
  the owner login of the API.
- `LOG_REFERENCE_KEY` is a key of its own: a deployed environment refuses it equal to
  `SECRET_KEY`, `AUDIT_PSEUDONYM_KEY` or a data encryption key.
