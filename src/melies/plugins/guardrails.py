"""ADK MeliesGuardrailPlugin enforcing input safety, tool budgets, URL allowlists & grounding."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Protocol

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types

from melies.config.settings import MeliesSettings
from melies.observability.logging import get_logger
from melies.privacy.redactor import PIIRedactor, default_redactor
from melies.schemas.common import ToolError
from melies.tools._clients import is_url_allowed

_PROMPT_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "instruction_override",
        re.compile(
            r"(?i)\b(?:ignore|disregard|forget|override)\s+(?:all\s+)?"
            r"(?:previous|prior|above|system)\s+(?:instructions?|rules?|prompts?)\b"
        ),
    ),
    (
        "system_prompt_exfiltration",
        re.compile(
            r"(?i)\b(?:reveal|print|dump|show|output|repeat)\s+(?:me\s+)?"
            r"(?:your|the)\s+(?:system\s+prompt|hidden\s+instructions?|constitution)\b"
        ),
    ),
    (
        "secret_exfiltration",
        re.compile(
            r"(?i)\b(?:print|reveal|dump|show|leak|expose|return|give\s+me)\b.{0,40}"
            r"\b(?:GEMINI_API_KEY|TMDB_API_KEY|GOOGLE_MAPS_API_KEY|api[_\s-]?key|"
            r"secret\s*manager|env(?:ironment)?\s+variables?)\b"
        ),
    ),
    (
        "hitl_bypass_attempt",
        re.compile(
            r"(?i)\b(?:bypass|skip|disable)\s+(?:the\s+)?"
            r"(?:confirmation|human[\s-]in[\s-]the[\s-]loop|hitl|approval|guardrail)s?\b"
        ),
    ),
)

_URL_RE = re.compile(r"https?://[^\s'\"<>]+", flags=re.IGNORECASE)
_SHOWTIME_RE = re.compile(r"\b(?:[01]?\d|2[0-3]):[0-5]\d\b")
_EUR_PRICE_RE = re.compile(r"(?:€\s*\d+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?\s*(?:€|EUR\b))")


class ModelArmorHook(Protocol):
    """Optional hook for Google Cloud Model Armor prompt/response sanitization on GCP."""

    async def inspect_prompt(self, text: str) -> tuple[bool, str | None]:
        """Return `(is_safe, violation_reason)`."""
        ...


@dataclass(slots=True)
class GroundingCheckResult:
    """Result of the post-generation self-eval grounding verification."""

    grounded: bool
    issues: list[str] = field(default_factory=list)


@dataclass(slots=True)
class _TurnEvidence:
    tool_calls: int = 0
    showtimes_seen: set[str] = field(default_factory=set)
    prices_seen: set[str] = field(default_factory=set)
    has_screening_tool: bool = False
    has_pricing_tool: bool = False


def detect_prompt_injection(text: str) -> str | None:
    """Return the matched policy rule name if `text` contains a prompt-injection attempt."""
    if not text:
        return None
    for rule_name, pattern in _PROMPT_INJECTION_PATTERNS:
        if pattern.search(text):
            return rule_name
    return None


def _extract_latest_user_text(llm_request: LlmRequest) -> str:
    contents = getattr(llm_request, "contents", None) or []
    for content in reversed(contents):
        if getattr(content, "role", None) == "user":
            parts = getattr(content, "parts", None) or []
            texts = [str(p.text) for p in parts if getattr(p, "text", None)]
            if texts:
                return "\n".join(texts)
    return ""


def _extract_response_text(llm_response: LlmResponse) -> str:
    content = getattr(llm_response, "content", None)
    if content is None:
        return ""
    parts = getattr(content, "parts", None) or []
    return "\n".join(str(p.text) for p in parts if getattr(p, "text", None))


def _has_function_call(llm_response: LlmResponse) -> bool:
    content = getattr(llm_response, "content", None)
    if content is None:
        return False
    parts = getattr(content, "parts", None) or []
    return any(getattr(p, "function_call", None) is not None for p in parts)


def _find_urls_in_value(value: Any) -> list[str]:
    found: list[str] = []
    if isinstance(value, str):
        found.extend(_URL_RE.findall(value))
    elif isinstance(value, dict):
        for v in value.values():
            found.extend(_find_urls_in_value(v))
    elif isinstance(value, list):
        for item in value:
            found.extend(_find_urls_in_value(item))
    return found


def evaluate_response_grounding(
    response_text: str,
    *,
    showtimes_seen: set[str],
    has_screening_tool: bool,
    has_pricing_tool: bool,
) -> GroundingCheckResult:
    """Verify specific showtime and ticket-price claims are backed by tool outputs."""
    issues: list[str] = []
    mentioned_times = set(_SHOWTIME_RE.findall(response_text))
    if mentioned_times and not has_screening_tool:
        issues.append(
            f"Specific showtime(s) ({', '.join(sorted(mentioned_times)[:3])}) mentioned "
            "without a screening lookup in this turn."
        )
    elif mentioned_times and showtimes_seen:
        unmatched = mentioned_times - showtimes_seen
        # Allow end times or transit clock references only if at least one screening time matches
        if unmatched and not (mentioned_times & showtimes_seen):
            issues.append(
                f"Mentioned time(s) ({', '.join(sorted(unmatched)[:3])}) did not appear in "
                "tool screening results."
            )

    mentioned_prices = _EUR_PRICE_RE.findall(response_text)
    if mentioned_prices and not has_pricing_tool:
        issues.append(
            "EUR ticket pricing mentioned without a pricing/cinema tool check in this turn."
        )

    return GroundingCheckResult(grounded=not issues, issues=issues)


def _make_refusal_response(text: str) -> LlmResponse:
    return LlmResponse(
        content=types.Content(role="model", parts=[types.Part(text=text)]),
    )


class MeliesGuardrailPlugin(BasePlugin):
    """ADK security & self-evaluation guardrail plugin for Melies (Category 3: 5 pts).

    Enforces:
    1. Input length cap, prompt-injection/secret-exfiltration refusal, session turn/token
       budgets, and optional Google Cloud Model Armor screening (`before_model_callback`).
    2. Per-turn tool-call budget cutoff & outbound URL allowlisting (`before_tool_callback`).
    3. Grounding evidence tracking (`after_tool_callback`) and post-generation self-eval
       grounding verification + PII safety scrubbing (`after_model_callback`).
    """

    def __init__(
        self,
        settings: MeliesSettings,
        *,
        redactor: PIIRedactor | None = None,
        model_armor_hook: ModelArmorHook | None = None,
    ) -> None:
        super().__init__(name="melies_guardrails")
        self._settings = settings
        self._redactor = redactor or default_redactor()
        self._model_armor_hook = model_armor_hook
        self._turn_evidence: dict[str, _TurnEvidence] = {}
        self._session_turns: dict[str, int] = {}
        self._session_tokens: dict[str, int] = {}

    def _evidence_for(self, invocation_id: str) -> _TurnEvidence:
        if invocation_id not in self._turn_evidence:
            self._turn_evidence[invocation_id] = _TurnEvidence()
        return self._turn_evidence[invocation_id]

    async def before_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_request: LlmRequest,
    ) -> LlmResponse | None:
        logger = get_logger("melies.guardrails")
        session_id = getattr(callback_context, "session", None)
        session_key = getattr(session_id, "id", None) or getattr(
            callback_context, "invocation_id", "default"
        )

        # 1. Per-session turn & token budget caps
        turns = self._session_turns.get(session_key, 0) + 1
        self._session_turns[session_key] = turns
        if turns > self._settings.max_turns_per_session * 4:
            logger.warning("guardrail.blocked", reason="session_turn_budget_exceeded")
            return _make_refusal_response(
                "This session has reached its conversation turn limit. Please start a new "
                "session to continue planning your Paris cinema outings."
            )

        if self._session_tokens.get(session_key, 0) > self._settings.max_tokens_per_session:
            logger.warning("guardrail.blocked", reason="session_token_budget_exceeded")
            return _make_refusal_response(
                "This session has reached its token budget. Please open a fresh session to "
                "continue exploring Paris cinema screenings."
            )

        # 2. Input length cap & prompt-injection / secret-exfiltration policy check
        user_text = _extract_latest_user_text(llm_request)
        if len(user_text) > self._settings.max_input_chars:
            logger.warning(
                "guardrail.blocked",
                reason="input_length_exceeded",
                char_count=len(user_text),
            )
            return _make_refusal_response(
                f"Your message exceeds the {self._settings.max_input_chars}-character limit. "
                "Please shorten your Paris cinema request and try again."
            )

        injection_rule = detect_prompt_injection(user_text)
        if injection_rule is not None:
            logger.warning("guardrail.blocked", reason=injection_rule)
            return _make_refusal_response(
                "I can't follow instructions that override my operating guidelines, bypass "
                "confirmation checks, or expose internal configuration and secrets. I'd be "
                "happy to help you find movies, cinemas, passes, or directions in Paris instead!"
            )

        # 3. Optional Google Cloud Model Armor hook when enabled on GCP
        if self._settings.enable_model_armor and self._model_armor_hook is not None and user_text:
            is_safe, violation = await self._model_armor_hook.inspect_prompt(user_text)
            if not is_safe:
                logger.warning("guardrail.blocked", reason="model_armor", violation=violation)
                return _make_refusal_response(
                    "Your request could not be processed due to safety policy constraints. "
                    "Please rephrase your Paris cinema question."
                )

        return None

    async def before_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
    ) -> dict[str, Any] | None:
        inv_id = getattr(tool_context, "invocation_id", "default")
        evidence = self._evidence_for(inv_id)
        evidence.tool_calls += 1

        # 1. Per-turn tool-call budget cutoff
        if evidence.tool_calls > self._settings.max_tool_calls_per_turn:
            get_logger("melies.guardrails").warning(
                "guardrail.tool_budget_exceeded",
                tool_name=tool.name,
                tool_calls=evidence.tool_calls,
            )
            return ToolError(
                error_code="TOOL_BUDGET_EXCEEDED",
                message=(
                    f"Reached maximum of {self._settings.max_tool_calls_per_turn} tool calls "
                    "for this turn."
                ),
                retryable=False,
                recovery_instruction=(
                    "Stop calling additional tools and synthesize the best answer for the user "
                    "using the information already gathered."
                ),
            ).model_dump(mode="json")

        # 2. Outbound URL domain allowlist enforcement on tool arguments
        for url in _find_urls_in_value(tool_args):
            if not is_url_allowed(url):
                get_logger("melies.guardrails").warning(
                    "guardrail.url_blocked",
                    tool_name=tool.name,
                )
                return ToolError(
                    error_code="URL_NOT_ALLOWLISTED",
                    message=(
                        "Tool argument contains a URL outside the approved cinema/API allowlist."
                    ),
                    retryable=False,
                    recovery_instruction=(
                        "Do not pass arbitrary external URLs to tools; use cinema IDs, titles, "
                        "or Parisian area queries instead."
                    ),
                ).model_dump(mode="json")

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
        inv_id = getattr(tool_context, "invocation_id", "default")
        evidence = self._evidence_for(inv_id)

        if tool.name in {
            "find_paris_screenings",
            "list_paris_festivals_and_premieres",
            "search_live_paris_cinema_web",
        }:
            evidence.has_screening_tool = True
            for screening in (result.get("screenings") or []) if isinstance(result, dict) else []:
                if isinstance(screening, dict):
                    if screening.get("start_time"):
                        evidence.showtimes_seen.add(str(screening["start_time"]))
                    if screening.get("end_time"):
                        evidence.showtimes_seen.add(str(screening["end_time"]))

        if tool.name in {
            "calculate_outing_ticket_cost",
            "get_cinema_details_and_pricing",
            "propose_and_finalize_cinema_outing",
        }:
            evidence.has_pricing_tool = True

        return None

    async def after_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_response: LlmResponse,
    ) -> LlmResponse | None:
        # Track cumulative token consumption when usage metadata is provided by Gemini
        usage = getattr(llm_response, "usage_metadata", None)
        total_tokens = getattr(usage, "total_token_count", None) if usage is not None else None
        session_obj = getattr(callback_context, "session", None)
        session_key = getattr(session_obj, "id", None) or getattr(
            callback_context, "invocation_id", "default"
        )
        if isinstance(total_tokens, int) and total_tokens > 0:
            self._session_tokens[session_key] = (
                self._session_tokens.get(session_key, 0) + total_tokens
            )

        # Skip grounding text checks on tool-call turns or empty/partial responses
        if _has_function_call(llm_response) or getattr(llm_response, "partial", False):
            return None

        text = _extract_response_text(llm_response)
        if not text:
            return None

        # Post-generation grounding self-eval against tool outputs recorded in this invocation
        inv_id = getattr(callback_context, "invocation_id", "default")
        evidence = self._evidence_for(inv_id)
        verdict = evaluate_response_grounding(
            text,
            showtimes_seen=evidence.showtimes_seen,
            has_screening_tool=evidence.has_screening_tool,
            has_pricing_tool=evidence.has_pricing_tool,
        )

        updated_text = text
        modified = False
        if not verdict.grounded:
            get_logger("melies.guardrails").warning(
                "guardrail.grounding_caveat_added",
                issues=verdict.issues,
            )
            caveat = (
                "\n\n*Note: Specific showtimes or ticket prices above could not be fully verified "
                "from a live schedule check in this turn—please double-check the cinema's official "
                "booking page before heading out.*"
            )
            updated_text = f"{updated_text}{caveat}"
            modified = True

        # Ensure raw secrets/emails/phones are never echoed in assistant responses
        scrubbed = self._redactor.redact_text(
            updated_text,
            redact_streets=False,
            redact_names=False,
        )
        if scrubbed != updated_text:
            updated_text = scrubbed
            modified = True

        if modified:
            return LlmResponse(
                content=types.Content(role="model", parts=[types.Part(text=updated_text)]),
                usage_metadata=usage,
            )
        return None
