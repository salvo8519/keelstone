# Security controls and compliance

This page maps the controls of ISO/IEC 27001:2022 (Annex A) and the SOC 2 Trust Services
Criteria to what a generated project implements, and to the file or test that shows it. It is
evidence for an audit, not a certification: ISO 27001 certifies an organization's management
system and SOC 2 reports on an organization's controls. The software supports the controls
below; the organization that runs it remains responsible for the rest (last section).

Every line names its evidence. Tests run in the project's pipeline, so the evidence is checked
on every change, not written once.

## Access control and identity

| Control | ISO 27001 | SOC 2 | What the project does | Evidence |
| --- | --- | --- | --- | --- |
| Segregation of tenants | A.8.3 | CC6.1, C1.1 | PostgreSQL row level security on every table, for an application login that owns nothing and cannot bypass it; without a principal no row is visible | `app/db/tenancy.py`, `tests/test_segregation_postgres.py` |
| Least privilege | A.5.15, A.8.2 | CC6.3 | Roles of an organization checked in the database as well as in the code; API keys limited to scopes; members' conversations private even to administrators | `app/db/tenancy.py`, `tests/test_rbac_teams.py`, `tests/test_api_keys_postgres.py` |
| Privileged access | A.8.2 | CC6.1 | Work outside row level security goes through `system_session(reason)` on the owner login, each use logged with its reason | `app/db/session.py` (logger `app.db.system`) |
| Retrieval tenancy | A.8.3 | C1.1 | Every vector carries its tenant; a search without a reader returns nothing | `app/services/rag/tenancy.py`, `tests/test_rag_tenancy.py`, `tests/test_rag_search_scope.py` |
| Vector store access | A.8.3, A.8.22 | CC6.1, C1.1 | With Qdrant as the vector store, the production stack starts Qdrant with a required API key, which the API and the workers send; only they share a network with Qdrant; a staging or production start without the key, or with a weak one, is refused, and so is plain HTTP to a Qdrant outside the private network (`QDRANT_HTTPS=true` is required there); the development stacks publish Qdrant on the loopback interface only; in production Qdrant receives its key as a Compose secret (not in its environment) and runs as an unprivileged user | `docker-compose.prod.yml`, `app/core/config.py`, `tests/test_qdrant_api_key.py` |
| Network segregation on Kubernetes | A.8.22 | CC6.1, CC6.6 | The namespace denies all ingress to its pods; the ingress controller (and, with metrics, the Prometheus pods) reaches the API port, and only the API and its workers reach the database, Redis and the vector store, on their ports. Enforced only by a network plugin that implements NetworkPolicy; the data stores must run in the namespace with the store label of the policies (`keelstone.dev/store`), and their own traffic (replication, exporters, backups) needs policies of its own | `kubernetes/networkpolicy.yaml` |
| Authentication | A.8.5 | CC6.1, CC6.2 | Single sign-on with OpenID Connect (code flow with PKCE, verified ID token, accounts matched only by verified addresses); no token in URLs | `app/core/oidc.py`, `tests/test_sso.py` |
| Authentication information | A.5.17 | CC6.1 | Passwords hashed with Argon2id, older hashes upgraded at sign-in; sign-in time does not reveal registered addresses; API key secrets stored as a keyed hash | `app/core/security.py`, `app/core/api_keys.py`, `tests/test_security.py`, `tests/test_services.py` |
| Session protection | A.8.5, A.8.26 | CC6.1, CC6.7 | Browser tokens in HttpOnly, SameSite cookies, out of reach of page scripts; cookie-authenticated writes and WebSockets accepted only from trusted origins (CSRF) | `app/core/session_cookies.py`, `tests/test_session_cookies.py` |
| Session lifetime and revocation | A.8.5, A.5.15 | CC6.1, CC6.3 | Every session a row in PostgreSQL under row level security; absolute and idle lifetimes; per-device sign-out; an ending survives a Redis restart and stops the session's access tokens at once; a member's access to one organization can be suspended | `app/services/session.py`, `app/services/member.py`, `tests/test_session_registry_postgres.py`, `tests/test_access_revocation_postgres.py`, `tests/test_member_suspension_postgres.py` |
| Machine identities | A.5.16, A.8.5 | CC6.2 | CI jobs authenticate with their platform's OpenID Connect token against a configured trust (issuer, audience, repository, branch); credentials expire within the hour and stop when their trust is removed, moved or changed | `app/core/workload_identity.py`, `tests/test_workload_identity.py` |
| API key lifecycle | A.5.18 | CC6.2 | Per organization, with scopes, expiry, an optional maximum age, rotation with a chosen overlap, expiry reminders to the managers, revocation and rate limits | `app/services/api_key.py`, `tests/test_api_keys.py`, `tests/test_api_key_routes_postgres.py` |

## Cryptography and data protection

