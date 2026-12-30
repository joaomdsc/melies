"""Structured JSON logging and OpenTelemetry distributed tracing for Melies."""

from melies.observability.logging import (
    bind_request_context,
    clear_request_context,
    configure_logging,
    get_logger,
)
from melies.observability.tracing import (
    TracingRuntime,
    configure_tracing,
    get_active_tracing_runtime,
    get_current_trace_ids,
    get_tracer,
    instrument_fastapi_app,
    instrument_httpx,
)

__all__ = [
    "TracingRuntime",
    "bind_request_context",
    "clear_request_context",
    "configure_logging",
    "configure_tracing",
    "get_active_tracing_runtime",
    "get_current_trace_ids",
    "get_logger",
    "get_tracer",
    "instrument_fastapi_app",
    "instrument_httpx",
]
