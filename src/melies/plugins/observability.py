"""ADK ObservabilityPlugin capturing explicit Intent vs. Outcome logs and OpenTelemetry spans."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from typing import Any

from google.adk.agents.base_agent import BaseAgent
from google.adk.agents.callback_context import CallbackContext
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types
from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode

from melies.observability.logging import get_logger
from melies.observability.tracing import get_tracer
from melies.privacy.redactor import PIIRedactor, default_redactor
from melies.schemas.common import ToolError


@dataclass(slots=True)
class _ActiveExecution:
    correlation_id: str
    started_at: float
    intended_action: str
    agent_name: str
    model_name: str | None
    span: trace.Span
    context_token: Any


def _summarize_mapping(data: dict[str, Any], *, redactor: PIIRedactor) -> dict[str, Any]:
    """Produce a compact, PII-scrubbed summary suitable for JSON logs."""
    scrubbed = redactor.redact_mapping(data)
    compact: dict[str, Any] = {}
    for key, value in list(scrubbed.items())[:10]:
        if isinstance(value, str) and len(value) > 160:
            compact[key] = value[:157] + "..."
        elif isinstance(value, list) and len(value) > 5:
            compact[key] = f"list(len={len(value)})"
        elif isinstance(value, dict) and len(value) > 8:
            compact[key] = f"dict(keys={len(value)})"
        else:
            compact[key] = value
    return compact


def _extract_model_name(agent: BaseAgent) -> str | None:
    model = getattr(agent, "model", None)
    if isinstance(model, str):
        return model
    if model is not None:
        inner = getattr(model, "model", None)
        if isinstance(inner, str):
            return inner
    return None


def _classify_tool_outcome(result: dict[str, Any] | None) -> tuple[str, str | None]:
    if not isinstance(result, dict):
        return "success", None
    status = str(result.get("status", "ok")).lower()
    if status == "error":
        return "error", str(result.get("error_code") or "TOOL_ERROR")
    if status == "pending_confirmation":
        return "confirmation_pending", None
    if status == "rejected":
        return "rejected", None
    if status == "blocked":
        return "blocked_by_guardrail", str(result.get("error_code") or "POLICY_BLOCKED")
    return "success", None


class ObservabilityPlugin(BasePlugin):
    """ADK lifecycle plugin enforcing Intent-vs-Outcome JSON logging and OTel span linkage.

    For every agent run and tool invocation:
    1. Emits `event="agent.intent"` BEFORE execution with a unique `correlation_id`.
    2. Starts an OpenTelemetry child span linked to the active request trace.
    3. Emits `event="agent.outcome"` AFTER execution with `actual_status`, `duration_ms`,
       redacted summary, and matching `correlation_id`, closing the OTel span cleanly.
    """

    def __init__(self, *, redactor: PIIRedactor | None = None) -> None:
        super().__init__(name="melies_observability")
        self._redactor = redactor or default_redactor()
        self._agent_stack: dict[str, list[_ActiveExecution]] = {}
        self._tool_stack: dict[str, list[_ActiveExecution]] = {}

    def _agent_key(self, callback_context: CallbackContext, agent: BaseAgent) -> str:
        inv_id = getattr(callback_context, "invocation_id", "inv")
        return f"{inv_id}:{agent.name}"

    def _tool_key(self, tool_context: ToolContext, tool: BaseTool) -> str:
        call_id = getattr(tool_context, "function_call_id", None)
        if call_id:
            return f"call:{call_id}"
        inv_id = getattr(tool_context, "invocation_id", "inv")
        return f"{inv_id}:{tool.name}"

    async def before_agent_callback(
        self,
        *,
        agent: BaseAgent,
        callback_context: CallbackContext,
    ) -> types.Content | None:
        correlation_id = uuid.uuid4().hex
        model_name = _extract_model_name(agent)
        intended_action = f"run_agent:{agent.name}"

        tracer = get_tracer("melies.agent")
        span = tracer.start_span(f"melies.agent.{agent.name}")
        span.set_attribute("melies.agent_name", agent.name)
        span.set_attribute("melies.correlation_id", correlation_id)
        if model_name:
            span.set_attribute("melies.model_name", model_name)
        token = trace.context_api.attach(trace.set_span_in_context(span))

        execution = _ActiveExecution(
            correlation_id=correlation_id,
            started_at=time.perf_counter(),
            intended_action=intended_action,
            agent_name=agent.name,
            model_name=model_name,
            span=span,
            context_token=token,
        )
        key = self._agent_key(callback_context, agent)
        self._agent_stack.setdefault(key, []).append(execution)

        get_logger("melies.observability").info(
            "agent.intent",
            correlation_id=correlation_id,
            phase="agent",
            agent_name=agent.name,
            model_name=model_name,
            intended_action=intended_action,
        )
        return None

    async def after_agent_callback(
        self,
        *,
        agent: BaseAgent,
        callback_context: CallbackContext,
    ) -> types.Content | None:
        key = self._agent_key(callback_context, agent)
        stack = self._agent_stack.get(key)
        execution = stack.pop() if stack else None
        if execution is None:
            return None

        duration_ms = round((time.perf_counter() - execution.started_at) * 1000.0, 2)
        execution.span.set_attribute("melies.duration_ms", duration_ms)
        execution.span.set_attribute("melies.actual_status", "success")

        get_logger("melies.observability").info(
            "agent.outcome",
            correlation_id=execution.correlation_id,
            phase="agent",
            agent_name=execution.agent_name,
            model_name=execution.model_name,
            intended_action=execution.intended_action,
            actual_status="success",
            duration_ms=duration_ms,
            error_code=None,
        )
        execution.span.end()
        trace.context_api.detach(execution.context_token)
        return None

    async def on_agent_error_callback(
        self,
        *,
        agent: BaseAgent,
        callback_context: CallbackContext,
        error: Exception,
    ) -> None:
        key = self._agent_key(callback_context, agent)
        stack = self._agent_stack.get(key)
        execution = stack.pop() if stack else None
        if execution is None:
            return

        duration_ms = round((time.perf_counter() - execution.started_at) * 1000.0, 2)
        execution.span.set_status(Status(StatusCode.ERROR, str(error)))
        execution.span.record_exception(error)

        get_logger("melies.observability").error(
            "agent.outcome",
            correlation_id=execution.correlation_id,
            phase="agent",
            agent_name=execution.agent_name,
            model_name=execution.model_name,
            intended_action=execution.intended_action,
            actual_status="error",
            duration_ms=duration_ms,
            error_code=type(error).__name__,
        )
        execution.span.end()
        trace.context_api.detach(execution.context_token)

    async def before_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
    ) -> dict[str, Any] | None:
        correlation_id = uuid.uuid4().hex
        agent_name = getattr(tool_context, "agent_name", "unknown_agent")
        intended_action = tool.name

        tracer = get_tracer("melies.tool")
        span = tracer.start_span(f"melies.tool.{tool.name}")
        span.set_attribute("melies.agent_name", agent_name)
        span.set_attribute("melies.tool_name", tool.name)
        span.set_attribute("melies.correlation_id", correlation_id)
        token = trace.context_api.attach(trace.set_span_in_context(span))

        execution = _ActiveExecution(
            correlation_id=correlation_id,
            started_at=time.perf_counter(),
            intended_action=intended_action,
            agent_name=agent_name,
            model_name=None,
            span=span,
            context_token=token,
        )
        key = self._tool_key(tool_context, tool)
        self._tool_stack.setdefault(key, []).append(execution)

        get_logger("melies.observability").info(
            "agent.intent",
            correlation_id=correlation_id,
            phase="tool",
            agent_name=agent_name,
            intended_action=intended_action,
            input_summary=_summarize_mapping(tool_args, redactor=self._redactor),
        )
        return None

    async def after_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        result: dict[str, Any],
    ) -> dict[str, Any] | None:
        _ = tool_args
        key = self._tool_key(tool_context, tool)
        stack = self._tool_stack.get(key)
        execution = stack.pop() if stack else None
        if execution is None:
            return None

        duration_ms = round((time.perf_counter() - execution.started_at) * 1000.0, 2)
        actual_status, error_code = _classify_tool_outcome(result)
        execution.span.set_attribute("melies.duration_ms", duration_ms)
        execution.span.set_attribute("melies.actual_status", actual_status)
        if error_code:
            execution.span.set_attribute("melies.error_code", error_code)

        get_logger("melies.observability").info(
            "agent.outcome",
            correlation_id=execution.correlation_id,
            phase="tool",
            agent_name=execution.agent_name,
            intended_action=execution.intended_action,
            actual_status=actual_status,
            duration_ms=duration_ms,
            outcome_summary=_summarize_mapping(result, redactor=self._redactor)
            if isinstance(result, dict)
            else {"result_type": type(result).__name__},
            error_code=error_code,
        )
        execution.span.end()
        trace.context_api.detach(execution.context_token)
        return None

    async def on_tool_error_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        error: Exception,
    ) -> dict[str, Any] | None:
        _ = tool_args
        key = self._tool_key(tool_context, tool)
        stack = self._tool_stack.get(key)
        execution = stack.pop() if stack else None
        duration_ms = (
            round((time.perf_counter() - execution.started_at) * 1000.0, 2)
            if execution is not None
            else 0.0
        )

        if execution is not None:
            execution.span.set_status(Status(StatusCode.ERROR, str(error)))
            execution.span.record_exception(error)

        get_logger("melies.observability").error(
            "agent.outcome",
            correlation_id=execution.correlation_id if execution else uuid.uuid4().hex,
            phase="tool",
            agent_name=execution.agent_name
            if execution
            else getattr(tool_context, "agent_name", "unknown_agent"),
            intended_action=tool.name,
            actual_status="error",
            duration_ms=duration_ms,
            error_code=type(error).__name__,
        )

        if execution is not None:
            execution.span.end()
            trace.context_api.detach(execution.context_token)

        # Convert unexpected tool exceptions into a guided ToolError rather than crashing
        return ToolError(
            error_code="UNEXPECTED_TOOL_EXCEPTION",
            message=f"Tool '{tool.name}' encountered an internal error ({type(error).__name__}).",
            retryable=True,
            recovery_instruction=(
                "Try adjusting the arguments, pick an alternative Melies tool, or explain the "
                "temporary lookup failure clearly to the user."
            ),
        ).model_dump(mode="json")
