"""Unit tests for OpenTelemetry distributed tracing setup and span linkage."""

from __future__ import annotations

from melies.config.settings import MeliesSettings, OtelExporterType
from melies.observability.tracing import (
    configure_tracing,
    get_active_tracing_runtime,
    get_current_trace_ids,
    get_tracer,
)


def test_memory_exporter_links_parent_and_child_spans(
    fixture_settings: MeliesSettings,
) -> None:
    runtime = configure_tracing(fixture_settings)
    assert get_active_tracing_runtime() is runtime
    assert runtime.memory_exporter is not None

    # No active span initially
    assert get_current_trace_ids() == (None, None)

    tracer = get_tracer("melies.orchestrator")
    with tracer.start_as_current_span("melies.request") as parent_span:
        parent_trace_id, parent_span_id = get_current_trace_ids()
        assert parent_trace_id is not None
        assert parent_span_id is not None
        parent_span.set_attribute("melies.session_id", "sess-001")

        with tracer.start_as_current_span("melies.tool.find_paris_screenings") as child_span:
            child_trace_id, child_span_id = get_current_trace_ids()
            assert child_trace_id == parent_trace_id
            assert child_span_id != parent_span_id
            child_span.set_attribute("melies.tool", "find_paris_screenings")

    spans = runtime.memory_exporter.get_finished_spans()
    assert len(spans) == 2

    by_name = {span.name: span for span in spans}
    parent = by_name["melies.request"]
    child = by_name["melies.tool.find_paris_screenings"]

    assert child.parent is not None
    assert child.parent.span_id == parent.context.span_id
    assert child.context.trace_id == parent.context.trace_id
    assert parent.resource.attributes["service.name"] == "melies"
    assert parent.resource.attributes["deployment.environment"] == "test"

    runtime.shutdown()


def test_none_exporter_still_generates_valid_trace_context() -> None:
    settings = MeliesSettings(
        _env_file=None,  # type: ignore[call-arg]
        MELIES_OTEL_EXPORTER=OtelExporterType.NONE,
    )
    runtime = configure_tracing(settings)
    assert runtime.memory_exporter is None

    tracer = runtime.get_tracer("melies.noop")
    with tracer.start_as_current_span("melies.ping"):
        trace_id, span_id = get_current_trace_ids()
        assert trace_id is not None and len(trace_id) == 32
        assert span_id is not None and len(span_id) == 16

    runtime.shutdown()
