# Roadmap

This page states where Keelstone stands, the architectural rules the next releases follow, and
the work planned for release 0.2.0. It is reviewed at the start of every release.

## Where 0.1.0 stands

The foundations are in place and verified: tenant isolation enforced by PostgreSQL row-level
security, governed API keys, a versioned API contract checked in CI, rotating sessions with
reuse detection, English and Italian, Copier updates and Kubernetes manifests.

The product on top of the foundations is not yet complete:

- The agent layer and retrieval have full APIs, but the frontend has no chat and no document
  screens.
- API keys are governed but do not yet open the business routes, so a customer system cannot
  integrate with them.
- Sessions have no registry and no absolute lifetime.
- Logs and traces do not carry the tenant, the session or the conversation, and model usage is
  not measured per tenant.
- A failed document ingestion is reported as complete.

Release 0.2.0 closes this gap before adding breadth.

## Interaction model

A platform that serves both people in a chat and business systems offers three interaction
lanes. Each lane has its own contract. The choice depends on how long the work takes, who is
waiting, and what happens if the connection drops.

| Lane | When | Contract | Examples |
| --- | --- | --- | --- |
| Request and response | Short work whose duration does not grow with the input (about 2 seconds at the 99th percentile) | `200` or `201` with the result, declared timeout | Records, reads, role changes |
| Asynchronous job | Long work, work proportional to the input, batches, anything that must survive a restart | `202 Accepted` with the location of a job resource, pollable status, notification on completion | ERP imports, ingestion of many documents, reindexing, exports |
| Interactive stream | A person waits and reads while the system produces | Typed events, the first within a few hundred milliseconds | Chat turns, hand-offs between agents |

Business logic lives once, in the service layer. A lane is only how that logic is exposed: the
same import runs synchronously for ten rows and as a job for ten thousand, with one
implementation.

### Asynchronous jobs

The design follows the long-running operation patterns of Google AIP-151 and the Microsoft REST
API guidelines.

- **A job resource in PostgreSQL**, under row-level security: type, status (`queued`,
  `running`, `succeeded`, `failed`, `partially_succeeded`, `cancelled`), progress, the principal
  that started it (user or API key), the trace identifier and an error summary. PostgreSQL is
  the source of truth; the task queue is the transport, fed by the existing outbox, so an
  accepted job is never lost between the response and the queue.
- **Idempotent submission**: `POST` with a mandatory `Idempotency-Key`. A repeated submission
  returns the same job.
- **Large inputs outside the request**: the client uploads a file (NDJSON or CSV) to object
  storage through a signed URL and starts a job that references it.
- **Per-row outcome**: a batch of ten thousand rows with twelve errors ends as
  `partially_succeeded`, with the twelve rows available for correction.
- **Chunked processing with checkpoints**: a worker that stops resumes from the last confirmed
  chunk.
- **Fairness between tenants**: a concurrency limit per organization and separate queue classes
  for interactive and batch work.
- **Notification**: a signed webhook on completion, delivered through the outbox; a status
  stream over SSE for user interfaces; polling as the fallback. Jobs can be cancelled.
- **Retention**: results and error rows expire after a configurable period.

### Chat and agent hand-offs

- **A turn is durable, its answer is a stream.** Decision record
  [0006](decisions/0006-durable-agent-turns.md) separates the two. The turn is a row in
  PostgreSQL, admitted in one transaction with its prompt and its quota, and run by a dedicated
  turn worker that is independent of the task backend. What the person reads is still a stream
  of events, token by token. A reload, a network change or a restart of the API therefore loses
  no answer; a turn whose worker dies ends in a stated error with its partial text kept, and is
  never run a second time.
- **Hand-offs run in process, inside the turn worker.** Within a turn, the main agent delegates
  to a specialist agent as it would call a tool: the specialist runs in the same process and
  the same segment of the turn, and its events are appended to the turn's stream with the same
  sequence. The queue is in front of the turn, never between agents. A queue between agents
  would put a claim, and its latency, before every delegation, and would split one answer over
  several streams, each with its own owner and sequence, which the resume by sequence number
  cannot follow. Token usage is summed on the turn, so per-tenant measurement stays exact.
  Independent specialists run concurrently, and none outlives its segment.