| Control | ISO 27001 | SOC 2 | What the project does | Evidence |
| --- | --- | --- | --- | --- |
| Secrets at rest | A.8.24 | CC6.1, C1.1 | Connector credentials and tokens encrypted with dedicated, rotatable keys (`DATA_ENCRYPTION_KEYS`), separate from the token signing key | `app/core/crypto.py`, `tests/test_data_encryption.py` |
| Secrets per container | A.5.15, A.8.2 | CC6.1, CC6.3 | In the production Compose stack each auxiliary container receives the values it uses only: the Garage bootstrap its Garage secrets and the application's S3 key, without the settings of the API; Flower the broker address and its login; Valkey and Qdrant their secrets as Compose secrets, out of `docker inspect`. The API and the workers read `backend/.env` | `docker-compose.prod.yml`, `app/services/garage.py` |
| Data leakage in logs | A.8.12 | CC6.7 | Messages, extra fields and exception text redacted; fields named like secrets dropped, in any spelling, plural, fused or versioned form (`newPassword`, `X-API-Key`, `S3_SECRET_KEY`, `refresh_tokens`, `apiKeyHash`, `api_key_v2`), inside models, dataclasses, mappings, header pairs and name/value entries too; passwords in URLs (empty user included) and HTTP Basic credentials redacted in text, and in values of any type (exceptions, bytes, URL objects); the patterns run in linear time on hostile text; model representations never show secret columns; SQL parameters hidden outside debug mode | `app/core/logging.py`, `tests/test_log_trap.py`, `tests/test_model_repr.py` |
| Data leakage in the API | A.8.12 | CC6.7 | Maintainer notes kept out of the published API reference | `tests/test_openapi_contract.py` |
| Transport | A.8.24 | CC6.7 | TLS terminated by Traefik with Let's Encrypt in the production stack, with HSTS; Content Security Policy and the other security headers on the API and the frontend | `docker-compose.prod.yml`, `app/core/middleware.py`, `frontend/security-headers.conf` (with a frontend) |
| Outbound requests | A.8.20, A.8.22 | CC6.6 | Webhook deliveries, the fetch-URL tool and MCP requests go to addresses chosen by users, tenants or remote servers: each request resolves the name once, is refused if any answer is a private, loopback, link-local, reserved or shared address (IPv6 forms of an IPv4 address included), and connects to the checked address with TLS verified on the host name, so DNS rebinding and redirects cannot reach internal services; S3 sync sources may name only the endpoints the deployment lists. These requests do not use `HTTPS_PROXY`, which would resolve the name again; servers of `MCP_SERVERS` are deployment settings and may be internal | `app/core/public_http.py`, `app/core/sanitize.py`, `tests/test_public_http.py`, `tests/test_ssrf.py` |

## Logging, monitoring and records

| Control | ISO 27001 | SOC 2 | What the project does | Evidence |
| --- | --- | --- | --- | --- |
| Event logging | A.8.15 | CC7.2 | JSON logs with request id, trace and span ids, and the organization, user, principal, API key, session, conversation and turn of the work, in the API and in the workers; jobs continue the trace of the request that queued them; identifiers only, no prompt or answer text in logs or model spans | `app/core/logging.py`, `app/core/telemetry_context.py`, `tests/test_observability.py`, `tests/test_telemetry_context.py` |
| Audit trail | A.8.15, A.5.33 | CC7.2 | Creation, rotation, revocation and refused uses of API keys recorded; the application can add entries but not read, change or delete them; an action that cannot be audited is rolled back | `app/core/audit.py`, `tests/test_segregation_postgres.py` |
| Monitoring | A.8.16 | CC7.2 | Prometheus metrics, behind a bearer token when deployed; OpenTelemetry traces; liveness and readiness probes that report a status per dependency, the reason of a failure going to the log | `app/core/telemetry.py`, `app/api/routes/v1/health.py`, `tests/api/test_health.py` |

## Development, change and supply chain

