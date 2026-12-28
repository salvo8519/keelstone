"""Who and what a log line or a span belongs to (Keelstone).

One context variable holds the identifiers of the work in progress: organization, user, kind of
principal, API key, sign-in session, conversation and agent turn. They are bound where they
become known: authentication where it resolves the principal (``app/api/deps.py``), the agent
where it starts a turn and resolves its conversation (``app/services/agent.py``), a worker where
it starts a job (``app/worker/telemetry.py``). Every log record carries them
(``app/core/logging.py``) and every span gets them as attributes when it starts
(``ContextSpanProcessor``), so logs and traces can be filtered by organization or conversation.

Identifiers only: never a name, an address or content (threat model, decision record 0003). The
context describes the work for observation; it is never used for authorization, which reads the
verified principal (``app/api/deps.py``, ``app/db/tenancy.py``).
"""

import re
from collections.abc import Generator, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, fields, replace
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from opentelemetry import context as otel_context
from opentelemetry import propagate, trace
from opentelemetry.sdk.trace import ReadableSpan, Span, SpanProcessor
from opentelemetry.sdk.trace.sampling import ParentBased, Sampler, TraceIdRatioBased
from opentelemetry.trace import SpanKind, Status, StatusCode
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from app.core.log_privacy import error_trace, private_url
from app.core.sanitize import ip_prefix


class PrincipalType(StrEnum):
    """Who acts: a person, an organization API key, or a CI job by workload identity."""

    USER = "user"
    API_KEY = "api_key"
    WORKLOAD = "workload"


PRINCIPAL_TYPES = frozenset(principal.value for principal in PrincipalType)

# The fields that hold UUIDs, and the others' shape (session ids, turn ids, trust names): what a
# job message may set when the worker restores a context (``job``).
UUID_FIELDS = frozenset({"organization_id", "user_id", "api_key_id", "conversation_id"})
TOKEN_FIELD = re.compile(r"[A-Za-z0-9_-]{1,64}")


@dataclass(frozen=True)
class TelemetryContext:
    """The identifiers of the work in progress; a field is None until it is known.

    ``sid`` is the ``sid`` claim of the session's tokens (the id of the sign-in session): an
    identifier, not a credential, named as the claim because the log redaction hides any field
    called ``session_id`` (``app/core/logging.py``).
    """

    organization_id: str | None = None
    user_id: str | None = None
    principal_type: str | None = None
    api_key_id: str | None = None
    sid: str | None = None
    workload: str | None = None
    conversation_id: str | None = None
    turn_id: str | None = None

    def items(self) -> Iterator[tuple[str, str]]:
        """The known identifiers, by log field name."""
        for field in fields(self):
            value = getattr(self, field.name)
            if value is not None:
                yield field.name, value


# Log field name (the field of TelemetryContext) and the span attribute it becomes. Standard
# OpenTelemetry names where they exist (user, session, GenAI conversation), ``app.`` otherwise.
SPAN_ATTRIBUTES: Mapping[str, str] = {
    "organization_id": "app.organization.id",
    "user_id": "user.id",
    "principal_type": "app.principal.type",
    "api_key_id": "app.api_key.id",
    "sid": "session.id",
    "workload": "app.workload.trust",
    "conversation_id": "gen_ai.conversation.id",
    "turn_id": "app.turn.id",
}

IDENTIFIER_ATTRIBUTES = frozenset(SPAN_ATTRIBUTES.values())
FIELD_OF_ATTRIBUTE: Mapping[str, str] = {attribute: field for field, attribute in SPAN_ATTRIBUTES.items()}

# Span attributes that hold the address of a client, kept as its network (``ip_prefix``): current
# and earlier OpenTelemetry HTTP conventions.
CLIENT_ADDRESS_ATTRIBUTES = (
    "client.address",
    "network.peer.address",
    "http.client_ip",
    "net.peer.ip",
    "net.sock.peer.addr",
)


def truncate_client_address(span: trace.Span, scope: Mapping[str, object] | None = None) -> None:
    """Keep only the network of the client address on an HTTP server span (``ip_prefix``).

    A ``server_request_hook`` of the FastAPI instrumentation: the instrumentation writes the
    address after the span starts, so a span processor cannot change it.
    """
    attributes = getattr(span, "attributes", None) or {}
    for name in CLIENT_ADDRESS_ATTRIBUTES:
        address = attributes.get(name)
        if isinstance(address, str):
            span.set_attribute(name, ip_prefix(address) or "")

# Keelstone (#108): attributes of an HTTP server span that hold the request's URL or a text made
# from it, under the old and the new semantic conventions and Logfire's message.
URL_ATTRIBUTES = (
    "http.target",
    "http.url",
    "url.full",
    "url.path",
    "url.query",
    "logfire.msg",
)