- **One event protocol, two transports.** The events are AG-UI (decision record 0002),
  written by the turn worker to one Redis
  Stream per turn; a segment of a turn is one AG-UI run. WebSocket serves the browser, which
  needs a return channel (stop, answers to clarifying questions, tool decisions); Server-Sent
  Events serve integrations with an API key, because it is a plain HTTP request that passes
  corporate proxies. Both are subscribers of the same stream, so any API replica serves any
  turn.
- **A time budget per turn.** It bounds the running time summed over the segments of a turn;
  waiting for the person does not count. A tool that can exceed it starts an asynchronous job
  and returns its identifier; the chat shows progress and the result when it arrives.
- **Resumable streams.** Events of a turn carry a sequence number, so a client that reconnects
  resumes from the last event it received, with `Last-Event-ID` over SSE and a `subscribe`
  frame over WebSocket. A client that cannot be resumed is told to reload the conversation.
- **Questions and approvals hold nothing.** A clarifying question or a tool approval ends the
  segment and stores its state. No worker and no connection is held, the answer can come hours
  later from another device, and a new prompt supersedes a forgotten question.
- **Long workflows are jobs, not chats.** Flows that last hours or wait for human approval keep
  their state in the database and resume.

### Integration adapters

The template does not ship adapters for specific ERP products. It ships the frame on which a
project writes one:

- **A connector contract**: declared capabilities (read, write, events), authentication,
  pagination, field mapping to the internal model, and the rate limits of the remote system.
- **Every synchronization runs as a job**, and inherits idempotency, per-row outcome, resumption,
  fairness and notification.
- **Credentials encrypted per organization** with the existing rotating keys; outbound calls
  protected against DNS rebinding.
- **A generic CSV and REST connector** with tests, as the reference implementation.
- **One mechanism**: the synchronization sources of knowledge bases become connectors of the
  same kind.

## Release 0.2.0

Goal: the promise of the template is visible and kept. A customer signs in, loads documents into
a knowledge base, chats with the agent, connects a business system with an API key, and the
operator sees cost and errors per customer.

