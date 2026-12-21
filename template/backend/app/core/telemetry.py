"""OpenTelemetry tracing (Keelstone).

Traces are exported over OTLP/HTTP to the collector in ``OTEL_EXPORTER_OTLP_ENDPOINT``
(Jaeger, Tempo, Honeycomb, Datadog and others accept it). Without an endpoint nothing is
instrumented and there is no overhead. Projects generated with Logfire do not call this
module: Logfire configures OpenTelemetry itself.

Instrumented: incoming HTTP requests (health checks and metrics excluded), SQLAlchemy queries,
outgoing httpx calls, Redis commands and model calls of the agent (``app/agents/telemetry.py``).
Log records carry the trace and span ids (``app/core/logging.py``); every span carries the
identifiers of the work in progress (``app/core/telemetry_context.py``). The task workers call
``setup_tracing`` without an application (``app/worker/telemetry.py``).
"""

from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.instrumentation.redis import RedisInstrumentor
from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased

from app.core.config import settings
from app.core.telemetry_context import (
    ContextSpanProcessor,
    configure_propagation,
    truncate_client_address,
)
from app.db.session import engine, system_engine

# Comma-separated regular expressions of paths that produce no spans.
EXCLUDED_URLS = "/health,/metrics"

_provider: TracerProvider | None = None


def tracing_enabled() -> bool:
    return bool(settings.OTEL_EXPORTER_OTLP_ENDPOINT)


def build_provider(processor: SpanProcessor) -> TracerProvider:
    """A tracer provider describing this service, sampling as configured."""
    resource = Resource.create(
        {
            "service.name": settings.OTEL_SERVICE_NAME,
            "deployment.environment": settings.ENVIRONMENT,
        }
    )
    # Keelstone: the sampling decision of a remote caller is not trusted (a client could ask for
    # every request to be recorded); the ratio decides from the trace id, so the jobs of a sampled
    # request, whose parent is remote too, are sampled with it.
    ratio = TraceIdRatioBased(settings.OTEL_TRACES_SAMPLE_RATIO)
    sampler = ParentBased(ratio, remote_parent_sampled=ratio, remote_parent_not_sampled=ratio)
    provider = TracerProvider(resource=resource, sampler=sampler)
    provider.add_span_processor(ContextSpanProcessor())
    provider.add_span_processor(processor)
    return provider


def instrument_app(app: FastAPI, provider: TracerProvider) -> None:
    """Instrument the requests of ``app`` only (tests use it with an in-memory exporter)."""
    FastAPIInstrumentor.instrument_app(
        app,
        tracer_provider=provider,
        excluded_urls=EXCLUDED_URLS,
        # Keelstone: the client address is kept as its network (personal data).
        server_request_hook=truncate_client_address,
    )


def setup_tracing(app: FastAPI | None = None) -> None:
    """Export traces when an OTLP endpoint is configured. Safe to call more than once.

    Without ``app`` (a task worker) no HTTP server is instrumented.
    """
    global _provider
    if not tracing_enabled() or _provider is not None:
        return
    endpoint = f"{settings.OTEL_EXPORTER_OTLP_ENDPOINT.rstrip('/')}/v1/traces"
    _provider = build_provider(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
    trace.set_tracer_provider(_provider)
    # Keelstone: W3C trace context only, read from callers only behind a trusted gateway.
    configure_propagation(settings.TRUST_INBOUND_TRACE_CONTEXT)
    if app is not None:
        instrument_app(app, _provider)
    SQLAlchemyInstrumentor().instrument(
        engines=[engine.sync_engine, system_engine.sync_engine], tracer_provider=_provider
    )
    HTTPXClientInstrumentor().instrument(tracer_provider=_provider)
    RedisInstrumentor().instrument(tracer_provider=_provider)
    # Imported here: the agents package loads the agent, which the importers of this module
    # (the application factory, the worker set-up) must not load first.
    from app.agents.telemetry import instrument_agents

    instrument_agents(_provider)


def shutdown_tracing() -> None:
    """Flush the spans still in memory (called when the application stops)."""
    global _provider
    if _provider is not None:
        _provider.shutdown()
        _provider = None
