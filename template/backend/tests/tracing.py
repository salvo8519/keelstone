"""The process-wide tracer provider of the tests, with spans kept in memory (Keelstone).

OpenTelemetry accepts one global provider per process. Code that traces through it (agent
turns, jobs) is tested with this one; the provider carries the identifiers of the context to
every span, as the application's does (``app/core/telemetry.py``).
"""

from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.core.telemetry_context import ContextSpanProcessor

EXPORTER = InMemorySpanExporter()


def provider_with(exporter: InMemorySpanExporter) -> TracerProvider:
    """A provider that gives spans the context identifiers and keeps them in ``exporter``."""
    provider = TracerProvider()
    provider.add_span_processor(ContextSpanProcessor())
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return provider


def global_spans() -> InMemorySpanExporter:
    """The exporter of the global provider, installed on first use and emptied."""
    if not isinstance(trace.get_tracer_provider(), TracerProvider):
        trace.set_tracer_provider(provider_with(EXPORTER))
    EXPORTER.clear()
    return EXPORTER
