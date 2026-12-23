<div align="center">

<a href="https://salvo8519.github.io/keelstone/">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/_shared/assets/brand/banner-dark.svg">
    <img alt="Keelstone. Multi-tenant AI services on FastAPI." src="docs/_shared/assets/brand/banner-light.svg" width="100%">
  </picture>
</a>

**English** · [Italiano](README.it.md)

<h3>A tested foundation for multi-tenant AI services on FastAPI.</h3>

A Copier template that generates a FastAPI service with tenant isolation in the database, single sign-on,
governed API keys and an agent layer with retrieval, so your team starts from the part specific to your product.

<!-- BADGES:START -->
<p align="center">
  <a href="https://github.com/salvo8519/keelstone/actions/workflows/ci.yml"><img src="https://github.com/salvo8519/keelstone/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
  <a href="https://salvo8519.github.io/keelstone/"><img src="https://img.shields.io/github/deployments/salvo8519/keelstone/github-pages?label=docs&style=flat-square&labelColor=0B1F3A" alt="Docs" /></a>
  <a href="https://salvo8519.github.io/keelstone/project/release-notes/"><img src="https://img.shields.io/badge/release-v0.1.0-C8A24A?style=flat-square&labelColor=0B1F3A" alt="Release v0.1.0" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/licence-Apache--2.0-C8A24A?style=flat-square&labelColor=0B1F3A" alt="Licence Apache-2.0" /></a>
  <br />
  <a href="https://copier.readthedocs.io"><img src="https://img.shields.io/badge/generator-Copier-12325C?style=flat-square&labelColor=0B1F3A" alt="Generator Copier" /></a>
  <a href="https://salvo8519.github.io/keelstone/getting-started/"><img src="https://img.shields.io/badge/Python-3.13-12325C?style=flat-square&labelColor=0B1F3A" alt="Python 3.13" /></a>
  <a href="https://salvo8519.github.io/keelstone/concepts/api-reference-and-observability/"><img src="https://img.shields.io/badge/API-FastAPI-12325C?style=flat-square&labelColor=0B1F3A" alt="FastAPI" /></a>
  <a href="https://salvo8519.github.io/keelstone/concepts/tenancy-and-api-keys/"><img src="https://img.shields.io/badge/PostgreSQL-16%20%C2%B7%20row%20level%20security-12325C?style=flat-square&labelColor=0B1F3A" alt="PostgreSQL 16 with row level security" /></a>
  <a href="https://salvo8519.github.io/keelstone/getting-started/"><img src="https://img.shields.io/badge/deploy-Docker%20Compose%20%C2%B7%20Kubernetes-12325C?style=flat-square&labelColor=0B1F3A" alt="Deploy Docker Compose and Kubernetes" /></a>
  <br />
  <a href="https://salvo8519.github.io/keelstone/reference/questions/"><img src="https://img.shields.io/badge/LLM-OpenAI%20%C2%B7%20Anthropic%20%C2%B7%20Gemini%20%C2%B7%20OpenRouter%20%C2%B7%20on--premise-12325C?style=flat-square&labelColor=0B1F3A" alt="LLM providers" /></a>
  <a href="https://salvo8519.github.io/keelstone/reference/questions/"><img src="https://img.shields.io/badge/agents-Pydantic%20AI%20%C2%B7%20LangGraph%20%C2%B7%20%2B3%20experimental-12325C?style=flat-square&labelColor=0B1F3A" alt="Agent frameworks" /></a>
  <a href="https://salvo8519.github.io/keelstone/reference/questions/"><img src="https://img.shields.io/badge/vector%20stores-Qdrant%20%C2%B7%20pgvector-12325C?style=flat-square&labelColor=0B1F3A" alt="Vector stores" /></a>
  <a href="https://salvo8519.github.io/keelstone/"><img src="https://img.shields.io/badge/docs-English%20%C2%B7%20Italiano-12325C?style=flat-square&labelColor=0B1F3A" alt="Documentation in English and Italian" /></a>
</p>
<!-- BADGES:END -->

