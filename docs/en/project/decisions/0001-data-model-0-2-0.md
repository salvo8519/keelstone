# 0001. Data model of release 0.2.0

Status: Accepted on 2026-12-19 (#76). Issue: #68.

## Context

Release 0.2.0 adds five kinds of data in three blocks that run in parallel: the session registry
and usage events (block B), jobs and connector credentials (block C), and ingestion settings
(block E). Migrations form one linear Alembic chain (`k0002` to `k0015` today), so parallel
branches that each add the next migration conflict. Every table of the application is under
row-level security (`app/db/tenancy.py`); a new table that is not declared there stays closed to
the application login, which is the safe default but blocks a feature that forgets it.

The upstream template already has tables for three of these needs, turned off in Keelstone:
`sessions` (`enable_session_management`), `usage_event` (tied to `credit_transaction` and
billing) and `webhooks` with `webhook_deliveries` (`enable_webhooks`).

## Decision

### Principles

- **PostgreSQL is the source of truth** for every new kind of state. Redis is a cache or a
  transport, never the only copy.
- **Every new table carries `organization_id`** (or is personal and carries `user_id`), is
  declared in `app/db/tenancy.py` with its policies in the same migration, and has an attack
  test with two organizations.
- **Upstream tables are reused when they fit**, adapted and recorded in `PROVENANCE.md`, instead
  of new tables with the same purpose.
- **Retention is part of the schema**: every table that grows with use has a retention setting
  and a scheduled task that enforces it.

### Tables

| Table | Block | Origin | Key columns | Notes |
| --- | --- | --- | --- | --- |
| `user_sessions` | B | Upstream `sessions`, adapted | `id` (the `sid` of the refresh token), `user_id`, `organization_id` of creation, `created_at`, `last_seen_at`, `expires_at` (absolute), `idle_expires_at`, `revoked_at`, `revoked_by`, `token_generation`, `rotated_at`, `user_agent`, `ip_prefix` | Revocation is a database write; Redis keeps the denylist as a cache rebuilt from the table. `ip_prefix` stores a truncated address (/24, /48) to limit personal data. `token_generation` is the generation of the session's current refresh tokens, signed into each of them (`gen`), and `rotated_at` when it began, by the clock of the database. A renewal with the current generation starts the next one; a renewal with the previous generation within the grace window receives a token of the current one without moving `rotated_at`, so every tab renewing at once keeps the session; any older token is a reuse and ends the session, also when Redis has lost its keys. A generation replaces a digest of the latest token id: the claim is signed, so it cannot be forged, and it lets any number of sibling tokens of one window stay valid, which a single previous digest could not (added during block B, #69). |
| `organization_members.suspended_at`, `suspended_by` | B | Upstream `organization_members`, two new columns | `suspended_at`, `suspended_by` | An owner or administrator suspends a member's access to their own organization instead of ending sessions: a session gives access to every organization of its user, and the client chooses the organization it starts in. The functions of row-level security count only memberships in force, so a suspended member reaches no row of that organization; the member's other organizations and sessions are untouched. Migration `k0021` (added during block B, #69). |
| `usage_events` | B | Upstream `usage_event`, detached from credits | `organization_id`, `user_id` or `api_key_id`, `conversation_id`, `turn_id`, `provider`, `model`, `input_tokens`, `output_tokens`, `cached_tokens`, `occurred_at` | Append-only. Range partitioned by month on `occurred_at`; a daily aggregate per organization and model for reads. Default retention of raw events: 13 months. Added during block B (#69): `estimated` marks a call whose provider reported no counts or that was stopped while streaming, its tokens estimated from the characters sent and received (four per token, plus a constant per attachment by kind, the instructions and the
definitions of the tools), and the daily aggregate counts them (`estimated_calls`); `actor_user_id`
names the administrator of an impersonation, so a report per person can set those turns apart; a default partition keeps the rows of a month whose partition is missing until the retention task moves them; the application login only reads both tables. Measured: every model call of the agent's WebSocket turns, the project chats of Pydantic Deep, their subagents and the summaries of their history included, written as each call ends; a turn whose organization is unknown does not run the model. Measured as well (#88): every embedding call, as the turn's usage inside a turn, otherwise with no turn as the usage of the organization the work is done for (the knowledge base's organization for ingestion and sync, the request's organization for a search); an embedding with no organization is refused before the call; the application's own knowledge bases and the command line are no organization's usage. |
| `organization_budgets` | B | New | `organization_id`, `period`, `token_limit`, `warn_at_percent` | One row per organization; absent row means the deployment default. |
| `jobs` | C | New | `id`, `organization_id`, `kind`, `status`, `principal_kind`, `principal_id`, `idempotency_key`, `input_ref`, `progress`, `counts` (total, succeeded, failed), `trace_id`, `created_at`, `started_at`, `finished_at`, `expires_at` | Unique on (`organization_id`, `idempotency_key`). Status changes and the enqueue use the existing outbox in the same transaction. |
| `job_errors` | C | New | `job_id`, `organization_id`, `row_ref`, `code`, `detail` | Per-row outcome. Bulk inserted, deleted with the job at expiry. |
| `webhook_endpoints`, `webhook_deliveries` | C | Upstream `webhooks`, `webhook_deliveries`, adapted | Endpoint: `organization_id`, `url`, `secret` (encrypted), `event_types`, `active`. Delivery: `endpoint_id`, `event_id`, `attempt`, `status_code`, `next_attempt_at` | Delivered through the outbox. Default retention of deliveries: 30 days. |
| `connector_credentials` | C | New, replaces the credential part of `sync_sources.config` | `organization_id`, `connector_type`, `name`, `secret` (encrypted with `DATA_ENCRYPTION_KEYS`), `created_by`, `rotated_at` | One credential serves several connectors and sync sources; cloning a source references the credential instead of copying it. |
| `agent_turns` | F | New (decision record 0006, #126) | `organization_id`, `conversation_id`, `user_id` or `api_key_lineage_id`, `actor_session_id`, `status`, `attempt`, `segment`, `lease_expires_at`, `last_seq`, `running_seconds`, `wait_id`, `wait_kind`, `wait_expires_at`, `cancel_requested_at`, `error_code`, `created_at`, `claimed_at`, `finished_at` | The state of a durable turn, without content. Read with its conversation, written by the platform only through writes conditioned on (`id`, `attempt`, `status`); a trigger refuses any change of status outside the state machine; one turn per conversation that is not terminal (partial unique index). Statuses and error codes have one source, `app/core/turns.py`. Migration `k0050`. |
| `agent_turn_data` | F | New (0006, #126) | `turn_id`, `options`, `questions`, `answers`, `state` | One row per turn: what it runs with and continues from. Closed to the application login; deleted when the turn is terminal. Migration `k0050`. |
| `messages.turn_id`, `messages.status` | F | Upstream `messages`, two new columns (0006, #126) | `turn_id` (`ON DELETE SET NULL`), `status` (`complete`, `incomplete`) | An incomplete message is the text of a failed or stopped turn: readers see it, the history sent to the model leaves it out. Migration `k0050`. |
| `knowledge_bases.ingestion_settings` | E | New column | JSONB validated by a Pydantic schema: strategy, chunk size, overlap, parser, OCR | `embedding_model` and its dimension are fixed at creation. Each document stores the settings it was ingested with (`rag_documents.ingestion_settings`). |

### Usage attribution

Decided by the maintainer during block B (#69): usage is counted for the company, that is the
organization as a legal entity, with the detail of each user available inside it.

- A turn's usage belongs to the organization the connection acts in: the active organization,
  resolved and checked on the server as for every request (`?organization_id=` on the agent
  WebSocket, the user's personal organization when none is named), not the organization of
  whatever conversation the user can edit.
- A new conversation is created in the active organization.
- Continuing a conversation of another organization is refused with a stable error
  (`conversation_in_other_organization`) instead of switching organization on the user's
  behalf: the client switches explicitly, so cost never moves between companies and the rule
  matches tenant isolation. A member removed from the active organization runs no more turns
  in it (`organization_not_available`), nor does a member suspended there
  (`membership_suspended`).
- Every row keeps the user (or the API key), so the reads of an organization can break its usage
  down by person. A turn run by an administrator impersonating the user keeps the user and names
  the administrator (`actor_user_id`).

Organizations are segregated like the companies of an ERP: nothing is shared across them, and a
user who belongs to two organizations is a separate user in each. For usage this means:

- A conversation belongs to one organization. It is continued only from that organization and
  only by a member who may use it there. A turn that names a conversation of another
  organization is refused before the model runs. When the user could continue it from its own
  organization (its author, or a share to them, and a member of that organization) the error
  names that organization (`organization_id`) so that the client can switch; to anyone else the
  answer is the one for a conversation that does not exist (`conversation_not_available`), so
  the error tells nothing about what other organizations hold. A conversation shared for editing
  with a user of another organization therefore cannot be continued from that other
  organization.
- A conversation from before organizations (no organization) is pinned to the active
  organization by its first metered turn, and belongs to it from then on.
- Measurement is attached to the model, not to an agent: every model the project builds for
  Pydantic AI and Pydantic Deep is wrapped (`MeteredModel`), so subagents, which pydantic-deep
  builds with their own capabilities, and the summaries of the history, which run in an agent
  of their own, are counted with the turn. LangChain, LangGraph and Deep Agents report every
  chat model call through one callback that a configure hook adds to every run, also from a
  model invoked in a worker thread.

### Migration ranges

Each block writes its migrations in its own range and rebases the chain on merge: block A
`k0016`-`k0019`, block B `k0020`-`k0029`, block C `k0030`-`k0039`, block E `k0040`-`k0049`,
block F `k0050`-`k0059` (decision record 0006). A range is a naming reservation; Alembic order
still follows `down_revision`, which the second branch to merge updates.

## Consequences

- Blocks B, C and E can work in parallel without renaming migrations, and every new table is
  isolated by tenant from its first migration.
- Partitioning usage events adds a scheduled task that creates the next month's partition; the
  task is tested. It runs each statement in a short transaction that waits for a lock at most
  two seconds, so it never holds up the inserts of metering, and one run at a time: the run
  holds a lease row (`retention_runs`) rather than a session-level advisory lock, so it works
  behind a pooler in transaction mode, and a lease left by a run that died ends after an hour.
  The row keeps the steps of the last run that failed; the readiness probe reports them with the
  months of usage past the retention still present, so a retention that fails every day is
  visible.
- Moving credentials out of `sync_sources.config` is a data migration for projects that already
  use sync sources; it is listed in the release notes as an action for existing projects.
- Reusing upstream tables keeps a future re-sync cheaper; each adaptation is a row in
  `PROVENANCE.md`.