| Control | ISO 27001 | SOC 2 | What the project does | Evidence |
| --- | --- | --- | --- | --- |
| Secure configuration | A.8.9 | CC7.1 | A staging or production start refuses development defaults and stand-ins for secrets (the values of `.env.example`, of the Kubernetes secret and of `garage/development.env` included), secrets shorter than 32 characters (16 for an access key id), with fewer than 8 different, or made mostly of well-known words (look-alike substitutions included), the project name, runs of neighbouring characters, one repeated piece or doubled characters (`is_weak_secret`; Garage secrets checked by `cmd garage-bootstrap`; every setting named like a secret is checked or exempted with a reason), debug mode, metrics without a token and token signing algorithms other than HMAC; the production Compose stack stops when a required value is missing, keeps the Valkey password off the command line and trusts forwarded client addresses only from the proxy network | `app/core/config.py`, `tests/test_production_settings.py`, `docker-compose.prod.yml` |
| Development environments | A.8.20, A.8.31 | CC6.6 | The stacks of a developer's machine (development and local production rehearsal) publish every port on the loopback interface only, and `make run` serves the API there: development databases and services are not reachable from the network; a remote development machine is reached through an SSH tunnel | `docker-compose.yml`, `docker-compose.dev.yml`, `docker-compose.frontend.yml`, `docker-compose.prod-local.yml`, `Makefile` |
| Change management | A.8.32 | CC8.1 | The API contract is versioned; drift and breaking changes fail the pipeline; migrations tested up and down; the rules a migration applies compared with those the security tests run against | `scripts/openapi.py`, `tests/test_migrations.py`, `tests/test_schema_equivalence_postgres.py`, CI workflow |
| Secure coding | A.8.28 | CC8.1 | Security lint rules (Ruff `S`, from Bandit) with reviewed exceptions | `backend/pyproject.toml` |
| Security testing | A.8.29 | CC7.1 | Attack tests against a real PostgreSQL, log trap, authentication tests | the tests named above |
| Technical vulnerabilities | A.8.8 | CC7.1 | Dependency audits (pip-audit, and bun audit with a frontend), container image scan (Trivy); failures stop the pipeline | CI workflow |
| Secrets in the repository | A.8.12 | CC6.1 | The whole history is scanned for secrets (gitleaks) | CI workflow |
| Supply chain | A.5.21 | CC6.8, CC9.2 | Software bill of materials (CycloneDX); CI actions pinned to commit SHAs, uv, Bun and oasdiff pinned to a release (oasdiff checked against its published checksum), dependencies installed from the lock files only (`uv sync --locked`, `bun install --frozen-lockfile`); the backend lock of a new project resolved at the dependency cutoff of the template release; Dependabot (GitHub) or Renovate (GitLab) propose updates after a seven-day cooldown, except Renovate's weekly lock file maintenance of indirect dependencies, which has none (Renovate cannot pass it to uv or Bun); agent skills pinned to the digest of their content and scanned before installation | CI workflow, `.github/dependabot.yml` or `renovate.json`, `scripts/agent_skills.py`, `skills.lock.toml` |

## What remains with the organization

The software does not cover, and an auditor will ask about:

- policies, risk assessment, roles and training (ISO 27001 clauses 4 to 10, Annex A.5 and A.6);
- access reviews, joiners and leavers in the identity provider, multi-factor authentication
  (configured at the provider used for single sign-on);
- storage and rotation of secrets in production (a secret manager rather than files), key
  custody for `DATA_ENCRYPTION_KEYS`. In the production Compose stack Valkey and Qdrant read
  `REDIS_PASSWORD` and `QDRANT_API_KEY` as Compose secrets, which Compose copies when it creates
  the container: after rotating one, recreate the container and the services that use the key
  (`docker compose ... up -d --force-recreate redis qdrant app` and the workers; the deployment
  guide gives the command);
- backups, restore tests and business continuity (A.8.13, A.5.30; SOC 2 availability);
- log retention, alerting and incident response (A.5.24 to A.5.28; SOC 2 CC7.3 to CC7.5);
- penetration tests and supplier assessments of the model providers and hosting;
- the residual risk of the vector store: the Qdrant key is one key with full access, shared by
  the API and the workers (in their environment, which `docker inspect` shows, while Qdrant
  reads it from a Compose secret) and sent over plain HTTP on the internal network of the stack; a
  compromised API or worker container can still read and write the vectors of every tenant.
  Rotation (Qdrant's `alt_api_key`), read-only keys and TLS between containers are not covered;
  the development stacks run Qdrant without a key, reachable from the developer's machine only.
  Because the key travels over plain HTTP inside the stack, every start of the API and of the
  workers logs the warning of qdrant-client "Api key is used with an insecure connection": it
  states this residual risk and is not an incident. On Kubernetes the network policies of
  `kubernetes/networkpolicy.yaml` admit only the API and the workers to Qdrant, but they are
  enforced only by a network plugin that implements NetworkPolicy, and only for a Qdrant run in
  the namespace with their store label: choosing such a plugin, and isolating a Qdrant run elsewhere,
  is the operator's responsibility; egress from the pods is not restricted.
  Plain HTTP is accepted for a service name of one label because it is resolved inside the
  stack: the name must match a Compose service or a Kubernetes Service, or the resolver's
  search domains could lead it elsewhere. Milvus is not offered: its authentication will be enabled when its answer becomes available;
- base images pinned by digest (`image:tag@sha256:...`): the generator cannot fetch digests,
  so the images are pinned by tag. Renovate adds the digests on its first run; with Dependabot,
  pin them once from a machine with registry access (`CONTRIBUTING.md`, Container images) and
  Dependabot keeps tag and digest current.
