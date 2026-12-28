# Architecture map and consolidation plan

This page is the maintainer's map of a generated project: its layers, what each layer may
call, where every cross-cutting rule lives, every rule the database enforces with the test that
proves it, and a measured inventory of duplicated and dead code. It closes with the plan of
issue #108, which consolidates the platform before the beta.

The user-facing description of a generated project is in
[Architecture of a generated project](../concepts/architecture.md). This page is for whoever
changes the template, human or agent.

!!! note "Sources and measurements"
    Paths that start with `app/`, `alembic/` or `tests/` are under `template/backend/`;
    `frontend/` is `template/frontend/`; other paths start at the root of the repository.
    They name the Jinja source with `.jinja` dropped. Line numbers refer to commit `06fc011`.
    The counts were measured on five renders of that commit (defaults;
    `ai_framework=pydantic_deep`; `ai_framework=langgraph`; `task_backend=celery`;
    `task_backend=arq`) and, for Jinja branches, on every valid combination of the questions
    that change the context (6,336 contexts). The method of each
    measurement is stated with its result, so it can be repeated.

## Layers of a generated project

A request crosses the layers from top to bottom. A layer calls the layers below it, never the
ones above, and the database applies its own rules whatever the code above it does.

```mermaid
flowchart TB
  FE[Frontend: routes, components, generated client] -->|HTTPS, JWT or cookies, X-Organization-Id| R
  R[HTTP routes: app/api/routes/v1] --> D[Dependencies and principals: app/api/deps.py]
  D --> S[Services: app/services]
  R --> S
  A[Agents and tools: app/agents] --> S
  W[Workers and schedules: app/worker] --> S
  S --> RP[Repositories: app/repositories]
  RP --> DB[(PostgreSQL with row level security: app/db/tenancy.py)]
  S -->|system_session reason| DB
  S --> O[Outbox: app/services/outbox.py]
  O --> W
```

| Layer | Where | Responsibility | May call | Must not call |
| --- | --- | --- | --- | --- |
| Frontend | `frontend/src/routes`, `frontend/src/components`, `frontend/src/lib`, `frontend/src/client` (generated) | Screens composed of shared components; session and active organization in `lib/session.ts` only | The generated API client | The API by hand, other origins |
| HTTP routes | `app/api/routes/v1/*.py`, `app/api/router.py` | Validate, delegate, return; one file per resource | Dependencies, services | Repositories, SQL |
| Dependencies and principals | `app/api/deps.py` | Who acts (user, API key, workload), the active organization, roles and scopes; binds the principal to the transaction | Services, `app/db/tenancy.py` binders | Business rules |
| Services | `app/services/` (flat modules, or packages for thick domains: `rag/`, `email/`) | Business rules, domain exceptions, audit, outbox events | Repositories, `app/core`, the system session with a reason | Routes, `app/api` |
| Repositories | `app/repositories/` | Data access, one module per table; `flush`, never `commit` | SQLAlchemy | Services |
| Database rules | `app/db/tenancy.py`, `alembic/versions/k*.py` | Row level security, column privileges, security functions, triggers, grants | Nothing above | |
| Workers and schedules | `app/worker/` (`taskiq_app.py`, `celery_app.py`, `arq_app.py`, `tasks/`, `limits.py`) | Run tasks and periodic jobs with limits | Services, `system_session`, `worker_engine` | Routes |
| Agents and tools | `app/agents/` (one assistant per framework, `tools/`, `usage.py`) | Agent turns, tools with the caller's scopes, metering hooks | Services | Repositories, SQL |
| Core | `app/core/` | Settings, security primitives, logging, telemetry, problems, i18n | The standard library and third-party libraries | Services, routes |

Block F adds one process to this map, the turn worker (decision record
[0006](decisions/0006-durable-agent-turns.md)). It is independent of the task backend: it
claims agent turns from PostgreSQL, runs the agent with the principal of the turn bound per
task, and appends the events to one Redis Stream per turn. It calls services and the agents,
as the workers above do. The API no longer runs a turn: it admits one, and its WebSocket and
SSE routes subscribe to the stream. A hand-off between agents stays inside the turn worker, in
the segment that delegates, and crosses no queue.

#### The turn worker

In the template since #129: `app/worker/turn_worker.py` (`python -m app.worker.turn_worker`)
and `app/services/turns.py`. Its agent is the project's (`app/agents/turn_agent.py`): Pydantic
AI since #130; for the other frameworks `no_agent`, which fails a claimed turn with
`turn_failed`, until their slices. It runs in every Compose stack and in the Kubernetes manifests since #131
(`docs/en/concepts/turn-worker.md` of a generated project).

- **Claim.** `LISTEN` on the channel `keelstone_turns`, on a connection of the application
  login, and a poll every second; the poll alone is enough. A process runs `AGENT_TURN_WORKER_CONCURRENCY` turns at once (a count of its
  tasks). The limit of `AGENT_TURN_ORGANIZATION_CONCURRENCY` running turns per organization is
  read at the claim without a lock: it protects fairness, and workers that claim at the same
  instant can exceed it by the number of workers minus one for a moment.
- **Fencing.** The lease lasts 30 seconds and is renewed every 10; every write names the
  attempt of the claim, and one that changes no row stops the turn. A claimed turn is never run
  again. A stop requested before the agent starts, or keys already held by another writer, end or
  leave the turn without a call to the agent.
- **One run per segment.** A segment is one AG-UI run. Its `runId` is derived from the turn id
  and the segment number (`segment_run_id` in `app/core/turns.py`, a version 5 UUID), so the
  `parentRunId` of a continuation is computed and no run id is stored. A run id is an
  identifier, not a secret: whoever may read a turn may compute it. `threadId` is the
  conversation; every event carries `turnId` and `segment` in its metadata, written in one
  place by the stream writer, and a reader adds `seq`.
