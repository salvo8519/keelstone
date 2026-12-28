# API reference and observability

## API reference

`/docs` serves the API reference with [Scalar](https://scalar.com), branded with the Copier
answers `brand_name` and `brand_primary_color`: page title, favicon (the same mark as the
frontend), accent color, no vendor link. Swagger UI and ReDoc are switched off. The reference
and `openapi.json` exist in `local`, `development` and `staging`, not in `production`.

The page makes no calls to third parties. Telemetry, the AI agent, the hosted fonts, the
request proxy and the button that opens Scalar's client are disabled, and the page carries
its own Content Security Policy, built from the rendered HTML: scripts only from the pinned
Scalar bundle and the page's inline script (by hash), connections only to the API itself.

The bundle comes from jsDelivr, pinned to an exact version in `API_DOCS_SCALAR_JS_URL`. For
installations without internet access, serve a copy of
`@scalar/api-reference/dist/browser/standalone.js` from your infrastructure and point the
setting at it: the policy follows the setting.

## Logs

Logs are JSON lines on standard output, ready for Loki, Elasticsearch or CloudWatch
(`LOG_FORMAT=text` for a terminal). Each record carries `timestamp`, `level`, `logger`,
`message`, any `extra=` fields, the `request_id` of the HTTP request and, when tracing is on,
`trace_id` and `span_id`. E-mail addresses, tokens and passwords are redacted for every logger.
A request rejected by validation (422) is an expected outcome and is not logged as an error. A
validation error that reaches a log line, in a message, a field or a traceback, is written as the
location and the type of each failure, never with the values the client sent (a password that
breaks the password rules, a token). A database error is written as its type and SQLSTATE,
without the driver's message, which may quote a parameter's value. Paths are written as their
route template (`/api/v1/conversations/shared/{token}`), and in every line, the server's access
lines included, the token of a shared conversation and the `code` and `state` of a sign-in
callback are replaced with `[REDACTED]`.
Ingestion and sync never log a file's name, which is often personal data (a CV, a contract):
their lines name the document by its id, or a file without a document by a reference to its
path (`file-` and 16 hexadecimal digits of an HMAC-SHA256 keyed from `LOG_REFERENCE_KEY`, so a
reader of the logs cannot confirm a guessed name). Their errors are logged as the type and the
frames of the exception, without its message, and the tasks of the worker end with an error that
names the document or the sync only. The same path keeps the same reference while
`LOG_REFERENCE_KEY` stays the same: a new key breaks the correlation with older logs. Every
process that logs receives it, the turn worker included, which does not receive `SECRET_KEY`.
The command line still prints names to the terminal of its operator.

Each record also names the work it belongs to, with the fields known at that point:
`organization_id`, `user_id`, `principal_type` (`user`, `api_key` or `workload`),
`api_key_id`, `sid` (the sign-in session, the `sid` claim of its tokens), `workload` (the
trust of a CI job signed in by workload identity), `conversation_id`
and `turn_id` (one turn of the agent). Authentication sets them where it resolves the caller,
the agent where it starts a turn and resolves its conversation, so the lines of one tenant or
one conversation can be selected with a filter on the field. A field passed with `extra=`
keeps its own value. They are identifiers only: names, addresses, prompts and documents
never reach logs or spans, and the agents log the length of a prompt, not its text. The
fields serve observation only; no access decision reads them.

The `request_id` is the `X-Request-ID` response header and the `request_id` field of Problem
Details errors, so an error reported by a client leads to its log lines. A request id sent by
the client is kept only when it is a plain identifier (letters, digits, `._:-`, at most 128
characters).

## Traces

With `OTEL_EXPORTER_OTLP_ENDPOINT` set (for example `http://otel-collector:4318`), traces are
exported over OTLP/HTTP to any OpenTelemetry backend: incoming requests (health checks and
metrics excluded), SQL queries, outgoing httpx calls, Redis commands, agent turns and model
calls. Every span carries the identifiers of the logs as attributes: `app.organization.id`,
`user.id`, `app.principal.type`, `app.api_key.id`, `session.id`, `app.workload.trust`,
`gen_ai.conversation.id` and `app.turn.id`. The address of a client is kept as its network
(`/24` for IPv4, `/48` for IPv6), and the URL attributes of a request without the credentials
the logs hide. An exception recorded on a span keeps its type and frames: its
`exception.message` is empty, whoever records it. With Pydantic AI, each model call is a span with the OpenTelemetry semantic
conventions for generative AI (`gen_ai.*`: operation, model, token usage), without the prompt
or the answer; the other frameworks have no model spans yet.
`OTEL_TRACES_SAMPLE_RATIO` samples a share of the traces, decided from the trace id; the jobs
of a sampled request are sampled with it. Without an endpoint nothing is instrumented.

In a project generated with Pydantic Logfire, Logfire configures OpenTelemetry instead. The same
two settings apply: with `OTEL_EXPORTER_OTLP_ENDPOINT` set, Logfire also sends its traces,
metrics and logs to that collector (with or without a Logfire token), and
`OTEL_TRACES_SAMPLE_RATIO` samples its traces with the same rule. The service is named by
`LOGFIRE_SERVICE_NAME`, so `OTEL_SERVICE_NAME` is not rendered.
The endpoint is written to the process environment, where Logfire reads it, so the processes
the application starts inherit it, as they would when it is set in the environment.

Incoming trace context is not read by default: each request starts its own trace, so a client
can neither choose its trace id (and with it the sampling decision) nor attach its requests to
another trace. Behind a gateway that starts the traces and removes the `traceparent` header
from outside callers, set `TRUST_INBOUND_TRACE_CONTEXT=true` to continue the gateway's traces.
Baggage is never read: a client cannot set span attributes such as the organization or the
user. Outgoing calls carry the W3C trace context only, and requests to addresses chosen by
tenants or by content (webhooks, fetched pages, MCP servers) carry none.

Background jobs continue the trace of the request that queued them, on Taskiq, Celery and
ARQ alike: the message carries the W3C trace context and the identifiers, and the worker runs
the job under a `job <task name>` span of the same trace, with the same fields in its log
lines. An ingestion job is found in the trace of its upload. Scheduled jobs start their own
trace. Workers write the same JSON lines as the API, once: the logging set-up of the Taskiq,
Celery and ARQ command lines is replaced by the application's. The context a job carries is
written as `[CONTEXT]` where a task queue prints the job's arguments.

The WebSocket events of the agent carry the `turn_id` of their turn, the value found in the
turn's logs and spans; it becomes the `runId` of the AG-UI events when the agent stream adopts
that protocol.

Projects generated with `logfire` use Logfire for tracing instead, which is itself built on
OpenTelemetry. The same rules apply: identifiers on every span (kept by Logfire's scrubbing
only when they have the form of an identifier), client addresses as networks, incoming trace
context only with `TRUST_INBOUND_TRACE_CONTEXT`, no baggage, and model call spans without the
prompt or the answer. The FastAPI instrumentation records no argument of a request (bodies hold
passwords, tokens and messages, and Logfire's scrubbing recognises some of them by name only);
a request rejected by validation records the location and the type of each failure.

Known limits: with ARQ, the two lines the worker writes before its start-up hook (the list of
functions and the Redis version) are plain text, and the lines ARQ writes around each job
(start, end, failure) carry no identifiers, because ARQ writes them outside the job.

## Metrics

`/metrics` exposes Prometheus metrics: request counts and latencies per route, plus the
standard process metrics. With `PROMETHEUS_AUTH_TOKEN` the endpoint requires it as a bearer
token. The endpoint is served on the API port, so staging and production refuse to start
without a token; give the same token to the scraper (`authorization` in the Prometheus job).

Known limit: the metrics registry belongs to one process; multiprocess collection is not
configured. The production Compose stack runs four Uvicorn processes (`WEB_CONCURRENCY`), so each
scrape answers with the counters of one of them, chosen by the connection, and the series jump
between scrapes. The Kubernetes Deployment runs one process per pod for this reason, and scales
by pods.

## Health probes

`/api/v1/health/live` and `/api/v1/health/ready` answer without authentication, so they report
a status per dependency (`healthy`, `unhealthy`, `unknown`) and nothing else: no error text,
no environment. The reason of a failed check is logged by `app.api.routes.v1.health` with the
exception.

## Security headers

Every response carries a Content Security Policy, `X-Content-Type-Options`,
`X-Frame-Options`, `Referrer-Policy` and `Permissions-Policy`.