def private_request_attributes(span: trace.Span, scope: Mapping[str, object] | None = None) -> None:
    """The ``server_request_hook`` of both instrumentations: only the network of the client
    address (``truncate_client_address``) and the URL without its credentials (``private_url``:
    a share token, the code and state of a sign-in callback)."""
    truncate_client_address(span)
    attributes = getattr(span, "attributes", None) or {}
    for name in URL_ATTRIBUTES:
        value = attributes.get(name)
        if isinstance(value, str) and (private := private_url(value)) != value:
            span.set_attribute(name, private)


def record_exceptions_privately(span: Span) -> None:
    """Every exception recorded on ``span`` keeps its type and frames, never its message
    (``error_trace``), the rule ``exit_job`` applies: a validation error quotes the value it
    rejected, a driver error the value of a parameter. Whoever records (an instrumentation,
    Logfire, the application), the attributes given here are written last."""
    record = span.record_exception

    def record_exception(
        exception: BaseException,
        attributes: Any = None,
        timestamp: int | None = None,
        escaped: bool = False,
    ) -> None:
        private = {
            **dict(attributes or {}),
            "exception.message": "",
            "exception.stacktrace": error_trace(exception),
        }
        record(exception, attributes=private, timestamp=timestamp, escaped=escaped)

    span.record_exception = record_exception  # ty: ignore[invalid-assignment]


# The name under which a job carries the context to the worker: a Taskiq label, a Celery
# message header, an ARQ keyword argument.
CARRIER_KEY = "telemetry_context"

# Spans of agent turns and of jobs, named by their kind (OpenTelemetry: low cardinality).
TURN_SPAN = "agent turn"
JOB_SPAN = "job {name}"

# Immutable (frozen), so one instance can be the default of every context.
_NOTHING_KNOWN = TelemetryContext()
_context: ContextVar[TelemetryContext] = ContextVar("telemetry_context", default=_NOTHING_KNOWN)
# W3C trace context only: the global propagator also sends baggage, which outgoing HTTP calls
# would forward to third parties.
_propagator = TraceContextTextMapPropagator()


class OutboundTraceContext(TraceContextTextMapPropagator):
    """W3C trace context sent with outgoing calls, never read from incoming requests.

    A client could otherwise choose the trace id of its requests (and so the sampling decision,
    which follows the trace id) or attach its requests to another trace.
    """

    def extract(self, carrier: Any, context: otel_context.Context | None = None, getter: Any = None) -> otel_context.Context:
        return context if context is not None else otel_context.Context()


def trace_sampler(ratio: float) -> Sampler:
    """The sampler of both tracing paths (OpenTelemetry and Logfire), for ``OTEL_TRACES_SAMPLE_RATIO``.

    The sampling decision of a remote caller is not trusted (a client could ask for every
    request to be recorded); the ratio decides from the trace id, so the jobs of a sampled
    request, whose parent is remote too, are sampled with it.
    """
    ratio_sampler = TraceIdRatioBased(ratio)
    return ParentBased(ratio_sampler, remote_parent_sampled=ratio_sampler, remote_parent_not_sampled=ratio_sampler)


def configure_propagation(trust_inbound: bool) -> None:
    """The process-wide propagator, for both tracing paths (OpenTelemetry and Logfire).

    W3C trace context only, never baggage: a client's baggage would become span attributes or
    reach the services this one calls. Incoming trace context is read only when the deployment
    trusts the caller (``TRUST_INBOUND_TRACE_CONTEXT``: a gateway that starts the traces). Jobs
    continue the request's trace through ``carrier`` and ``job``, whatever this setting.
    """
    propagate.set_global_textmap(
        TraceContextTextMapPropagator() if trust_inbound else OutboundTraceContext()
    )


def current() -> TelemetryContext:
    return _context.get()


def _span_attributes(values: Iterator[tuple[str, str]]) -> dict[str, str]:
    return {SPAN_ATTRIBUTES[name]: value for name, value in values}


def bind(**values: UUID | str | None) -> None:
    """Add identifiers to the work in progress, its current span included.

    None leaves a field as it is. The change stays in the current task and the tasks it starts.
    """
    known = {name: str(value) for name, value in values.items() if value is not None}
    _context.set(replace(_context.get(), **known))
    span = trace.get_current_span()
    if known and span.is_recording():
        span.set_attributes(_span_attributes(iter(known.items())))


