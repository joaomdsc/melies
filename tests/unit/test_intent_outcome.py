"""Unit tests verifying Intent vs. Outcome JSON log capture and linked OTel spans."""

from __future__ import annotations

import io
import json
from dataclasses import dataclass
from typing import cast

from google.adk.agents.base_agent import BaseAgent
from google.adk.agents.callback_context import CallbackContext
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext

from melies.config.settings import MeliesSettings
from melies.observability.logging import configure_logging
from melies.observability.tracing import configure_tracing
from melies.plugins.observability import ObservabilityPlugin
from melies.privacy.redactor import REDACTED_EMAIL


@dataclass
class _FakeAgent:
    name: str
    model: str = "gemini-2.5-flash"


@dataclass
class _FakeCallbackContext:
    invocation_id: str = "inv-obs-1"


@dataclass
class _FakeTool:
    name: str


@dataclass
class _FakeToolContext:
    invocation_id: str = "inv-obs-1"
    agent_name: str = "paris_scene_agent"
    function_call_id: str = "call-1"


async def test_observability_plugin_captures_paired_intent_outcome_and_linked_spans(
    fixture_settings: MeliesSettings,
) -> None:
    buffer = io.StringIO()
    tracing = configure_tracing(fixture_settings)
    configure_logging(fixture_settings, stream=buffer)

    plugin = ObservabilityPlugin()
    agent = cast(BaseAgent, _FakeAgent(name="paris_scene_agent"))
    cb_ctx = cast(CallbackContext, _FakeCallbackContext())

    # 1. Start agent -> invoke successful tool -> invoke HITL pending tool -> invoke erroring tool
    await plugin.before_agent_callback(agent=agent, callback_context=cb_ctx)

    # Tool 1: success (with PII in args that must be redacted in intent log)
    t1 = cast(BaseTool, _FakeTool(name="find_paris_screenings"))
    t1_ctx = cast(ToolContext, _FakeToolContext(function_call_id="call-1"))
    await plugin.before_tool_callback(
        tool=t1,
        tool_args={"director": "Agnès Varda", "note": "send to camille@paris.fr"},
        tool_context=t1_ctx,
    )
    await plugin.after_tool_callback(
        tool=t1,
        tool_args={},
        tool_context=t1_ctx,
        result={"status": "ok", "total_matches": 2},
    )

    # Tool 2: HITL confirmation_pending
    t2 = cast(BaseTool, _FakeTool(name="propose_and_finalize_cinema_outing"))
    t2_ctx = cast(ToolContext, _FakeToolContext(function_call_id="call-2"))
    await plugin.before_tool_callback(
        tool=t2, tool_args={"origin_area": "Odéon"}, tool_context=t2_ctx
    )
    await plugin.after_tool_callback(
        tool=t2,
        tool_args={},
        tool_context=t2_ctx,
        result={"status": "pending_confirmation"},
    )

    # Tool 3: unexpected exception turned into guided ToolError
    t3 = cast(BaseTool, _FakeTool(name="calculate_route_to_cinema"))
    t3_ctx = cast(ToolContext, _FakeToolContext(function_call_id="call-3"))
    await plugin.before_tool_callback(
        tool=t3, tool_args={"cinema_id": "le-champo"}, tool_context=t3_ctx
    )
    recovered = await plugin.on_tool_error_callback(
        tool=t3,
        tool_args={},
        tool_context=t3_ctx,
        error=RuntimeError("simulated socket failure"),
    )
    assert recovered is not None
    assert recovered["status"] == "error"
    assert recovered["error_code"] == "UNEXPECTED_TOOL_EXCEPTION"
    assert recovered["recovery_instruction"]

    await plugin.after_agent_callback(agent=agent, callback_context=cb_ctx)

    # Verify structured JSON logs contain paired intent & outcome records
    records = [json.loads(line) for line in buffer.getvalue().splitlines() if line.strip()]
    intents = [r for r in records if r["event"] == "agent.intent"]
    outcomes = [r for r in records if r["event"] == "agent.outcome"]
    assert len(intents) == 4  # 1 agent + 3 tools
    assert len(outcomes) == 4

    # Every intent correlation_id has a matching outcome correlation_id
    intent_by_corr = {r["correlation_id"]: r for r in intents}
    outcome_by_corr = {r["correlation_id"]: r for r in outcomes}
    assert set(intent_by_corr.keys()) == set(outcome_by_corr.keys())

    # PII redacted from tool intent log
    t1_intent = next(r for r in intents if r["intended_action"] == "find_paris_screenings")
    assert "camille@paris.fr" not in json.dumps(t1_intent)
    assert REDACTED_EMAIL in t1_intent["input_summary"]["note"]

    # Outcomes record exact actual_status values
    status_by_action = {r["intended_action"]: r["actual_status"] for r in outcomes}
    assert status_by_action["run_agent:paris_scene_agent"] == "success"
    assert status_by_action["find_paris_screenings"] == "success"
    assert status_by_action["propose_and_finalize_cinema_outing"] == "confirmation_pending"
    assert status_by_action["calculate_route_to_cinema"] == "error"

    # OpenTelemetry spans linked under shared trace_id (agent parent -> tool children)
    assert tracing.memory_exporter is not None
    spans = tracing.memory_exporter.get_finished_spans()
    assert len(spans) == 4
    by_name = {s.name: s for s in spans}
    agent_span = by_name["melies.agent.paris_scene_agent"]
    for tool_span_name in (
        "melies.tool.find_paris_screenings",
        "melies.tool.propose_and_finalize_cinema_outing",
        "melies.tool.calculate_route_to_cinema",
    ):
        child = by_name[tool_span_name]
        assert child.parent is not None
        assert child.parent.span_id == agent_span.context.span_id
        assert child.context.trace_id == agent_span.context.trace_id

    tracing.shutdown()
