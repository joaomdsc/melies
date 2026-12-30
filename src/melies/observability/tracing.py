"""OpenTelemetry distributed tracing configuration for Melies."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    ConsoleSpanExporter,
    SimpleSpanProcessor,
)
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from melies import __version__
from melies.config.settings import MeliesSettings, OtelExporterType


@dataclass(slots=True)
class TracingRuntime:
    """Holds the active OpenTelemetry `TracerProvider` and optional test exporter."""

    provider: TracerProvider
    exporter_type: OtelExporterType
    memory_exporter: InMemorySpanExporter | None = None

    def get_tracer(self, name: str = "melies") -> trace.Tracer:
        """Return an OpenTelemetry `Tracer` bound to this runtime's provider."""
        return self.provider.get_tracer(name, __version__)

    def shutdown(self) -> None:
        """Flush and cleanly shut down span processors."""
        self.provider.shutdown()


_ACTIVE_RUNTIME: TracingRuntime | None = None
_HTTPX_INSTRUMENTED: bool = False


def configure_tracing(settings: MeliesSettings) -> TracingRuntime:
    """Initialize OpenTelemetry tracing based on `settings.otel_exporter`.

    Supports `cloud_trace` (Google Cloud Trace on Cloud Run), `otlp` (local OTLP/HTTP
    collectors such as Jaeger or Phoenix), `console` (local dev debugging), `memory`
    (in-memory span verification for unit tests), and `none`.
    """
    global _ACTIVE_RUNTIME

    resource = Resource.create(
        {
            "service.name": settings.app_name,
            "service.version": __version__,
            "deployment.environment": settings.environment,
        }
    )
    provider = TracerProvider(resource=resource)
    memory_exporter: InMemorySpanExporter | None = None

    if settings.otel_exporter == OtelExporterType.MEMORY:
        memory_exporter = InMemorySpanExporter()
        provider.add_span_processor(SimpleSpanProcessor(memory_exporter))
    elif settings.otel_exporter == OtelExporterType.CONSOLE:
        provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))
    elif settings.otel_exporter == OtelExporterType.OTLP:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        exporter = (
            OTLPSpanExporter(endpoint=settings.otel_otlp_endpoint)
            if settings.otel_otlp_endpoint
            else OTLPSpanExporter()
        )
        provider.add_span_processor(BatchSpanProcessor(exporter))
    elif settings.otel_exporter == OtelExporterType.CLOUD_TRACE:
        # CloudTraceSpanExporter integrates directly with Cloud Run ADC and Cloud Trace;
        # deployments using the newer GCP Telemetry OTLP API can set OtelExporterType.OTLP.
        from opentelemetry.exporter.cloud_trace import (
            CloudTraceSpanExporter,  # ty: ignore[deprecated]
        )

        exporter = CloudTraceSpanExporter(  # ty: ignore[deprecated]
            project_id=settings.gcp_project_id,
        )
        provider.add_span_processor(BatchSpanProcessor(exporter))

    # OpenTelemetry's global set_tracer_provider logs a warning if called twice; we
    # keep `_ACTIVE_RUNTIME` as the canonical provider so tests can reconfigure cleanly.
    if _ACTIVE_RUNTIME is None:
        trace.set_tracer_provider(provider)

    runtime = TracingRuntime(
        provider=provider,
        exporter_type=settings.otel_exporter,
        memory_exporter=memory_exporter,
    )
    _ACTIVE_RUNTIME = runtime
    return runtime


def get_active_tracing_runtime() -> TracingRuntime | None:
    """Return the most recently configured `TracingRuntime`, if any."""
    return _ACTIVE_RUNTIME


def get_tracer(name: str = "melies") -> trace.Tracer:
    """Return a `Tracer` from the active runtime, falling back to global OTel provider."""
    if _ACTIVE_RUNTIME is not None:
        return _ACTIVE_RUNTIME.get_tracer(name)
    return trace.get_tracer(name, __version__)


def get_current_trace_ids() -> tuple[str | None, str | None]:
    """Return hex `(trace_id, span_id)` for the currently active span, or `(None, None)`."""
    span = trace.get_current_span()
    ctx = span.get_span_context()
    if ctx is None or not ctx.is_valid:
        return None, None
    return format(ctx.trace_id, "032x"), format(ctx.span_id, "016x")


def instrument_fastapi_app(app: Any) -> None:
    """Attach OpenTelemetry FastAPI auto-instrumentation to `app`."""
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    provider = _ACTIVE_RUNTIME.provider if _ACTIVE_RUNTIME is not None else None
    FastAPIInstrumentor.instrument_app(app, tracer_provider=provider)


def instrument_httpx() -> None:
    """Attach OpenTelemetry outbound `httpx` instrumentation (idempotent)."""
    global _HTTPX_INSTRUMENTED
    if _HTTPX_INSTRUMENTED:
        return
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

    provider = _ACTIVE_RUNTIME.provider if _ACTIVE_RUNTIME is not None else None
    HTTPXClientInstrumentor().instrument(tracer_provider=provider)
    _HTTPX_INSTRUMENTED = True
