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

## Grace period

A deploy or a stop waits for the running turns. The grace period of the worker,
`stop_grace_period` in Compose and `terminationGracePeriodSeconds` in Kubernetes, is the time
budget plus the cancel grace plus a margin for the second wait and the last writes. A turn still running when it ends is stopped with the process, and the sweep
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

The events of a turn are a Redis Stream; Valkey also holds the sessions and the rate limit
counters of the API.

- **Limit and policy.** The Compose stacks run Valkey with a memory limit (`VALKEY_MAXMEMORY`,
  default in `ENV_VARS.md`) and `maxmemory-policy noeviction`.
- **A full instance** refuses new writes and evicts nothing. Sessions and counters are kept; a
  running turn completes, and its answer is stored in PostgreSQL, but its subscribers lose the
  live view and reload the conversation (`keelstone.resync`). A policy that evicts would drop
  the keys of running turns, sessions and counters at random instead.
- **The start check.** The worker reads `INFO memory`. A deployed worker refuses to start with a
  policy other than `noeviction`; a missing or unreadable answer and a server without a limit
  are logged as warnings (`stream_memory_unknown`, `stream_memory_unlimited`), and a
  development worker only warns (`stream_memory_evicts`).
- **Kubernetes.** The manifests do not run Valkey: give the instance you run, or the managed
  service, a memory limit and `noeviction` (see the comment of the ConfigMap).
- **Sizing.** A stream lives while its turn runs and for 15 minutes after it ends or waits. Its
  size is about the text of the answer plus a few hundred bytes per event (its metadata), and a turn writes at most 20
  delta events a second. Size the limit for the turns of 15 minutes at your peak, times the
  size of a typical stream, plus the sessions and counters, and keep it below the memory of the
  container. Measure a real stream with `MEMORY USAGE agent:{<organization>:turn:<turn>}:events`
  and the instance with `INFO memory`.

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

## Known limits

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