class ContextSpanProcessor(SpanProcessor):
    """Gives every span the identifiers known when it starts, keeps only the network of a
    client address and the URL without its credentials the span starts with
    (``private_request_attributes``), and records its exceptions without their messages
    (``record_exceptions_privately``).

    The address is truncated here for whatever reads the span at its start (Logfire's pending
    spans, exported while a request or a WebSocket connection is still open); the ASGI
    instrumentation writes it again afterwards, which ``truncate_client_address`` handles as a
    request hook too. Logfire runs this processor before its pending span processor.
    """

    def on_start(self, span: Span, parent_context: otel_context.Context | None = None) -> None:
        private_request_attributes(span)
        record_exceptions_privately(span)
        attributes = _span_attributes(current().items())
        if attributes:
            span.set_attributes(attributes)

    def on_end(self, span: ReadableSpan) -> None:
        return None


def _tracer() -> trace.Tracer:
    # Looked up at every use: the provider is installed after this module is imported.
    return trace.get_tracer(__name__)


@contextmanager
def agent_turn(turn_id: str | None = None, trace_context: Mapping[str, str] | None = None) -> Generator[str]:
    """One turn of an agent: its turn id in the context and a span around the turn. A turn
    bound to its connection gets a new id; a durable turn (decision record 0006) names its own,
    and its span continues the trace of the request that admitted it (``trace_context``, a W3C
    carrier), or starts a trace of its own."""
    turn_id = turn_id or str(uuid4())
    token = _context.set(replace(_context.get(), turn_id=turn_id))
    try:
        parent = _propagator.extract(trace_context) if trace_context else None
        with _tracer().start_as_current_span(TURN_SPAN, context=parent):
            yield turn_id
    finally:
        _context.reset(token)


def trace_context() -> dict[str, str]:
    """The W3C trace context of the current span, and nothing else: what a durable turn keeps
    (``TurnOptions.trace_context``) so that its span continues the request that admitted it."""
    values: dict[str, str] = {}
    _propagator.inject(values)
    return values


def carrier() -> dict[str, str]:
    """What a job takes to the worker: the identifiers and the W3C trace context."""
    return dict(current().items()) | trace_context()


def valid_identifier(name: str, value: object) -> str | None:
    """``value`` if it has the form of the identifier ``name`` holds, otherwise None."""
    if not isinstance(value, str):
        return None
    if name in UUID_FIELDS:
        try:
            return str(UUID(value))
        except ValueError:
            return None
    if name == "principal_type":
        return value if value in PRINCIPAL_TYPES else None
    return value if TOKEN_FIELD.fullmatch(value) else None


def restore(values: Mapping[str, str]) -> TelemetryContext:
    """The context a job message names: each identifier checked for its shape, the rest dropped.

    A message comes through the queue, outside the request: what it carries is only written to
    logs and spans, so a malformed value is left out rather than refused.
    """
    known = {name: valid_identifier(name, values[name]) for name in SPAN_ATTRIBUTES if name in values}
    return TelemetryContext(**{name: value for name, value in known.items() if value is not None})


@contextmanager
def job(name: str, values: Mapping[str, object] | None) -> Generator[trace.Span]:
    """Run a job in the context of the request that queued it.

    The identifiers of ``values`` (a ``carrier()``) are restored and the job's span continues
    the trace of the request; without them (a scheduled job) the job starts a trace of its own.
    """
    received = {key: value for key, value in (values or {}).items() if isinstance(value, str)}
    token = _context.set(restore(received))
    try:
        with _tracer().start_as_current_span(
            JOB_SPAN.format(name=name), context=_propagator.extract(received), kind=SpanKind.CONSUMER
        ) as span:
            yield span
    finally:
        _context.reset(token)


# The job a task queue started in a hook and ends in another (``enter_job``, ``exit_job``). Both
# hooks run in the job's own context (Taskiq: the asyncio task of the message; Celery: the
# thread of the task), so two deliveries of one task id never share it.
_running_job: ContextVar[ExitStack | None] = ContextVar("running_job", default=None)


def enter_job(name: str, values: Mapping[str, object] | None) -> None:
    """``job`` for task queues that start and end a job in two hooks; end it with ``exit_job``.

    A job whose end hook never ran (the worker skipped it after an error) is ended first.
    """
    exit_job()
    stack = ExitStack()
    stack.enter_context(job(name, values))
    # Set after the job's context, so that closing the stack restores the context before it.
    _running_job.set(stack)


def exit_job(error: BaseException | None = None) -> None:
    """End the job ``enter_job`` started in this context; ``error`` marks its span as failed."""
    stack = _running_job.get()
    if stack is None:
        return
    _running_job.set(None)
    if error is not None:
        span = trace.get_current_span()
        # Keelstone: the type and the frames of the error, never its message, which may name a
        # file or carry content (app/core/log_privacy.py).
        span.record_exception(
            error, attributes={"exception.message": "", "exception.stacktrace": error_trace(error)}
        )
        span.set_status(Status(StatusCode.ERROR, type(error).__name__))
    stack.close()