**[Documentation](https://salvo8519.github.io/keelstone/)** ·
**[Architecture](https://salvo8519.github.io/keelstone/concepts/architecture/)** ·
**[Release notes](https://salvo8519.github.io/keelstone/project/release-notes/)** ·
**[Quick start](#quick-start)** ·
**[Screenshots](#platform-showcase)**

</div>

> **Status and scope:** Keelstone 0.1.0 is the first release, before 1.0. It is a template for teams
> that build multi-tenant AI services on FastAPI: it generates the project and its pipeline, it is
> not a hosted service. What is not yet verified or not yet built is listed in
> [Status and limits](#status-and-limits); the history is in [RELEASE_NOTES.md](RELEASE_NOTES.md).

---

## Platform showcase

<p align="center">
  <a href="docs/assets/showcase.png"><img src="docs/assets/showcase.png" alt="API keys of the organization Northwind Labs, each with its scopes, last use, expiry and status, and the actions to rotate and revoke it" width="100%" /></a>
</p>

<p align="center">
  <a href="docs/assets/showcase.gif"><img src="docs/assets/showcase.gif" alt="Tour of a generated project: organizations and members, API keys, a new key limited to its scopes, the API reference of the agent layer" width="100%" /></a>
</p>

<p align="center">
  <em>A project generated with the default answers, with fictional data: the organization Northwind Labs, its members and its API keys. The agent layer is shown through the scopes of the keys and the API reference; no model answers in these images.</em>
</p>

<table>
  <tr>
    <td width="50%" valign="top">
      <a href="assets/screenshots/sign-in-en.png"><img src="assets/screenshots/sign-in-en.png" alt="Sign-in" width="100%" /></a>
      <br />
      <strong>1. Sign-in</strong><br />
      <sub>The sign-in page carries the name and the colour of the generated project, set by the answers at generation. Single sign-on adds a button for each OpenID Connect provider listed in <code>OIDC_PROVIDERS</code>; none is configured in this image.</sub>
    </td>
    <td width="50%" valign="top">
      <a href="assets/screenshots/organizations-en.png"><img src="assets/screenshots/organizations-en.png" alt="Organizations and members" width="100%" /></a>
      <br />
      <strong>2. Organizations and members</strong><br />
      <sub>Every request acts on the active organization, and its members have the roles owner, administrator, member or viewer. Row level security in PostgreSQL keeps the data of each organization apart.</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <a href="assets/screenshots/api-keys-en.png"><img src="assets/screenshots/api-keys-en.png" alt="API keys with scopes, expiry and rotation" width="100%" /></a>
      <br />
      <strong>3. API keys with scopes, expiry and rotation</strong><br />
      <sub>Each key lists its scopes, last use, expiry and status. Rotation issues a replacement with the same scopes and ends the old key after a grace period, so the systems that use it can switch; every key can be revoked.</sub>
    </td>
    <td width="50%" valign="top">
      <a href="assets/screenshots/new-api-key-en.png"><img src="assets/screenshots/new-api-key-en.png" alt="A new key, limited to its scopes" width="100%" /></a>
      <br />
      <strong>4. A new key, limited to its scopes</strong><br />
      <sub>A new key acts on the active organization only, within the scopes chosen for it: conversations, knowledge bases or the agent. An optional expiry date ends it without manual action.</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <a href="assets/screenshots/admin-users-en.png"><img src="assets/screenshots/admin-users-en.png" alt="Platform administration" width="100%" /></a>
      <br />
      <strong>5. Platform administration</strong><br />
      <sub>Platform administrators manage every account across organizations. Their sign-in, token lookups and administration go through logged system sessions, each with its reason.</sub>
    </td>
    <td width="50%" valign="top">
      <a href="assets/screenshots/api-reference.png"><img src="assets/screenshots/api-reference.png" alt="API reference of the agent layer" width="100%" /></a>
      <br />
      <strong>6. API reference of the agent layer</strong><br />
      <sub>A Scalar reference with the brand of the project and no calls to third parties, generated from the versioned OpenAPI contract. It documents the agent, conversations, knowledge bases and the rest of the API.</sub>
    </td>
  </tr>
</table>

The interface follows the theme of the system: the
[API keys in the dark theme](assets/screenshots/api-keys-dark-en.png).

---

## Executive summary

Keelstone is a Copier template. It generates a FastAPI service in which the work a business
service needs before its first feature is already built and covered by tests: customer data
kept apart by the database, sign-in through the customer's identity provider, governed access
for other systems, and an agent layer with retrieval. Your team starts from the part that is
specific to your product, and keeps the choice of model provider, agent framework and vector
store.

### Business impact

| Challenge | How Keelstone solves it | Outcome |
| --- | --- | --- |
| **Customer data in a shared service.** One missed filter in a query exposes another customer's records. | PostgreSQL row level security on every table, for an application login that cannot bypass it; every search a request makes in the vector store is filtered by tenant. | Isolation is enforced by the database and tested with attacks on a real PostgreSQL, not left to each query. |
| **Identity and access for people and systems.** Customers expect their own identity provider; integrations tend to share long-lived credentials. | OpenID Connect single sign-on (Entra ID, Google, Keycloak or any issuer); API keys with scopes, expiry, rotation and audit; CI jobs that authenticate without stored secrets. | Each person signs in through their organization, and each integration has a key limited to what it needs, traceable and revocable. |
| **An AI stack that changes faster than the service.** Providers, models and frameworks are replaced during the life of a product. | Three answers at generation: the LLM provider (OpenAI, Anthropic, Google Gemini, OpenRouter, or an OpenAI-compatible server such as Ollama, vLLM or an on-premise gateway), the agent framework (Pydantic AI or LangGraph; LangChain, Deep Agents and Pydantic Deep as experimental; one per project) and the vector store (Qdrant or pgvector, behind one interface). With the answer `all`, OpenAI, Anthropic, Google and OpenRouter are installed together, and with every framework each turn picks a model, by provider prefix, from the list the deployment allows. | The choice of provider, framework and vector store stays with your team. |
| **Security reviews and audits.** Customers and auditors ask for evidence, not statements. | ISO/IEC 27001 and SOC 2 controls mapped to code and tests; secrets kept out of logs and encrypted at rest; an append-only audit trail; account deletion with pseudonymised audit records. | A [control map](docs/en/concepts/security-controls.md) with a file or a test for each control, to support the organization's own audit. |
| **From a prototype to a service in operation.** Deployment, observability and API compatibility are usually built late. | Docker Compose with Traefik and Kubernetes manifests; logs, traces and metrics; account e-mails through a transactional outbox; a versioned OpenAPI contract, checked in the pipeline for drift and breaking changes, and a generated frontend client; English and Italian in API errors, e-mails, the interface and the documentation; instructions and pinned skills for coding agents. | The service is ready to deploy and maintain, and its API does not break its clients. |
| **Defects inherited from a template.** A defect in the template reaches every project generated from it. | Every template change renders projects and runs their backend suite on a real PostgreSQL; mutation testing of the security modules; a browser end-to-end suite that opens the e-mails it sends; defects found in security reviews fixed with regression tests. | Quality you can inspect: [How it is verified](#how-it-is-verified) and [PROVENANCE.md](PROVENANCE.md) record the checks and every fix. |

### Who it is for

- **Engineering teams** that build a business service with an agent layer and want tenancy,
  identity and operations in place from the first commit.
- **Technical leads and CTOs** who need an architecture they can review and evidence for
  security reviews.
- **Consultants and system integrators** who deliver services to several clients from one
  maintained, Apache-2.0 foundation that `copier update` keeps current.

## Quick start

```bash
uvx copier copy --trust https://github.com/salvo8519/keelstone my_service
cd my_service
make quickstart      # first run: configuration, development stack, migrations, a development admin
make dev             # the development stack, every day after the first run (reload on change)
make prod-local      # the production stack on this machine: production settings, local secrets
make help            # every command, by area
```

Keelstone uses [Copier](https://copier.readthedocs.io): it asks a few questions, renders the
project and records your answers. When Keelstone improves, `uvx copier update --trust` brings the
changes into your project and merges them with your own, so a project does not stay at the
version it was generated from. The questions and their defaults are in the
[reference](docs/en/reference/questions.md).

| Question | Options |
| --- | --- |
| Frontend | React (Vite, TanStack, shadcn/ui), none |
| Task queue | Taskiq, Celery, ARQ |
| Agent framework | Pydantic AI, LangGraph; LangChain, Deep Agents and Pydantic Deep as experimental |
| LLM provider | OpenAI, Anthropic, Google, OpenRouter, OpenAI-compatible (on-premise), all; OpenRouter and OpenAI-compatible need Pydantic AI or Pydantic Deep |
| Vector database | Qdrant, pgvector, none |
| CI | GitHub Actions, GitLab CI |
| Kubernetes | yes, no |

## How a request is isolated

```mermaid
flowchart LR
    U[User] -->|password or OpenID Connect| API
    S[System or CI job] -->|API key or workload identity| API
    API[FastAPI] -->|"principal: user, organization or service"| APP[(PostgreSQL<br/>application login<br/>row level security)]
    API -->|"reader: user, organization, application"| V[(Vector store<br/>tenant filter)]
    API -->|tasks| W[Workers and scheduler]
    W --> SYS[(PostgreSQL<br/>owner login<br/>logged system sessions)]
    API -. sign-in, token lookups, platform admin .-> SYS
```

Every transaction of the application login states its principal; without one, no row is
visible. Work that has no user yet or spans tenants (sign-in, background jobs, the command
line) uses the owner login through system sessions, each logged with its reason.

## At a glance

| Area | What a generated project has | Verified by |
| --- | --- | --- |
| Tenancy | Row level security on every table, per command; separate application login that owns nothing; members' conversations private even to their administrators; roles checked in the database | table coverage and attack tests on a real PostgreSQL |
| Identity | OpenID Connect single sign-on (Entra ID, Google, Keycloak or any issuer) with PKCE and no tokens in URLs; Argon2id passwords; API keys with scopes, expiry, rotation and audit; CI workload identity for GitHub Actions and GitLab CI | sign-in, password, API key and workload identity tests |
| Data and retrieval | Document ingestion in background workers (PDF, Word, text), embeddings and optional reranking, sync sources, a tenant on every vector, documents in S3-compatible object storage (Garage in the Compose stacks), Alembic migrations | retrieval tenancy and search scope tests, migrations up and down |
| API | Versioned OpenAPI contract, breaking-change check against the target branch, generated frontend client, white-label Scalar reference, RFC 9457 errors in the user's language | contract drift and client checks in the pipeline |
| Security | Redaction of messages, fields and exceptions in logs; rotatable keys for secrets at rest; append-only audit trail; production refuses development secrets; gitleaks, dependency and image scans, security lint, SBOM | log trap and production settings tests, pipeline gates |
| Operations | JSON logs with request and trace ids, OpenTelemetry, Prometheus, health probes; `make dev` and `make prod-local`; one `VERSION` file, bumped with `make bump-version` and shown in the interface; Compose with Traefik and Let's Encrypt, each container with the secrets it uses only; Kubernetes manifests with network policies | every Compose stack resolved in the tests; version copies checked by `make lint` |
| Languages | English and Italian in API errors, e-mails, the interface and the documentation | catalog checks in the pipeline |

| Layer | Stack |
| --- | --- |
| Backend | Python 3.13, FastAPI, Pydantic 2, SQLAlchemy 2 (async), Alembic, PostgreSQL 16 |
| Background work | Taskiq, Celery or ARQ, with a scheduler; Redis (Valkey) |
| Agents and retrieval | Pydantic AI, LangGraph, LangChain, Deep Agents or Pydantic Deep; Qdrant or pgvector |
| Frontend | React, TypeScript, Vite, TanStack Router and Query, Tailwind CSS, shadcn/ui |
| Delivery | Docker Compose, Traefik with Let's Encrypt, Kubernetes manifests, GitHub Actions or GitLab CI |
| Documentation | A site in English and Italian, with the API and settings reference generated from the code |

## Security controls

A generated project implements controls that ISO/IEC 27001:2022 and SOC 2 ask for, each backed
by a file or a test. It supports an audit; it does not replace the organization's own
controls. The [full map](docs/en/concepts/security-controls.md) lists every control, its
evidence and what remains with the organization. The same holds for personal data: the
template provides tenant segregation, two-phase account deletion, pseudonymised audit records
and bounded retention of outgoing e-mails, while compliance with data protection law remains
with whoever deploys and operates the service. Paths below are those of a generated project
(in this repository, under `template/backend/`).

| Control | ISO 27001 | SOC 2 | Evidence |
| --- | --- | --- | --- |
| Tenant segregation | A.8.3 | CC6.1, C1.1 | `tests/test_segregation_postgres.py` |
| Least privilege | A.5.15, A.8.2 | CC6.3 | `tests/test_rbac_teams.py` |
| Secure authentication | A.8.5, A.5.17 | CC6.1, CC6.2 | `tests/test_sso.py`, `tests/test_security.py` |
| Cryptography | A.8.24 | CC6.1, CC6.7 | `tests/test_data_encryption.py` |
| Data leakage prevention | A.8.12 | CC6.7 | `tests/test_log_trap.py` |
| Logging and audit trail | A.8.15 | CC7.2 | `app/core/audit.py`, `tests/test_observability.py` |
| Secure configuration | A.8.9 | CC7.1 | `tests/test_production_settings.py` |
| Change management | A.8.32 | CC8.1 | API contract and migration checks |
| Vulnerability management | A.8.8 | CC7.1 | dependency and image scans |
| Supply chain | A.5.21 | CC6.8, CC9.2 | SBOM, pinned and scanned agent skills |

## How it is verified

Every change to the template renders projects and runs their checks: the backend suite
against a real PostgreSQL (database segregation and migrations included, where a skipped test
counts as a failure), the frontend build and translations, the documentation build, the API
contract and the generated client, and every Compose stack. The review of the code Keelstone
builds on found defects that are fixed, each with a regression test. Among them: commits that
reached the client as successes after failing, access tokens placed in redirect URLs, a log
filter that could print passwords, accounts linked through unverified e-mail addresses, a
search that returned another organization's documents, and production workers running the
development image. [PROVENANCE.md](PROVENANCE.md) lists every change.

## Status and limits

What is not yet verified, or not yet built, in Keelstone 0.1.0:

- The Docker images and Compose stacks have not been started in Keelstone's own pipeline yet;
  their configuration is resolved and checked by the tests.
- Single sign-on is tested against a simulated provider, not yet against a live Entra ID or
  Keycloak tenant.
- The end-to-end browser tests (Playwright) of a generated project run in its GitHub Actions
  workflow (job `e2e`, against the development stack with Mailpit, about 15 minutes); the
  GitLab CI pipeline has no such job yet, and Keelstone's own pipeline does not run them.
- The frontend covers sign-in, organizations, members, API keys and administration. The agent
  chat and the knowledge bases are served by the API (REST and WebSocket) but have no
  interface yet; porting the chat components of the upstream Next.js frontend is planned.
- Row level security trusts the principal the application states on its connection: SQL
  injected into the application login could change it. The code uses bound parameters only;
  a context signed by the application and verified in the database is a possible next step.
- Planned: Helm charts.

## Documentation

The documentation site comes in English and Italian: getting started,
concepts (tenancy, sign-in and workload identity, security controls, languages,
observability), the API and settings reference generated from the code, and how Keelstone is
assembled.

## Development of the template

```bash
uv sync --all-groups
uv run just check            # house style, YAML, tooling, translations, render tests
uv run just test-affected    # render the defaults and run the checks the branch affects
uv run just test-generated   # every check of the generated project (the release gate)
uv run just skills           # install the official component skills for agents
uv run just docs             # build the documentation site with Zensical, both editions, strict
```

See [AGENTS.md](AGENTS.md) and [CONTRIBUTING.md](CONTRIBUTING.md).

## Built on

Keelstone stands on two open source templates and keeps their work visible. The backend, the
workers and the agent layer come from the
[Full-Stack AI Agent Template](https://github.com/vstorm-co/full-stack-ai-agent-template) by
Vstorm; the React frontend from the official
[Full Stack FastAPI Template](https://github.com/fastapi/full-stack-fastapi-template). Both are
MIT-licensed. Keelstone imports them at recorded commits, converts the first to Copier without
rewriting it, and adds the segregation, identity, contract, security and language layers
described above. [How Keelstone is assembled](docs/en/concepts/assembly.md) explains the method.

## The name

Keelstone, pronounced /ˈkiːl.stoʊn/ (KEEL-stone), joins the keel, the beam that carries a
ship, and the keystone, the stone that holds an arch together: the part every generated
service rests on.

## Licence

Apache License 2.0 (see [LICENSE](LICENSE) and [NOTICE](NOTICE)). The notices of the two
MIT-licensed templates are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) and are carried
into every generated project. The licence grants no right to use the Keelstone name or logo.