- **Options.** `TurnOptions` (`app/core/turns.py`) is the one definition of what
  `agent_turn_data.options` holds: model, thinking effort (`thinking_effort`, the name of the
  client's contract), knowledge bases, language and the trace context of the request.
  Admission stores it (`usage_limits.admit_turn` takes a `TurnOptions`) and the worker reads
  it in a system session; options that cannot
  be read fail the turn before its agent runs. The span of a turn continues the trace of the
  request that admitted it.
- **The stored answer.** The worker reads the text, the thinking and the tool calls of a
  segment from the events it writes (`Transcript` in `app/services/turn_events.py`), whatever
  framework produced them, and stores them as one message with the terminal write: complete
  when the turn completed, incomplete otherwise. The stored text is the concatenation of the
  text deltas of the stream. The sources of a knowledge base answer are the result of its
  `search_documents` tool call; there is no separate table. A tool call that never returned is
  stored as failed, without arguments that were cut; arguments that are not a JSON object are
  stored as `{}`. A turn ended by the sweep is read from its stream by the same rule
  (`streamed_transcript`), so it stores its thinking and its tool calls too, whole or not at
  all. Once a segment has ended, nothing its agent says enters the answer or the stream: an
  agent left behind cannot make the stored text differ from the streamed one. The worker
  records an event in the answer before it appends it to the stream, so the stored answer
  never says less than the stream; an append cancelled while in flight (the time budget, a
  stop, a lost lease) counts as a lost event, the terminal event leaves a gap, and readers
  resync to the stored answer.
- **Incomplete messages in the API.** Every answer that returns a message says whether it is
  incomplete: `MessageRead`, `MessageReadSimple` and the messages of a public link have
  `status` (`ReadMessageStatus` in `app/schemas/conversation.py`), and the conversation export
  marks each message. A client that rebuilds a history from the API leaves the incomplete ones
  out. The field is additive in the contract, optional with the default `complete`: a client
  generated before it reads the same answers and ignores it. Pydantic Deep is given a path for
  a history archive (`messages.json`); at the pinned version nothing writes that file, and a
  test fails if a release starts to.
- **Pydantic AI on the worker.** `app/agents/turn_agent.py` runs the assistant for a segment.
  The events are those of `pydantic_ai.ui.ag_ui.AGUIEventStream`; `TurnEventStream` changes
  its edges only: the run starts with the event of the segment, and it writes no
  `RUN_FINISHED` and no `RUN_ERROR`, which are the worker's terminal write. The library's
  `RUN_ERROR` carries the text of the exception; here the error is raised to the worker once
  the open messages are closed, and the turn ends with a code. The prompt and the history are
  the complete messages of the conversation, read through the sessions of the segment; the
  model, the thinking effort, the knowledge bases and the language are those of
  `TurnOptions`, and the agent tells the worker the model that ran (`ran_model`), stored on
  the message. A tool reads and writes PostgreSQL only through `ctx.deps.sessions`, which end
  with the segment, so a tool of a turn that timed out writes nothing; a tool that opens a
  connection of its own is outside that guarantee, and so are the memory capability, the MCP
  toolsets and deep research: the template refuses to render them with Pydantic AI
  (`_post_gen.py`, `tests/test_render.py`), and none is given to a turn. Of the events of a
  tool result only the library's result of that call passes (not the view of an MCP app, since
  the MCP client is refused), and a custom event passes only as a custom event: a tool cannot end or fail the run, put words
  or thinking in the answer, or overwrite another call's result. No provider signature
  (`REASONING_ENCRYPTED_VALUE`) is streamed. Whatever framework wrote the stream, `Transcript`
  keeps text and thinking of the messages open at that point (a start opened them, no end
  closed them), drops a delta outside its message, and keeps the first result of a call. The
  library goes on with text after a thinking in a message it never started (FunctionModel,
  Mistral), and starts a message again before a tool call: `TurnEventStream` starts each
  message once, opens such a message before its delta (under a new id if that one has ended)
  and closes it when the library does or with the stream, so a client builds one message per
  id and the stored answer is the streamed one. The model of `TurnOptions` is one of
  `AI_AVAILABLE_MODELS` (`model_offered` in `app/core/turns.py`, the rule of the WebSocket
  route too): admission refuses another, and the worker fails a turn stored with one. `ask_user`
  answers that no one can be asked until durable waits. The stored expectation of the events
  is `tests/data/pydantic_ai_turn_events.json`. The WebSocket route still runs its own turns
  until it admits durable ones (#132).
- **Usage.** The model calls of a segment are metered under the turn id and are written before
  the terminal write, the calls still running estimated. The metering of a turn then closes: a
  call reported by an agent left behind is not written a second time, and a new call of that
  agent has no payer and is refused (`usage_unattributed_call`, reason `turn_ended`).
- **Time budget.** At `AGENT_TURN_TIME_BUDGET_SECONDS`, summed over the segments, the run is
  cancelled and the turn ends with `turn_timeout`. An agent that ignores its cancellation is
  left behind after five seconds (`turn_agent_abandoned`): it keeps its slot of the process
  until it ends, since the limit counts the agents alive. It loses its principal, so a session
  of the application login it opens sees nothing, and the connections of its segment, whose
  open transactions are rolled back; the stream refuses it. Code that opens a database
  connection of its own, with credentials of its own, is outside this guarantee. A shutdown
  cancels it again, waits a moment, then logs `turn_worker_abandoned_agents` and exits without
  it: an agent that ignores every cancellation does not keep the process alive.
- **Lock order.** Every writer of a turn and its conversation locks the turn first, then the
  conversation (`app/core/turns.py`): the worker and the sweep lock the row, then store the
  answer; a request calls `admit_turn` before it stores the prompt (`admit_prompt`). An
  admission waits up to three seconds for a turn that is ending, whose row is held while the
  final event is written to Redis, and fails with a retryable error if Redis stalls longer.
  Deletions follow the same order: whatever deletes or changes conversations locks their
  turns first, through `app_security.lock_turns` (`agent_turn_repo.lock_of_conversations`); a
  request, whose login cannot lock a turn, through `app_security.lock_conversation_turns`,
  for the owner of the conversation only (`agent_turn_repo.lock_for_deletion`).
- **Principal.** Read again at every claim and bound in the task of the turn. One that is no
  longer in force ends the turn as `cancelled` with `principal_revoked`, with no call to the
  agent.
- **Sweep.** Every five seconds, and exposed for the API (`end_expired`): expired leases
  (`turn_interrupted`), expired waits, and turns never claimed within
  `AGENT_TURN_QUEUE_TIMEOUT_SECONDS` (`turn_not_started`, the turn start withdrawn). The
  answer of a turn whose worker is gone is rebuilt from its Redis Stream and stored as an
  incomplete message, whole or not at all: when the stream is gone, cannot be read, or holds
  more text, thinking, tool arguments and results than `SWEEP_TRANSCRIPT_MAX_CHARACTERS`, no
  message is stored (`turn_sweep_transcript_dropped`). That bound is a memory guard of the
  sweep, which holds what it rebuilds in memory, not a limit of an answer: the worker of a
  segment stores without it. A turn that cannot be ended is logged
  (`turn_sweep_failed`) and stops no other. A continuation queued
  again after a wait has no queue timeout yet (#134).
- **Shutdown.** A termination signal stops the claims; the running turns finish and the process
  exits.
- **Deployment** (#131). One replica with the `Recreate` strategy on Kubernetes. The grace
  period of the worker (`stop_grace_period`, `terminationGracePeriodSeconds`) is the time budget
  plus the cancel grace plus a margin, `turn_worker_grace_seconds` of `copier.yml`; the
  manifests pin `AGENT_TURN_TIME_BUDGET_SECONDS` of the worker to the same source.
- **Secrets** (#131). The worker receives `turn_worker_secrets` of `copier.yml`, and a deployed
  worker checks only those (`APP_PROCESS=turn_worker`, `TURN_WORKER_SECRETS`); it does not
  receive `SECRET_KEY`, `AUDIT_PSEUDONYM_KEY`, the e-mail provider, or the OAuth and single
  sign-on client secrets (`OIDC_PROVIDERS`), and on a deployed worker a read of `SECRET_KEY`
  raises. Every entrypoint checks its process first (`require_process` in
  `app/core/config.py`). Log references are keyed with `LOG_REFERENCE_KEY`, which it receives.
  A deployed worker decrypts stored secrets with `DATA_ENCRYPTION_KEYS` and
  `CHANNEL_ENCRYPTION_KEY` only (`app/core/crypto.py`). The production Compose stack withholds
  the other secrets of `backend/.env` with empty values; Kubernetes passes the listed keys of the
  Secret and the owner login only. `tests/test_turn_worker_deployment.py` compares every
  manifest, and the settings that the worker's code reads, with the list; a setting holding a
  model with a secret field counts as a secret.

### Layer violations measured

An AST scan of the default render found ten imports, in three groups, against the table
above. They become errors once the layer contract test of slice 3 exists.

| Import | Where | Why it matters |
| --- | --- | --- |
| Services import the API layer | `app/services/agent.py:42`, `app/services/agent_session.py:58` (and twice more in that file, `:1959`, `:2619`): `from app.api.deps import get_conversation_service` | A service depends on FastAPI wiring; workers that import the service import the HTTP layer |
| Core imports services | `app/core/config.py:1135` (`app.services.rag.config`), `app/core/user_content.py:25` (`app.services.file_storage`) | Settings cannot be loaded without the RAG service package |
| Dependencies import repositories | `app/api/deps.py:255`, `:480`, `:897`, `:973` | Organization and user resolution bypass the service layer |

## Where each cross-cutting concern lives

| Concern | Python | Database | Tests that hold it |
| --- | --- | --- | --- |
| Principal and organization binding | `app/api/deps.py`: `get_current_user` (`:369`, binds at `:388`), `get_active_organization` (`:483`, binds at `:501`), `resolve_active_organization` (`:508`), WebSocket twins `get_current_user_ws` (`:718`) and `get_active_organization_ws` (`:844`), API keys `authenticate_api_key` (`:1061`, `bind_service` at `:1101`); `app/db/tenancy.py`: `Principal`, `bind_user`, `bind_organization`, `bind_service`, the `after_begin` listener (`:1833`) and `PrincipalScope` middleware; header name `ORGANIZATION_HEADER` in `app/services/session.py:49` and `frontend/src/lib/session.ts` | Transaction-local settings `app.current_user_id`, `app.current_organization_id`, `app.current_principal`, `app.current_scopes`, `app.current_api_key`, `app.current_api_key_lineage`, read by `current_user_id()`, `current_organization_id()`, `is_service()` | `test_a_request_without_principal_sees_nothing`, `test_a_request_without_an_organization_reaches_no_organization_or_personal_data`, `tests/test_tenant_isolation.py`, `tests/test_agent_principal.py` |
| Roles and read-only rules | Role sets in `app/db/models/organization.py` (`ORG_WRITER_ROLES`, `ORG_MANAGER_ROLES`); checks in `app/api/deps.py` (`RoleChecker` `:416`, `RequireOrgRole` `:565`), `app/services/member.py` (`require_writer` `:62`, `read_only_refusal` `:53`) and the copies listed under duplication | `has_org_role()`, `_org_writer` and `_MEMBERSHIP_MANAGER` predicates in `app/db/tenancy.py` | `test_a_viewer_reads_the_organization_content_and_does_not_change_it`, `test_a_viewer_writes_no_file_object_or_rating_in_the_organization`, `test_an_admin_manages_members_and_viewers_only`, `tests/test_rbac_teams.py` |
| API key scopes and lineage | `app/core/api_keys.py` (format, hashing, `Scope`, `SCOPES`), `app/services/api_key.py` (lifecycle), `app/repositories/api_key.py` (`continue_lineage`), `app/api/deps.py` (`require_key_scopes`, `Caller`, `caller_with` `:1219`, aliases `ReadsConversations` and the like) | `key_holds()`, `key_reaches()`, `KEY_CREATES`, lineage triggers, `api_keys.lineage_id` and `conversations.api_key_lineage_id` frozen | `test_an_api_key_reaches_no_more_than_its_scopes`, `test_an_api_key_reaches_only_the_conversations_it_created`, `test_a_key_continues_a_lineage_of_its_organization_by_a_rotation_only`, `tests/test_api_key_routes_postgres.py` |
| System functions and grants | `app/db/session.py`: `system_session(reason)` (36 calls in 15 modules of the default render), `worker_engine`, `worker_sessions` | `SYSTEM_FUNCTIONS` (revoked from the application login), `REVOKE EXECUTE ... FROM PUBLIC`, `GRANT EXECUTE ... TO <tenant role>` in `segregation_statements` | `test_only_the_application_login_executes_the_security_functions`, `test_organization_lock_migration_and_its_downgrade` |
| Triggers | Declared as strings in `app/db/tenancy.py` (`_membership_triggers_statement`, `_key_lineage_triggers_statement`, `_key_period_triggers_statement`, `_key_max_age_trigger_statement`, `_project_member_trigger_statement`, `_session_version_statement`, `_non_decreasing_statement`) | Twelve `CREATE TRIGGER` statements, `app/db/tenancy.py:1599` to `:1707` | See the catalogue below |
| Outbox events and e-mails | `app/services/outbox.py` (`enqueue` `:159`, drain, prune), `app/services/account_emails.py` (e-mail kinds), `app/services/vector_cleanup.py`, `app/services/organization_deletion.py`, `app/worker/tasks/outbox_tasks.py`, `app/services/email/` (providers, templates) | `outbox_events` closed to the application login; two SQL writers insert events directly: `queue_workspace_removal` (`app/db/tenancy.py:1250`) and `queue_key_creator_notices` (`:1336`) | `tests/test_outbox_postgres.py` (33 tests), `tests/test_outbox_worker.py`, `tests/test_email_delivery.py` |
| Retention steps | `app/services/usage_metering.py` (`maintain` `:372`, `_retain` `:437`: usage partitions, daily totals, ended sessions, conversations of ended key lineages), `app/services/outbox.py` (prune), `app/services/account_deletion.py` (purge), `app/worker/tasks/storage_tasks.py` (storage cleanup), `app/services/rag/stale_jobs.py` (stale jobs) | `retention_runs` lease table, closed | `tests/test_usage_postgres.py`, `test_pruning_counts_the_retention_from_when_an_event_finished`, `tests/test_rag_stale_jobs_postgres.py`, `tests/test_account_deletion_postgres.py` |
| Task registration and limits | One module per task family under `app/worker/tasks/`, each written three times (Taskiq, Celery, ARQ); schedules in `app/worker/tasks/schedules.py` (Taskiq), `app/worker/celery_app.py:53` (`beat_schedule`), `app/worker/arq_app.py` (`functions`, `cron_jobs`); limits in `app/worker/limits.py` | None | `tests/test_worker_taskiq.py`, `tests/test_task_dispatch.py`, `tests/test_rag_time_limits.py`, `tests/test_schedule_timezone.py` |
| Metering | `app/services/usage_metering.py` (turn and call accounting, writes in system sessions), `app/agents/usage.py`, `app/repositories/usage_events.py`, `app/services/usage_report.py`, `app/services/usage_limits.py` (budget and quota of new turns, turn starts, budget warnings) | `usage_events`, `usage_daily`, `turn_starts`, `budget_warnings` read-only for the application login | `tests/test_usage_postgres.py`, `tests/test_usage_reads_postgres.py`, `tests/test_budget_warnings_postgres.py` |
| Agent turns and their events (planned: block F, decision record 0006) | Today `app/services/agent_session.py` and `app/api/routes/v1/agent.py` run a turn inside the WebSocket handler. In the template: the event log (`app/services/turn_events.py`, #128) and the turn worker (`app/worker/turn_worker.py`, `app/services/turns.py`, #129: claim, lease, sweep, time budget, the principal of each turn; #130: one run per segment, the stored answer with its thinking and tool calls, usage metered under the turn id, Pydantic AI as its first framework), the other frameworks not on it yet. Planned: a turn service that admits, cancels and answers; the frameworks on the worker; WebSocket and SSE as subscribers | In the template since `k0050` (#126): `agent_turns` read-only for the application login, `agent_turn_data` closed, `messages.turn_id` and `messages.status` (incomplete messages are left out of the model history), the statuses, transitions and error codes in `app/core/turns.py`, the fenced writes in `app/repositories/agent_turn.py`. Since `k0051` (#127): the definer function `app_security.admit_turn` (`app/db/tenancy.py`) holds the budget and quota rule and admits a turn in the transaction of its prompt; `app/services/usage_limits.py` reads the limits and calls it | `tests/test_agent_turns_postgres.py`, `tests/test_turn_admission_postgres.py`, `tests/test_turn_events.py`, `tests/test_turn_worker_postgres.py` and the turn tests of `tests/test_segregation_postgres.py`; then the tests named by the slices of decision record 0006 |
| Logging privacy | `app/core/log_privacy.py`, `app/core/logging.py` (redaction, JSON records), `app/core/telemetry_context.py`, `app/core/audit.py`, `app/worker/telemetry.py` | Audit table append-only | `tests/test_log_trap.py`, `tests/test_file_names_out_of_logs.py`, `tests/test_audit_secrets.py`, `tests/test_model_repr.py` |
| Settings | `app/core/config.py` (96 settings in the default render), `app/core/secret_rules.py`, `.env.example`, decision record 0005 | None | `tests/test_settings.py`, `tests/test_production_settings.py` |

## Database security rules

Every rule below is declared in `app/db/tenancy.py` and applied by
`segregation_statements(tables)`. A migration that changes a rule calls
`segregation_statements` again, so the migration in the "Installed by" column is the first one
that applies the rule; each later rules migration (`k0006`, `k0008`, `k0010`, `k0012`, `k0013`,
`k0015`, `k0020` to `k0028`) applies it again. Counts on the Pydantic Deep render, the largest:
27 tables with policies, 78 policies, 46 security functions, 17 triggers (read from the catalogue
of a schema built by `segregation_statements`, at #126).

### Roles, grants and column privileges

| Rule | Purpose | Tables | Installed by | Test |
| --- | --- | --- | --- | --- |
| Tenant role `<slug>_tenant`, `NOLOGIN NOBYPASSRLS`; default privileges revoked (`role_statements`) | The application login cannot bypass the policies; a table created later stays closed | All | `k0004` | `test_tables_created_later_stay_closed_to_the_application` |
| Application login (`login_statements`, `_ROLE_NAME`), password as a SCRAM verifier (`password_statement`) | A login without ownership; no password in the statement text | Roles | `k0004` | `test_the_application_login_name_cannot_carry_sql`, `test_any_password_creates_a_working_application_login`, `tests/test_rotate_database_passwords.py` |
| Security schema `app_security`: `EXECUTE` revoked from `PUBLIC`, granted to the tenant role, revoked again for `SYSTEM_FUNCTIONS` | Definer functions run with the owner's rights: only the application login calls them, and never the system ones | Functions | `k0004`; `SYSTEM_FUNCTIONS` from `k0023` | `test_only_the_application_login_executes_the_security_functions` |
| `GRANT EXECUTE` on `audit_detail_strings(jsonb)` | The audit index is usable without the right of `PUBLIC` | `app_admin_audit_logs` | `k0015` | `test_the_application_login_writes_entries_without_the_right_of_public` |
| `CLOSED_TABLES`: row level security without policy, every privilege revoked (the one list of tables without policies; `UNISOLATED_TABLES` went with credit billing, #108) | No request reads or forges migrations, outbox events, retention leases or the content of agent turns | `alembic_version`, `outbox_events`, `retention_runs`, `agent_turn_data` | `k0004`, `k0011`, `k0022`, `k0050` | `test_read_only_and_closed_tables_grant_the_application_login_no_more`, `test_every_closed_table_is_closed_after_an_upgrade`, `test_the_application_login_cannot_read_or_write_the_outbox`, `test_a_grant_by_mistake_still_shows_the_application_login_no_event`, `test_every_table_has_policies_or_a_reason_to_be_closed` (both ways) |
| `READ_ONLY_TABLES`: `SELECT` only | Usage, turn starts, budget warnings and agent turns cannot be forged | `usage_events`, `usage_daily`, `turn_starts`, `budget_warnings`, `agent_turns` | `k0022`, `k0028`, `k0029`, `k0050` | `test_read_only_and_closed_tables_grant_the_application_login_no_more`, `test_usage_is_read_by_the_admins_of_its_organization_only`, `test_a_partition_created_by_the_task_is_not_readable_by_the_application_login`, `test_usage_limits_migration_and_its_downgrade`, `test_budget_warnings_migration_and_its_downgrade` |
| `UNCHANGEABLE_TABLES`: no `UPDATE` privilege and no `UPDATE` policy (one rule with `UNDELETABLE_TABLES` and `READ_ONLY_TABLES`, `_withheld`) | No request changes a message: a member with an edit share cannot move another person's message into a conversation of their own and delete it, nor rewrite one so that invented text reads as a model answer | `messages` | `k0050` | `test_a_message_is_written_once_and_never_changed_by_a_request`, `test_read_only_and_closed_tables_grant_the_application_login_no_more` |
| `HIDDEN_COLUMNS` | Password hashes are read in system sessions only; nor is the administrator's session of an impersonated turn, nor the idempotency key of a turn and the hash of its request | `users.hashed_password`, `agent_turns.actor_session_id`, `agent_turns.idempotency_key`, `agent_turns.request_hash` | `k0004`, `k0050`, `k0051` | `test_password_hashes_are_hidden_from_the_application`, `test_a_turn_is_read_with_its_conversation_and_its_data_by_no_request`, `test_turn_admission_migration_and_its_downgrade` |
| `FROZEN_COLUMNS`: `UPDATE` granted on every other column | Owner, tenant, location and grants of a row are set at creation or by the system | 14 tables, 63 columns | `k0004` and the migration that adds each column | 47 columns attacked by a test; **17 without a test**: `users.oauth_provider`, `users.external_user_id`, `users.purge_started_at`, `chat_files.user_id`, `chat_files.organization_id`, `chat_files.stored_object_id`, `stored_objects.user_id`, `stored_objects.previous_backend`, `stored_objects.previous_key`, `rag_documents.knowledge_base_id`, `rag_documents.collection_name`, `projects.container_name`, `projects.volume_name`, `user_sessions.created_at`, `user_sessions.last_seen_at`, `user_sessions.user_agent`, `user_sessions.ip_prefix` |
| `NON_DECREASING_COLUMNS` (`refuse_decrease` trigger) | Ended sessions and voided links do not come back; the fencing token, the segments and the sequence numbers of a turn only grow | `users.token_epoch`, `users.magic_link_epoch`, `agent_turns.attempt`, `agent_turns.segment`, `agent_turns.last_seq` | `k0009`, `k0050` | `test_a_user_cannot_revive_ended_sessions_or_change_the_address`, `test_a_turn_counts_claims_segments_and_running_time_by_the_database_clock` |

The frozen-column count is a lower bound of what is missing: a column counts as tested when a
test function both updates its table and assigns the column, which some incidental updates in
system sessions satisfy.

### Policies by table

| Table | Rule in one line | Installed by | Tests |
| --- | --- | --- | --- |
| `users` | Read self and co-members; update self | `k0004` | `test_a_user_cannot_grant_itself_privileges`, `test_password_hashes_are_hidden_from_the_application` |
| `organizations` | Members in force read; the creator reads it until its first member; owners and admins update in the active organization (budget and quota included, `k0028`); owners delete; no personal or populated insert | `k0004`, `k0021`, `k0023`, `k0025` | `test_organizations_and_members_are_visible_to_members_only`, `test_a_creator_becomes_owner_once_and_cannot_come_back`, `test_a_personal_organization_is_made_by_the_system_only` |
| `organization_members` | Not API keys; owners manage all, admins members and viewers only; the creator becomes the first owner once | `k0004`, `k0021` | `test_nobody_joins_an_organization_by_writing_a_membership`, `test_an_admin_manages_members_and_viewers_only`, `tests/test_member_suspension_postgres.py` |
| `invitations`, `api_keys` | Owners and admins of the organization; no deletion of keys (`UNDELETABLE_TABLES`, `k0026`) | `k0004` | `test_api_keys_and_invitations_need_owner_or_admin`, `test_a_manager_cannot_delete_and_reinsert_a_key_to_escape_its_expiry` |
| `conversations` | In the active organization; author, shares, or the API key lineage that created it; writers create; `conversation_access` decides changes | `k0004`, `k0012`, `k0023`, `k0024` | `test_conversations_are_private_to_their_author_even_in_the_same_organization`, `test_a_conversation_is_read_in_its_organization_only`, `test_conversations_cannot_be_created_for_someone_else_or_another_organization`, `test_an_api_key_reaches_only_the_conversations_it_created` |
| `conversation_shares` | Written by the conversation's owner, only to active members of its organization | `k0004`, `k0021` | `test_a_share_grants_nothing_outside_the_conversations_organization`, `test_a_share_cannot_be_moved_to_a_conversation_its_author_does_not_own` |
| `messages`, `tool_calls` | Follow the conversation; a request inserts complete messages of no turn only and updates none (`UNCHANGEABLE_TABLES`); the owner of the conversation deletes | `k0004`, `k0050` | `test_a_message_is_written_once_and_never_changed_by_a_request`, `test_nobody_writes_into_another_users_conversation`, `test_tool_calls_and_documents_are_written_only_with_write_access` |
| `message_ratings` | Own rating of a readable message; written only by writers | `k0004`, `k0023` | `test_a_viewer_writes_no_file_object_or_rating_in_the_organization` |
| `chat_files` | Uploader before attachment, then the message; personal ones in the personal organization only | `k0004`, `k0023` | `test_an_attached_file_follows_its_conversation`, `test_personal_resources_are_reached_in_the_personal_organization_only` |
| `user_slash_commands` | Their user | `k0004` | `test_slash_commands_belong_to_their_user` |
| `stored_objects` | Owner, organization members in the active organization, API keys for documents with a scope; key derived from owner and id | `k0005`, `k0023`, `k0024` | `test_stored_objects_are_visible_to_their_owner_only`, `test_an_own_object_cannot_point_at_another_owners_bytes`, `test_a_stored_object_is_not_created_as_a_storage_migration` |
| `knowledge_bases` | By scope (personal, organization, application); writers change; no default created by a request | `k0004`, `k0006`, `k0008` | `test_knowledge_bases_follow_their_scope`, `test_a_knowledge_base_keeps_its_scope_owner_and_collection`, `test_two_knowledge_bases_cannot_share_a_collection` |
| `rag_documents` | Follow their knowledge base; API keys add documents with `knowledge:write` | `k0004`, `k0006`, `k0024` | `test_a_document_cannot_be_planted_in_another_tenants_knowledge_base`, `test_an_api_key_reaches_no_more_than_its_scopes` |
| `sync_sources`, `sync_logs` | Members read, writers change, a personal knowledge base's stay private; never API keys | `k0004`, `k0006` | `test_a_viewer_reads_the_organization_content_and_does_not_change_it`, `test_a_personal_knowledge_base_keeps_its_documents_and_sources_private` |
| `user_sessions` | Their user reads and ends them | `k0020` | `test_sessions_are_read_and_ended_by_their_user_only` |
| `projects`, `project_members` (Pydantic Deep only) | Members in force of the organization by project role, never above the organization role | `k0023` | `test_a_project_is_reached_in_its_organization_by_its_members_in_force`, `test_a_viewer_of_the_organization_is_at_most_a_viewer_of_its_projects`, `test_project_members_hold_a_member_role_and_are_checked_by_managers_only` |
| `usage_events`, `usage_daily`, `turn_starts`, `budget_warnings` | Owners and admins read | `k0022`, `k0028`, `k0029` | `test_usage_is_read_by_the_admins_of_its_organization_only`, `test_members_viewers_suspended_admins_and_other_organizations_read_nothing`, `test_warnings_are_read_by_the_admins_of_the_organization_and_written_by_the_platform_only` |
| `agent_turns` | Read with the conversation (`conversation_access`), by an API key only for the turns of its lineage; written by the platform only, a new turn through `app_security.admit_turn`, which takes its principal from the transaction | `k0050`, `k0051` | `test_the_principal_of_a_turn_comes_from_the_transaction_and_from_no_argument`, `test_a_turn_is_read_with_its_conversation_and_its_data_by_no_request`, `test_an_api_key_reaches_only_the_turns_of_its_lineage`, `test_the_application_login_writes_no_turn` |
| `app_admin_audit_logs` | Insert only, with the acting user or the acting key's organization | `k0004`, `k0020` | `test_the_audit_log_is_append_only_for_the_application`, `test_only_the_system_writes_audit_entries_without_an_actor` |
| `organization_creations` | Insert only, the person's own creation; counted and deleted by the platform | `k0031` | `test_the_application_login_cannot_read_or_change_the_record`, `test_deleting_organizations_does_not_free_the_limit` |

Every table has at least one test. `test_every_table_has_policies_or_a_reason_to_be_closed`
fails when a table of the models is in none of the declarations.

### Security functions

All in the schema `app_security`, created by `_functions(schema)`. "Definer" functions run as
the owner, with `search_path = pg_catalog, <schema>, pg_temp`.

| Function | Kind | Purpose | Test |
| --- | --- | --- | --- |
| `current_user_id`, `current_organization_id`, `is_service`, `current_api_key_id`, `current_api_key_lineage` | Invoker | Read the principal from the transaction | `test_a_request_without_principal_sees_nothing` |
| `key_holds`, `key_reaches` | Invoker | Scopes and lineage of the acting key | `test_an_api_key_reaches_no_more_than_its_scopes`, `test_an_api_key_reaches_only_the_conversations_it_created` |
| `in_organization`, `has_org_role`, `shares_organization`, `own_personal_organization`, `acting_personally`, `created_organization`, `knowledge_base_collection` | Definer | Membership predicates of the policies, members in force only | Policy tests above; `test_a_suspended_member_reaches_nothing_of_the_organization` |
| `conversation_access`, `conversation_base_access`, `conversation_member`, `attached_object`, `conversation_project_role` | Definer | Who reads or edits a conversation and its files | `test_shared_conversations_are_readable_not_writable_with_view_permission`, `test_an_attached_file_follows_its_conversation` |
| `project_role`, `project_role_of`, `project_organization_member` | Definer | Project roles (Pydantic Deep) | `test_a_viewer_of_the_organization_is_at_most_a_viewer_of_its_projects` |
| `lock_organization`, `lock_own_membership`, `lock_conversation_member` | Definer, volatile | Serialise membership changes | `test_two_exits_of_one_organization_decide_one_after_the_other`, `test_two_exits_that_wait_on_each_other_do_not_deadlock`, `test_organization_lock_migration_and_its_downgrade` |
| `drop_shares_outside_organization`, `drop_unread_kept_conversations` | Definer, volatile | Clean-up after a membership ends | `test_shares_and_links_end_with_the_membership`, the `test_a_kept_conversation_goes_when_*` tests |
| `hand_over_projects`, `queue_workspace_removal`, `drop_project_members_outside_organization`, `organization_successor`, `drop_project_shares_of`, `queue_key_creator_notices` | System only (`SYSTEM_FUNCTIONS`) | End of a membership: succession, project hand-over, outbox events | `test_a_removed_owner_hands_projects_over_and_does_not_get_them_back`, `test_a_project_passes_to_the_oldest_owner_of_the_organization`, `test_the_owners_are_told_when_the_creator_of_keys_in_force_leaves_or_is_demoted` |

`is_member` and `has_members`, which no policy called, were removed in #108 (`k0030`). Their
frozen text (`app/db/retired_functions.py`) is what the migrations use: `k0021` creates them, the
downgrade of `k0030` recreates them with their privileges, and the downgrade of `k0021` writes
`has_members`, which its rule reads.

The project functions are created in every render, also where no project table exists; they
check `to_regclass` at run time (`app/db/tenancy.py`, `project_tables_missing`). In four of the
five measured renders they are SQL that no answer set can reach.

### Triggers

| Trigger | Table and event | Purpose | Installed by | Test |
| --- | --- | --- | --- | --- |
| `keelstone_token_epoch_ends_sessions` (`end_user_sessions`) | `users`, after update of `token_epoch` | Raising the session version ends the registry rows | `k0020` | `test_raising_the_session_version_ends_every_row`, `test_the_migrated_users_table_guards_its_sessions` |
| `keelstone_<column>_never_decreases` (`refuse_decrease`) | `users`, before update of `token_epoch`, `magic_link_epoch`; `agent_turns`, before update of `attempt`, `segment`, `last_seq` | Session version, link epoch and the counters of a turn only grow | `k0009`, `k0050` | `test_a_user_cannot_revive_ended_sessions_or_change_the_address`, `test_a_turn_counts_claims_segments_and_running_time_by_the_database_clock` |
| `keelstone_turn_status_follows_the_state_machine` (`refuse_turn_transition`) | `agent_turns`, before insert and update of `status`; fires always, as the counters' triggers of this table do (`ENABLE ALWAYS`) | A turn is admitted queued at attempt, segment and sequence 0, and a change of status that is not a transition of decision record 0006 is refused, for every login and in replica mode. The function is created with the table and dropped by the downgrade | `k0050` | `test_a_turn_is_admitted_queued_at_attempt_zero_with_counters_that_are_not_negative`, `test_the_rules_of_a_turn_hold_for_a_session_in_replica_mode`, `test_every_transition_of_the_record_is_accepted_and_every_other_pair_is_refused` |
| `keelstone_membership_end_drops_shares` | `organization_members`, after delete | Drops what a departing member leaves granting nothing | `k0021` | `test_shares_and_links_end_with_the_membership`, `test_a_kept_conversation_goes_when_its_last_reader_leaves` |
| `keelstone_first_membership_populates` (`mark_populated`) | `organization_members`, after insert | Marks the organization populated | `k0021` | `test_a_removed_creator_neither_reads_nor_rejoins_the_organization` |
| `keelstone_demotion_notifies_owners` | `organization_members`, after update of `role` (with e-mail) | Tells the managers when the creator of keys is demoted | `k0024` | `test_the_owners_are_told_when_the_creator_of_keys_in_force_leaves_or_is_demoted`, `test_repeated_demotions_send_one_notice_a_day_per_owner` |
| `keelstone_key_lineage_of_organization` | `api_keys`, before insert | A new key continues a lineage only by rotation | `k0024` | `test_a_key_continues_a_lineage_of_its_organization_by_a_rotation_only` |
| `keelstone_key_deletion_locks_lineage`, `keelstone_lineage_end_drops_conversations` | `api_keys`, before and after delete | The last key of a lineage takes its conversations with it | `k0024` | `test_concurrent_deletions_of_the_last_keys_of_a_lineage_delete_its_conversations` |
| `keelstone_key_max_age_loosened_by_owner` | `organizations`, before update of `api_key_max_age_days` | Only an owner raises or removes the maximum key age | `k0025` | `test_an_administrator_tightens_the_maximum_key_age_and_only_an_owner_loosens_it`, `test_key_policy_migration_and_its_downgrade` |
| `keelstone_key_issued_within_policy` | `api_keys`, before insert | A key a person inserts is created now and expires in the future, within the longest lifetime and the maximum age of its organization | `k0026` | `test_a_manager_cannot_delete_and_reinsert_a_key_to_escape_its_expiry`, `test_key_period_bounds_migration_and_its_downgrade` |
| `keelstone_key_revocation_kept` | `api_keys`, before update of `revoked_at` | A revocation only stays or comes earlier | `k0026` | `test_a_revoked_key_stays_revoked` |
| `keelstone_project_member_end_drops_shares` | `project_members`, after delete | A former project member keeps no share or link | `k0023` | `test_a_link_of_a_project_chat_ends_with_its_creator_project_role`, `test_a_viewer_or_a_former_project_member_writes_nothing_in_a_project_chat` |

### SQL built by string formatting

`app/db/tenancy.py` builds every statement with f-strings and `str.replace`. The interpolated
values are code constants (table, column, role and function names, scope values, enum values),
the schema name from the migration context, and the login name and password of the deployment.

| Source of the value | Where | Protection today | Risk |
| --- | --- | --- | --- |
| Constants of the code (tables, columns, roles, scopes, enum values) | Throughout; quoted by hand in six places (`:351`, `:455`, `:891`, `:1206`, `:1686`, `:1720`) | None needed while the values are literals | Low: a future constant with a quote breaks the SQL; an injection needs a code change |
| The security schema, written `@` and replaced (`_resolve`, `str.replace('"@"', ...)`) | `table_statements`, `_functions` | The schema comes from the migration (`public` in practice) | Low; the placeholder `@` would also match an `@` inside a string literal of a rule |
| Login name `POSTGRES_APP_USER` | `login_statements`, `password_statement` | `_ROLE_NAME` regular expression, tested | Low |
| Password | `password_statement` | Never in the text: a SCRAM verifier is computed in Python | Low |
| Column privileges | `_column_statements` | `quote_ident` and `format('%I')` inside PL/pgSQL | Low |
| Downgrade rules rewritten by text (`without_key_owners`, `without_projects`, `ACTIVE_ORGANIZATION_K0022`, `.replace` in `k0012`, `k0021`, `k0023`) | `app/db/tenancy.py:237`, `:478`, `:496`; 17 references in the migrations | Tests of some downgrades | **Medium**: a change of a predicate's text silently stops the replacement from matching, and the downgrade applies the head rule. This is the main source of defects introduced by fixes. |

## Duplication and dead code

### Jinja branches and files that no answer set reaches

Method: every `if`, `elif` and `else` of the 487 Jinja files was evaluated against the 6,336
valid combinations of the questions that change the context (`web_frontend`, `task_backend`,
`ai_framework`, `llm_provider`, `vector_database`, `ci_provider`, `kubernetes`, `logfire`,
`languages`), with every computed variable of `copier.yml` and `copier/vstorm.yml`. A branch is
dead when its condition is false in every context.

| Measure | Result |
| --- | --- |
| Branches evaluated | 3,923 (18 not decidable: loop variables) |
| Dead branches | 1,128 |
| Lines inside dead branches | 17,950 of 148,217 template lines (12.1%) |
| Files dead as a whole | 41 |
| Variables of `copier/vstorm.yml` fixed to false in every answer set | 80 |
| Backend files of the template rendered by none of the five measured renders | 130 of 580 (a few are docstring-only packages that the post-generation hook removes by design) |

The largest dead conditions, by lines: `use_telegram or use_slack` 2,524; `enable_billing`
1,766; `use_sqlmodel` 1,578; `enable_webhooks and use_database` 936; `enable_admin_panel` 884;
`enable_billing and enable_credits_system` 862; `enable_billing and enable_teams` 702;
`use_all_pdf_parsers` 558; `enable_charts` 414; `use_prefect` 372; `include_example_crud` 366;
`enable_rag and enable_google_drive_ingestion` 351; `use_delegated_auth` 338. The `else` of
fixed-true options (`not enable_teams`, `not use_jwt`, `not use_postgresql`) adds 685 lines.

Files dead as a whole include the chat channels (`app/services/channels/*`, `app/api/routes/v1/slack_webhook.py`, `telegram_webhook.py`, `channels.py`, the three `channel_*` models, `app/core/channel_crypto.py`, `app/commands/channel.py`), the example CRUD (`items` route, model, repository, schema, service, migration `0021`), the RAG connectors and sources for Google Drive and S3, `app/services/rag/image_describer.py`, the agent tools `chart_tool.py`, `fetch_url.py`, `web_search.py`, `app/services/agent_invocation.py`, `app/worker/prefect_app.py`, `app/worker/tasks/cleanup_tasks.py` and `email_tasks.py`, migrations `0019`, `0020`, `0026`, and their tests. Most are upstream code behind options that `FIXED_OPTIONS` in `scripts/upstream/build_vstorm_context.py` turns off.

### Rendered modules that nothing imports

Method: an import graph of each render (AST imports plus string references in configuration
files); command modules are reached by the discovery of `app/commands/__init__.py`.

| Module | Renders | Note |
| --- | --- | --- |
| `app/worker/background/__init__.py` (`fire_and_forget`) | All five | The in-process fallback for a project without a task queue; every answer set has one |
| `app/agents/utils.py` | Pydantic Deep | Imported by the other assistants only |

### Functions and classes never called

Method: vulture 2.16 at 60% confidence on `app`, `cli`, `alembic` and `tests` of the default
render, with route, task, command, validator and fixture decorators ignored (129 findings),
then each name searched in all five renders. Vulture reports 60% for every unused function,
so each finding below was confirmed by the search: none of them is referenced in any render.

| Where | Never called |
| --- | --- |
| `app/core/sanitize.py` (upstream) | `sanitize_html`, `sanitize_filename`, `sanitize_string`, `sanitize_email`, `sanitize_numeric`, `escape_sql_like` |
| `app/core/exceptions.py` | `DatabaseError`, `InternalError` |
| `app/schemas/base.py`, `app/schemas/user.py` | `BaseResponse`, `ErrorResponse`, `serializable_dict`, `UserInDB` |
| `app/services/email/` | `EmailProviderError`, `EmailUnsubscribedError`, `EmailSuppressedError`, `send_newsletter_welcome` |
| Repositories | `chat_file.sum_size_for_user`, `conversation_share.user_has_access`, `invitation.expire_stale`, `knowledge_base.get_documents_count`, `member.has_owner`, `member.list_orgs_for_user`, `rag_document.sum_filesize_for_org` |
| Services | `knowledge_base.create_default_for_org`, `message_rating.get_message_ratings`, `rag/ingestion.from_settings`, `rag/retrieval.retrieve_by_document` (two definitions), `rag/vectorstore.is_addressable_collection_name`, `usage_metering.current_turn` (`:186`) |
| Agents and commands | `agents/assistant.run_agent` (`:516`), `commands/rag._tenant` (`:329`) |
| Keelstone | `app/db/tenancy.current_principal` (`:1806`), `worker/background.fire_and_forget` |
| Dependencies (`app/api/deps.py`) | `RequireOwner` (`:587`); `require_api_scopes` (`:1128`) is used by tests only. `get_current_active_superuser`, `CurrentSuperuser` and `CurrentAppAdmin` were removed in #108 |

In total 33 names are defined and never used in any render, plus five dependency aliases. The
rules file of generated projects, `template/.claude/rules/api-conventions.md`, and
`docs/en/concepts/tenancy-and-api-keys.md` teach `require_api_scopes`, which no route uses
(the routes use `caller_with`): an agent that follows the documented pattern writes code on a
path no route takes.

### Settings

Method: every field of `Settings` in `app/core/config.py` searched outside its declaration, in
each render. All 96 settings of the default render (102 with Pydantic Deep) are read: nine are
read only inside `config.py`, by the properties that build the database and Redis URLs, the RAG
settings and `default_thinking_effort`, which other modules read. No dead setting was found;
decision record 0005 holds.

### Repeated patterns

| Pattern | Copies | Where |
| --- | --- | --- |
| "Viewers are read only" | 9 | `app/services/member.py:70` (`require_writer`), `app/services/knowledge_base.py:492`, `app/services/conversation_share.py:89`, `app/services/agent.py:550`, `app/services/project.py:118`, `:373`, `app/api/deps.py:871`, `app/repositories/member.py:103`, SQL `_org_writer` (`app/db/tenancy.py:354`) |
| "An admin manages members and viewers only" | 4 | `app/services/member.py:20` (`_ADMIN_ASSIGNABLE_ROLES`), `app/services/invitation.py:33` (`_ADMIN_INVITABLE_ROLES`), `app/db/tenancy.py:320` (`_MEMBERSHIP_MANAGER`, roles as literals), `frontend/src/lib/organizations.ts:68` |
| Organization roles written as SQL literals while `ORG_MANAGER_ROLES` and `OrgRole` exist | 6 lines | `app/db/tenancy.py:317`, `:321`, `:322`, `:546`, `:547`, `:549` (`ARRAY['owner', 'admin']`, `ARRAY['owner']`, `ARRAY['admin']`, `('member', 'viewer')`) |
| Platform administrator | 1 source since #108 | Was two: the role (`is_platform_admin`) and the `is_app_admin` column (`_require_app_admin`). The column and the parallel check are gone (`k0030`); `User.has_role` reads the role |
| HTTP and WebSocket principal resolution | 2 each | `get_current_user` and `get_current_user_ws`; `get_active_organization` and `get_active_organization_ws` (`app/api/deps.py:369`, `:718`, `:483`, `:844`) |
| `SECURITY DEFINER SET search_path` written inline instead of `definer_clause` | 12 | `app/db/tenancy.py:918`, `:946`, `:1161`, `:1188`, `:1215`, `:1232`, `:1244`, `:1266`, `:1317`, `:1330`, `:1357`, `:1380` (`definer_clause` covers only `LANGUAGE sql`) |
| `CREATE TRIGGER` written by hand, with its own "column exists" guard | 9 | `app/db/tenancy.py:1599` to `:1707` |
| Function lists kept beside the definitions | 3 | `SYSTEM_FUNCTIONS`, `KEY_LINEAGE_FUNCTIONS`, the function names in `test_migrations.py:660` |
| SQL quoting of a list of literals | 6 | `app/db/tenancy.py:351`, `:455`, `:891`, `:1206`, `:1686`, `:1720` |
| "Tables that exist" helper in migrations | 7 | `k0004:27`, `k0006:46`, `k0008:34`, `k0011:66`, `k0021:78`, `k0023:143`, `k0024:91` |
| A task written once per backend | 97 backend branches in 25 modules of `app/` | `app/worker/tasks/rag_tasks.py` (13 branches), `storage_tasks.py` (9), `rag_sweep_tasks.py` (6), `retention_tasks.py`, `outbox_tasks.py`, `account_deletion_tasks.py` (5 each), `app/services/rag_sync.py` (6), `sync_source.py`, `rag_document.py` (4 each) |
| Enqueue constants | 2 copies each | `ENQUEUE_TIMEOUT` at `outbox_tasks.py:27` and `account_deletion_tasks.py:27`; `PUBLISH_RETRY_POLICY` at `outbox_tasks.py:59` and `account_deletion_tasks.py:48`; `enqueue_drain` and `enqueue_purge` three times each |
| Schedules | 3 copies of each | `app/worker/tasks/schedules.py:35` to `:80`, `app/worker/celery_app.py:53` to `:105`, `app/worker/arq_app.py:108` to `:125`. They had already drifted: the low-credit alert ran every four hours on Celery and every hour on ARQ (dead code, removed with credit billing in #108, but the drift was real) |
| Outbox event writers | 2 languages | Python `enqueue` (`app/services/outbox.py:159`) and SQL `INSERT INTO outbox_events` (`app/db/tenancy.py:1250`, `:1336`): kinds and idempotency keys are written in both |
| Retention steps | 5 schedules, 1 lease | Only `usage_metering.maintain` takes the `retention_runs` lease; outbox prune, account purge, storage cleanup and the stale RAG sweep have their own scheduling. Session and key-lineage retention live in the metering module |

## Consolidation plan

The plan executes issue #108 in vertical slices of about 800 changed lines. Each slice is
green on the render matrix and keeps the existing suites green: they are the behaviour
contract. The segregation contract is: `test_segregation_postgres.py`, `test_migrations.py`,
`test_member_suspension_postgres.py`, `test_account_deletion_postgres.py`,
`test_organization_deletion_postgres.py`, `test_api_key_routes_postgres.py`,
`test_api_keys_postgres.py`, `test_invitations_postgres.py`, `test_usage_postgres.py`,
`test_usage_reads_postgres.py`, `test_outbox_postgres.py`, `test_kb_authorization.py`,
`test_tenant_isolation.py`, `test_rag_tenancy.py`, `test_schema_equivalence_postgres.py`, on
the default and the Pydantic Deep render.

The order puts the guards first, so each later slice is checked by them; removes dead code
before the refactors, so they move less code; and puts the security refactor behind a golden
test of the SQL it generates.

| Slice | Goal | Files | Behaviour contract | Risk tier |
| --- | --- | --- | --- | --- |
| 1. Map (this page) | The map, the catalogue, the inventory and the plan | `docs/en/project/architecture.md`, Italian edition, navigation | `just check`, `just docs` | Small |
| 2. Reachability guard | A tool and a test that list, for the answer space: Jinja branches no context reaches, template files no render produces, rendered modules nothing imports, settings nothing reads. Today's findings go in a baseline that may only shrink | In the repository: `scripts/reachability.py`, `tests/test_reachability.py`, `tests/reachability_baseline.toml`, `justfile` | `just test` | Small (tooling) |
| 2a. Schema equivalence (added after #111, which found a migration that did not grant the application login a new column) | The security tests build their schema with `create_all` and `segregation_statements`; production runs the migrations. A test builds one database each way and compares, for the tenant role and the application login, table and column privileges, owners, row level security, policies, rewrite rules, triggers, the functions of the security schema (arguments, definer, settings, privileges, bodies), the privileges of every schema, columns, defaults and constraints, and prints a diff of the two catalogues. No partition of `usage_events` may be granted to the application. Declared differences only, each with its reason and checked as still needed: `EXCEPTIONS` (`alembic_version`, the monthly partitions of `usage_events`) and `ONE_WAY_DEFAULTS` (ids and counters); every other default compares both ways, so the models declare the server defaults of roles, scopes and flags. The same catalogue checks that downgrading the latest migration and upgrading again gives a fresh upgrade's. It runs in the pull request gate whenever a migration, the rules, a model or the test schema change, on the default and the Pydantic Deep project | `template/backend/tests/test_schema_equivalence_postgres.py`, `tests/postgres.py` (`create_segregated_schema`), `app/db/models/*` (server defaults), `scripts/affected.py` (`RULES`), `tests/test_generated.py`, the testing guide | Segregation contract; the test fails on a forgotten grant or policy | Security |
| 3. Dead code out | Remove what slice 2 lists, area by area (one pull request each: billing and credits; chat channels; upstream agent tools and RAG options; other fixed-off options; the 33 unused names and five aliases). Fixed-off upstream branches are pruned by the upstream import (`scripts/upstream/`), so a re-sync re-applies the pruning instead of conflicting. A layer contract test (an AST test: routes import no repository, services import no `app.api`, core imports no service) | `scripts/upstream/*`, `template/backend/app/**`, `template/_post_gen.py`, `PROVENANCE.md`, the reachability baseline | Render matrix, `test_upstream_remnants.py`, `just test-affected`; the baseline shrinks to empty | Substantial |
| 4. Golden SQL of the rules | A test that renders `segregation_statements(all tables)` and `removal_statements` for the default and the Pydantic Deep answers and compares them with committed files; any change to a rule shows as a diff of SQL in review | `template/backend/tests/test_rules_sql.py`, `template/backend/tests/rules/*.sql` (generated), a `make rules-sql` target | Segregation contract | Security |
| 5. Tenancy split | `app/db/tenancy.py` becomes the package `app/db/tenancy/`: `principal.py` (who acts, binders, listener, middleware), `predicates.py` (the policy language and shared predicates), `rules/` (one module per resource: identity, organizations, conversations, content, knowledge, sessions, usage, audit, projects), `columns.py` (frozen, hidden, non-decreasing), `functions.py`, `triggers.py`, `roles.py` (roles, logins, SCRAM), `registry.py` (collects the declarations, emits the statements). `__init__.py` keeps every public name, so no import changes. A pure move, in two pull requests (functions and triggers; then policies) | `template/backend/app/db/tenancy/*`, `PROVENANCE.md` | Golden SQL byte-identical; segregation contract | Security |
| 6. Declarations generate the SQL | `SecurityFunction` (name, arguments, return type, language, volatility, definer, system only) emits the `CREATE`, the definer clause and the grants: the 12 inline clauses and `SYSTEM_FUNCTIONS` go. `Trigger` (name, table, timing, events, function, required columns) emits the guarded `CREATE TRIGGER`. Role literals come from `ORG_MANAGER_ROLES` and `ORG_WRITER_ROLES` through one quoting helper. (The unused functions `is_member` and `has_members` were removed in #108.) Generated tests: every frozen column (closes the 17 without a test), every system function, every closed and read-only table | `app/db/tenancy/*`, `tests/test_segregation_postgres.py` (generated cases), golden SQL | Golden SQL changes only where named in the pull request; segregation contract | Security |
| 7. Migrations of rules | A pattern for migrations that change rules: the migration applies the rules as generated at its revision, frozen in a committed file (`alembic/rules/<revision>.sql`, written by a command), and its downgrade applies the file of the previous rules revision. The text transformers (`without_key_owners`, `without_projects`, `ACTIVE_ORGANIZATION_K0022`, `.replace` in migrations) go for new migrations; how far back to convert is a maintainer decision. One test for every rules migration: upgrade, downgrade, and compare the catalogue of slice 2a (which today checks the latest revision only) with the state captured before. One `existing_tables()` helper replaces seven | `alembic/versions/k*.py`, `alembic/rules/`, `app/db/migration_rules.py`, `tests/test_migrations.py` | `test_migrations.py`, segregation contract | Security |
| 8. Access primitives | One module of organization access: the role sets (writer, manager, admin-assignable) and `require_role(capability)`, used by deps, services and the SQL predicates; the nine viewer checks and four admin-assignable copies replaced; one platform-administrator predicate; one resolver for HTTP and WebSocket principals; the services stop importing `app.api.deps` | `app/services/access.py` (new), `app/api/deps.py`, `app/services/{member,invitation,knowledge_base,conversation_share,agent,agent_session,project}.py`, `frontend/src/lib/organizations.ts` | `test_rbac_teams.py`, `test_services_members.py`, `test_kb_authorization.py`, `test_conversation_write_access.py`, segregation contract | Security |
| 9. Task primitive | One declaration per task (`@task(name, limits, retries, schedule)`) rendered once per backend by a single Jinja macro: the 97 backend branches, the three schedule tables and the duplicated enqueue constants go. Limits stay in `app/worker/limits.py` | `app/worker/tasks/*`, `app/worker/{taskiq_app,celery_app,arq_app}.py`, `template/_includes/task.jinja` | `test_worker_taskiq.py`, `test_task_dispatch.py`, `test_rag_time_limits.py`, `test_schedule_timezone.py`, `test_outbox_worker.py` on the three backends | Substantial |
| 10. Outbox and retention primitives | An `OutboxKind` registry (kind, handler, retry horizon, idempotency key) read by the Python writer and by the SQL writers, which call one `app_security.enqueue_event` function instead of inserting rows. A `RetentionStep` registry (name, setting, step) run by one maintenance task under the `retention_runs` lease; session and key-lineage retention leave `usage_metering.py` | `app/services/outbox.py`, `app/services/retention.py` (new), `app/services/usage_metering.py`, `app/db/tenancy/functions.py` | `test_outbox_postgres.py`, `test_usage_postgres.py`, `test_account_deletion_postgres.py`, golden SQL | Security |
| 11. Pattern guide for agents | An AGENTS.md section "Patterns" (repository and generated project) with one reference implementation per primitive, and skills under `.agents/skills/`: add a resource (model, rules, policies test), add a task, add an outbox kind, add a retention step, add a route open to API keys. The rules files of generated projects teach `caller_with`, not `require_api_scopes`. Mirrors regenerated with `scripts/sync_agents.py` | `AGENTS.md`, `template/AGENTS.md`, `.agents/skills/*`, `template/.claude/rules/*` | `just check` (agent mirrors) | Small |
| 12. Trial and release gate | The default project used as a user would, with one new feature built only by composing primitives; the end-to-end suite and the full release gate on `main`; findings fixed or filed. Closes #108 | Findings only | Release gate | Substantial |

### Decisions for the maintainer

- Dead upstream branches: prune them at import time (proposed: the re-sync keeps working and
  `PROVENANCE.md` records one rule instead of many edits), or delete them from `template/` by
  hand.
- Rules migrations: convert every existing `k` migration to frozen rules files, or apply the
  pattern from the next rules migration only and keep the history as it is (proposed: the
  second, with the test of slice 7 run on all of them).
- `is_member` and `has_members`: drop them at head, or keep them while a downgrade reads them.
  Decided: removed, with exact downgrades (done, `k0030`, frozen text in
  `app/db/retired_functions.py`).
- Platform administrator: the role, the `is_app_admin` column, or both required. Decided: the
  role is the single source; the column goes, with a data migration (done, `k0030`).
