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
| `user_sessions` | B | Upstream `sessions`, adapted | `id` (the `sid` of the refresh token), `user_id`, `organization_id` of creation, `created_at`, `last_seen_at`, `expires_at` (absolute), `idle_expires_at`, `revoked_at`, `revoked_by`, `token_digest`, `previous_token_digest`, `rotated_at`, `user_agent`, `ip_prefix` | Revocation is a database write; Redis keeps the denylist as a cache rebuilt from the table. `ip_prefix` stores a truncated address (/24, /48) to limit personal data. `token_digest` is the SHA-256 digest of the id of the session's latest refresh token, rotated in the same statement as the renewal, so that a token presented after its rotation is detected as a reuse and ends the session even when Redis has lost its keys; `previous_token_digest` and `rotated_at` keep the renewal of tabs that share the token within the grace window (added during block B, #69). |
| `usage_events` | B | Upstream `usage_event`, detached from credits | `organization_id`, `user_id` or `api_key_id`, `conversation_id`, `turn_id`, `provider`, `model`, `input_tokens`, `output_tokens`, `cached_tokens`, `occurred_at` | Append-only. Range partitioned by month on `occurred_at`; a daily aggregate per organization and model for reads. Default retention of raw events: 13 months. |
| `organization_budgets` | B | New | `organization_id`, `period`, `token_limit`, `warn_at_percent` | One row per organization; absent row means the deployment default. |
| `jobs` | C | New | `id`, `organization_id`, `kind`, `status`, `principal_kind`, `principal_id`, `idempotency_key`, `input_ref`, `progress`, `counts` (total, succeeded, failed), `trace_id`, `created_at`, `started_at`, `finished_at`, `expires_at` | Unique on (`organization_id`, `idempotency_key`). Status changes and the enqueue use the existing outbox in the same transaction. |
| `job_errors` | C | New | `job_id`, `organization_id`, `row_ref`, `code`, `detail` | Per-row outcome. Bulk inserted, deleted with the job at expiry. |
| `webhook_endpoints`, `webhook_deliveries` | C | Upstream `webhooks`, `webhook_deliveries`, adapted | Endpoint: `organization_id`, `url`, `secret` (encrypted), `event_types`, `active`. Delivery: `endpoint_id`, `event_id`, `attempt`, `status_code`, `next_attempt_at` | Delivered through the outbox. Default retention of deliveries: 30 days. |
| `connector_credentials` | C | New, replaces the credential part of `sync_sources.config` | `organization_id`, `connector_type`, `name`, `secret` (encrypted with `DATA_ENCRYPTION_KEYS`), `created_by`, `rotated_at` | One credential serves several connectors and sync sources; cloning a source references the credential instead of copying it. |
| `knowledge_bases.ingestion_settings` | E | New column | JSONB validated by a Pydantic schema: strategy, chunk size, overlap, parser, OCR | `embedding_model` and its dimension are fixed at creation. Each document stores the settings it was ingested with (`rag_documents.ingestion_settings`). |

### Migration ranges

Each block writes its migrations in its own range and rebases the chain on merge: block A
`k0016`-`k0019`, block B `k0020`-`k0029`, block C `k0030`-`k0039`, block E `k0040`-`k0049`. A
range is a naming reservation; Alembic order still follows `down_revision`, which the second
branch to merge updates.

## Consequences

- Blocks B, C and E can work in parallel without renaming migrations, and every new table is
  isolated by tenant from its first migration.
- Partitioning usage events adds a scheduled task that creates the next month's partition; the
  task is tested.
- Moving credentials out of `sync_sources.config` is a data migration for projects that already
  use sync sources; it is listed in the release notes as an action for existing projects.
- Reusing upstream tables keeps a future re-sync cheaper; each adaptation is a row in
  `PROVENANCE.md`.