| Block | Scope | Depends on | Size |
| --- | --- | --- | --- |
| A. Fixes and design decisions ([#68](https://github.com/salvo8519/keelstone/issues/68)) | Real error status for failed ingestion, with tests of the error paths; real chunk count; OCR and reranker wired or removed; no exception text sent to clients; timeout on clarifying questions; removal of unused upstream remnants; connector guide aligned with the code; type checks in the template matrix. A real start of the containers. Written decisions before code: the data model of the new tables with migration ranges reserved per block, the event protocol (custom or AG-UI), and the threat model of the release. A baseline retrieval evaluation set (hit rate, recall and mean reciprocal rank at k). Security fixes found by the competitive review: sync source cloning across organizations, SSRF protection with a pinned address, 12-byte collection suffixes. The Compose stack started in CI; GitHub workflows analysed with zizmor | None | S-M |
| B. Operational identity ([#69](https://github.com/salvo8519/keelstone/issues/69)) | Tenant, user, session and conversation on every log line and span; turn identifiers on the WebSocket; trace context propagated to workers; GenAI spans on the OpenTelemetry path; a session registry in PostgreSQL with Redis as cache, absolute and idle lifetimes, per-device listing and revocation; token usage measured per tenant, independent of billing, with retention and partitioning of usage events; quotas and budgets per organization | A | M-L |
| C. Integrations: API, jobs, adapters ([#70](https://github.com/salvo8519/keelstone/issues/70)) | API keys on the conversation, knowledge base and retrieval routes; agent tools authorized by the scopes of the calling key; the generic job resource; signed outbound webhooks; the connector contract with a reference connector; rate limits on reads and uploads; the enterprise API contract: problem details declared in OpenAPI, uniform validation errors, an error code catalog, `Deprecation` and `Sunset` headers with a written policy, an API changelog, ETags, `RateLimit` headers, one pagination format | A | L |
| D. Application shell ([#71](https://github.com/salvo8519/keelstone/issues/71)) | Reusable components, built when the knowledge base and chat screens need them: a data table with sorting, filters, selection and bulk actions; a detail panel; breadcrumbs; a command palette; a sidebar grouped by module; a dashboard with indicators; a notification center for asynchronous jobs. Complete member and invitation management. WCAG 2.2 AA conformance checked with axe in the end-to-end tests | A | M-L |
| E. Knowledge bases ([#72](https://github.com/salvo8519/keelstone/issues/72)) | Parsing and chunking settings per knowledge base, recorded on each document; reindexing as a job; a chunk preview before embedding; true hybrid search; a size limit for heading-based chunking; screens for knowledge bases, uploads and ingestion status. Every retrieval change measured on the evaluation set; answer faithfulness added to it, measured by a judge model (moved from A: it costs model calls and is not deterministic, and it matters when retrieval changes) | A, D, jobs from C | M-L |
| F. Chat ([#73](https://github.com/salvo8519/keelstone/issues/73)) | Chat screens ported from the upstream template; durable turns run by a dedicated turn worker (decision record 0006, sixteen slices); agent hand-offs in process inside the turn worker; one event protocol over WebSocket and SSE; an SSE endpoint for the agent with API keys; a time budget per turn; resumable streams; questions and approvals that survive a restart; structured citations, clarifying questions and model selection. Tests with recorded model responses and a small suite against a real model | B, C, D, E | L |
| G. Release gate ([#74](https://github.com/salvo8519/keelstone/issues/74)) | A real use of the platform as a user; end-to-end tests extended to chat, documents and jobs; green CI on generated projects; README and documentation updated | All | S |

```mermaid
flowchart LR
  A[A. Fixes and decisions] --> B[B. Operational identity]
  A --> C[C. Integrations]
  A --> D[D. Application shell]
  A --> E[E. Knowledge bases]
  D --> E
  C --> E
  C --> F[F. Chat]
  D --> F
  E --> F
  B --> F
  B --> G[G. Release gate]
  F --> G
```

A comes first: it is small, removes defects that would otherwise sit under the new screens, and
fixes the decisions that the parallel blocks share. B, C and D then run in parallel, because
they touch different areas. The first visible slice comes early: D, E and F start with a thin
slice (an upload into a knowledge base and a basic chat, ported from upstream) that reaches
`main` right after A; the blocks then deepen it. G closes the release.

## Deferred to 0.3.0

- Enterprise identity: multi-factor authentication, single sign-on per organization with an
  enforced domain, SCIM, a key ring for secrets, `aud` and `iss` claims.
- A complete audit trail that customers can query and export.
- Operations: a Helm chart, the frontend and a migration job on Kubernetes, scaling, backup and
  restore, published images.
- Upstream agent capabilities (memory, MCP, web search), one at a time, each with its tests.
- Milvus, TypeScript 7, guardrails and agent evaluation.

## How the roadmap stays current

The roadmap is reviewed against the market on a fixed cadence, so that it records where
Keelstone must lead and never describes a market that has moved.

- **Monthly review**, on the first day of the month: changes in the two upstream templates since
  the commits in `PROVENANCE.md`, a scan of comparable templates and of what enterprise buyers
  expect, and a scored assessment from seven viewpoints (software engineering, data
  architecture, AI architecture, AI engineering, business use, user experience, security and
  operations). The output is one issue, "Roadmap review YYYY-MM", labelled `roadmap-review`, with
  findings and proposals. Upstream security fixes come first.
- **Decision by the maintainer**: accepted proposals become tasks in the block issues, changes
  of milestone, or new design decision records; this page changes in the same pull request.
- **Release planning**: at the start of each release the latest review is the input of the
  milestone, together with a full competitive analysis.

Last reviewed: 2026-12-19.

## How the roadmap is delivered

A block is the unit of planning; a vertical slice is the unit of delivery. Shared design choices
are recorded first, as [design decisions](decisions/index.md).

- Each block is one issue in the release milestone, with its goal, acceptance criteria, task
  list, data decisions and threat model, written before the code.
- Each pull request is one complete, usable slice of about 800 changed lines at most, excluding
  generated files, lock files and translations. It is merged as soon as it is green, so a branch
  lives for a slice, not for a block. The earlier pull requests of a block reference the issue,
  the last one closes it.
- Inside a slice, each task is a commit with focused local tests. The local gate runs before the
  pull request; review runs once per pull request, by the risk tier in `AGENTS.md`.
- Slices in the Security tier stay small and separate from the others.
- Parallel blocks use the migration ranges reserved in block A.
