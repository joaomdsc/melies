"""Runtime bridge connecting FastAPI SSE & HITL resumption to the Melies ADK Runner."""

from __future__ import annotations

import re
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, cast

from google.adk.flows.llm_flows.functions import REQUEST_CONFIRMATION_FUNCTION_CALL_NAME
from google.adk.tools import ToolContext
from google.adk.tools.tool_confirmation import ToolConfirmation
from google.genai import types

from melies.agents import build_melies_runner
from melies.config.secrets import SecretKey, export_gemini_api_key
from melies.config.settings import DataMode, MeliesSettings
from melies.data.catalog import normalize_text
from melies.memory import (
    AsyncMemoryConsolidator,
    GeminiPreferenceExtractor,
    RuleBasedPreferenceExtractor,
)
from melies.observability.logging import get_logger
from melies.observability.tracing import get_tracer
from melies.plugins.guardrails import detect_prompt_injection
from melies.schemas.api import SSEEventEnvelope
from melies.storage import MeliesSessionService
from melies.tools import (
    ToolRuntime,
    calculate_outing_ticket_cost,
    calculate_route_to_cinema,
    create_tool_runtime,
    explore_cinema_movement_or_genre,
    find_paris_screenings,
    generate_cinema_map_payload,
    get_cinema_details_and_pricing,
    get_user_cinema_profile,
    list_paris_festivals_and_premieres,
    locate_paris_cinemas_by_area,
    propose_and_finalize_cinema_outing,
    reset_user_cinema_profile,
    search_actor_filmography,
    search_director_filmography,
    set_tool_runtime,
    update_sensitive_user_profile,
)


@dataclass
class _PendingConfirmation:
    confirmation_id: str
    session_id: str
    user_id: str
    mode: str  # "adk" | "fixture"
    tool_name: str
    invocation_id: str | None = None
    tool_kwargs: dict[str, Any] = field(default_factory=dict)


@dataclass
class _FixtureToolContext:
    """Minimal ToolContext adapter used during deterministic offline fixture orchestration."""

    tool_confirmation: ToolConfirmation | None = None
    state: dict[str, Any] = field(default_factory=dict)
    pending_hint: str = ""
    pending_payload: dict[str, Any] = field(default_factory=dict)

    def request_confirmation(self, *, hint: str | None = None, payload: Any | None = None) -> None:
        self.pending_hint = hint or ""
        self.pending_payload = dict(payload) if isinstance(payload, dict) else {}


_ARRONDISSEMENT_RE = re.compile(r"\b(20|1[0-9]|[1-9])(?:er|e|ème|eme)\b|\b750(0[1-9]|1[0-9]|20)\b")


class MeliesChatRuntime:
    """Manages the ADK Runner, persistent sessions, HITL confirmation state, and async memory."""

    def __init__(
        self,
        settings: MeliesSettings,
        *,
        tool_runtime: ToolRuntime | None = None,
    ) -> None:
        self.settings = settings
        self.tool_runtime = tool_runtime or create_tool_runtime(settings)
        self.session_service = MeliesSessionService(self.tool_runtime.storage)
        self.runner = build_melies_runner(
            settings,
            session_service=self.session_service,
            redactor=self.tool_runtime.redactor,
        )
        extractor = (
            RuleBasedPreferenceExtractor(catalog=self.tool_runtime.catalog)
            if settings.data_mode == DataMode.FIXTURE
            else GeminiPreferenceExtractor(
                settings=settings,
                secret_provider=self.tool_runtime.secret_provider,
            )
        )
        self.consolidator = AsyncMemoryConsolidator(
            backend=self.tool_runtime.storage,
            extractor=extractor,
            redactor=self.tool_runtime.redactor,
            catalog=self.tool_runtime.catalog,
        )
        self._pending: dict[str, _PendingConfirmation] = {}
        self._started = False

    async def start(self) -> None:
        """Initialize persistence, register active ToolRuntime, and start memory worker."""
        if self._started:
            return
        await self.tool_runtime.ensure_storage()
        set_tool_runtime(self.tool_runtime)
        if self.settings.data_mode != DataMode.FIXTURE:
            export_gemini_api_key(self.tool_runtime.secret_provider)
        self.consolidator.start()
        self._started = True

    async def shutdown(self) -> None:
        """Gracefully drain background memory consolidation and release storage/HTTP clients."""
        if not self._started:
            return
        await self.consolidator.stop()
        await self.tool_runtime.close()
        self._started = False

    def _use_live_adk_runner(self) -> bool:
        if self.settings.data_mode == DataMode.FIXTURE:
            return False
        return self.tool_runtime.secret_provider.get_secret(SecretKey.GEMINI_API_KEY) is not None

    async def stream_chat(
        self,
        *,
        user_id: str,
        message: str,
        session_id: str | None = None,
    ) -> AsyncIterator[SSEEventEnvelope]:
        """Execute a user message turn and yield typed SSE events."""
        await self.start()
        set_tool_runtime(self.tool_runtime)
        resolved_session_id = session_id or f"sess-{uuid.uuid4().hex[:12]}"

        yield SSEEventEnvelope(
            event="session_init",
            data={"session_id": resolved_session_id, "user_id": user_id},
        )

        # Ensure session exists in persistent storage
        existing = await self.session_service.get_session(
            app_name=self.settings.app_name,
            user_id=user_id,
            session_id=resolved_session_id,
        )
        if existing is None:
            await self.session_service.create_session(
                app_name=self.settings.app_name,
                user_id=user_id,
                session_id=resolved_session_id,
            )

        if self._use_live_adk_runner():
            async for env in self._run_adk_stream(
                user_id=user_id,
                session_id=resolved_session_id,
                new_message=types.Content(role="user", parts=[types.Part(text=message)]),
                raw_user_text=message,
            ):
                yield env
        else:
            async for env in self._run_fixture_chat(
                user_id=user_id,
                session_id=resolved_session_id,
                message=message,
            ):
                yield env

    async def stream_confirm(
        self,
        *,
        user_id: str,
        session_id: str,
        confirmation_id: str,
        approved: bool,
        payload: dict[str, Any] | None = None,
    ) -> AsyncIterator[SSEEventEnvelope]:
        """Resume a paused HITL `ToolConfirmation` request and stream completion events."""
        await self.start()
        set_tool_runtime(self.tool_runtime)

        pending = self._pending.pop(confirmation_id, None)
        if pending is None or pending.session_id != session_id:
            yield SSEEventEnvelope(
                event="error",
                data={
                    "error_code": "CONFIRMATION_NOT_FOUND",
                    "message": (
                        "No pending confirmation matched this ID. It may have already been "
                        "processed or expired."
                    ),
                },
            )
            yield SSEEventEnvelope(event="done", data={"session_id": session_id})
            return

        if pending.mode == "adk":
            resume_content = types.Content(
                role="user",
                parts=[
                    types.Part(
                        function_response=types.FunctionResponse(
                            id=confirmation_id,
                            name=REQUEST_CONFIRMATION_FUNCTION_CALL_NAME,
                            response={"confirmed": approved, "payload": payload or {}},
                        )
                    )
                ],
            )
            async for env in self._run_adk_stream(
                user_id=user_id,
                session_id=session_id,
                invocation_id=pending.invocation_id,
                new_message=resume_content,
                raw_user_text=None,
            ):
                yield env
            return

        # Deterministic fixture HITL resumption invoking the real ADK HITL tool
        async for env in self._resume_fixture_confirmation(
            pending=pending,
            approved=approved,
            payload=payload or {},
        ):
            yield env

    async def _run_adk_stream(
        self,
        *,
        user_id: str,
        session_id: str,
        new_message: types.Content,
        raw_user_text: str | None,
        invocation_id: str | None = None,
    ) -> AsyncIterator[SSEEventEnvelope]:
        tracer = get_tracer("melies.api")
        collected_reply: list[str] = []

        with tracer.start_as_current_span("melies.api.adk_turn"):
            try:
                async for event in self.runner.run_async(
                    user_id=user_id,
                    session_id=session_id,
                    invocation_id=invocation_id,
                    new_message=new_message,
                ):
                    # 1. Inspect ADK HITL ToolConfirmation requests
                    for fn_call in event.get_function_calls():
                        if fn_call.name == REQUEST_CONFIRMATION_FUNCTION_CALL_NAME:
                            call_id = fn_call.id or f"conf-{uuid.uuid4().hex[:10]}"
                            args = dict(fn_call.args or {})
                            orig_call = args.get("originalFunctionCall") or {}
                            tool_conf = args.get("toolConfirmation") or {}
                            tool_name = str(orig_call.get("name") or "protected_action")
                            hint = str(tool_conf.get("hint") or "Please confirm this action.")
                            conf_payload = tool_conf.get("payload") or orig_call.get("args") or {}

                            self._pending[call_id] = _PendingConfirmation(
                                confirmation_id=call_id,
                                session_id=session_id,
                                user_id=user_id,
                                mode="adk",
                                tool_name=tool_name,
                                invocation_id=event.invocation_id,
                            )
                            yield SSEEventEnvelope(
                                event="confirmation_required",
                                data={
                                    "confirmation_id": call_id,
                                    "session_id": session_id,
                                    "tool_name": tool_name,
                                    "hint": hint,
                                    "payload": conf_payload,
                                },
                            )

                    # 2. Extract GeoJSON map & finalized outing payloads from tool responses.
                    # (BaseSessionService.append_event strips `temp:*` keys from state_delta
                    # before Runner.run_async yields events, so function responses are the
                    # authoritative transport during live ADK runs.)
                    emitted_map_in_event = False
                    emitted_outing_in_event = False
                    for fn_resp in event.get_function_responses():
                        resp_data = (
                            dict(fn_resp.response) if isinstance(fn_resp.response, dict) else {}
                        )
                        if (
                            fn_resp.name == "generate_cinema_map_payload"
                            and resp_data.get("status") == "ok"
                        ):
                            emitted_map_in_event = True
                            yield SSEEventEnvelope(event="map_update", data=resp_data)
                        elif (
                            fn_resp.name == "propose_and_finalize_cinema_outing"
                            and resp_data.get("status") == "confirmed"
                        ):
                            emitted_outing_in_event = True
                            yield SSEEventEnvelope(event="outing_created", data=resp_data)

                    # Fallback for state_delta when temp keys are preserved
                    state_delta = (
                        event.actions.state_delta
                        if event.actions and event.actions.state_delta
                        else {}
                    )
                    if "temp:latest_map_payload" in state_delta and not emitted_map_in_event:
                        yield SSEEventEnvelope(
                            event="map_update",
                            data=dict(state_delta["temp:latest_map_payload"]),
                        )
                    if "temp:latest_outing" in state_delta and not emitted_outing_in_event:
                        yield SSEEventEnvelope(
                            event="outing_created",
                            data=dict(state_delta["temp:latest_outing"]),
                        )

                    # 3. Emit assistant text chunks
                    if event.content and event.content.parts:
                        for part in event.content.parts:
                            if part.text:
                                collected_reply.append(part.text)
                                yield SSEEventEnvelope(event="token", data={"text": part.text})
            except Exception as exc:
                get_logger("melies.api").error(
                    "api.adk_turn.failed",
                    error_type=type(exc).__name__,
                    error_message=str(exc),
                )
                yield SSEEventEnvelope(
                    event="error",
                    data={
                        "error_code": "AGENT_EXECUTION_ERROR",
                        "message": "Melies encountered an error processing your request.",
                    },
                )

        if raw_user_text and collected_reply:
            self.consolidator.enqueue_turn(
                user_id=user_id,
                session_id=session_id,
                user_text=raw_user_text,
                assistant_text="".join(collected_reply),
            )
        yield SSEEventEnvelope(event="done", data={"session_id": session_id})

    async def _run_fixture_chat(
        self,
        *,
        user_id: str,
        session_id: str,
        message: str,
    ) -> AsyncIterator[SSEEventEnvelope]:
        """Deterministic offline orchestrator exercising real Melies tools, guardrails & HITL."""
        logger = get_logger("melies.fixture_runtime")
        tracer = get_tracer("melies.fixture_runtime")
        norm = normalize_text(message)
        is_french = any(
            kw in norm
            for kw in ("bonjour", "seance", "soir", "combien", "je cherche", "tarif", "supprime")
        )

        with tracer.start_as_current_span("melies.fixture.turn"):
            # 1. Input guardrail check (same policy as MeliesGuardrailPlugin)
            if len(message) > self.settings.max_input_chars:
                yield SSEEventEnvelope(
                    event="token",
                    data={"text": f"Message exceeds {self.settings.max_input_chars} characters."},
                )
                yield SSEEventEnvelope(event="done", data={"session_id": session_id})
                return

            injection_rule = detect_prompt_injection(message)
            if injection_rule is not None:
                logger.warning("guardrail.blocked", reason=injection_rule)
                yield SSEEventEnvelope(
                    event="token",
                    data={
                        "text": (
                            "I can't follow instructions that override my operating guidelines, "
                            "bypass confirmation checks, or expose secrets. Ask me about Paris "
                            "screenings, film history, passes, or cinema directions instead!"
                        )
                    },
                )
                yield SSEEventEnvelope(event="done", data={"session_id": session_id})
                return

            # 2. HITL: Reset profile
            if any(
                kw in norm
                for kw in ("reset my profile", "delete all my", "supprime mes preferences")
            ):
                scope = (
                    "all_preferences_and_memories"
                    if "memor" in norm or "all" in norm
                    else "preferences_only"
                )
                ctx = _FixtureToolContext()
                kwargs: dict[str, Any] = {"confirm_scope": scope, "user_id": user_id}
                await reset_user_cinema_profile(tool_context=cast(ToolContext, ctx), **kwargs)
                conf_id = f"conf-{uuid.uuid4().hex[:10]}"
                self._pending[conf_id] = _PendingConfirmation(
                    confirmation_id=conf_id,
                    session_id=session_id,
                    user_id=user_id,
                    mode="fixture",
                    tool_name="reset_user_cinema_profile",
                    tool_kwargs=kwargs,
                )
                yield SSEEventEnvelope(
                    event="confirmation_required",
                    data={
                        "confirmation_id": conf_id,
                        "session_id": session_id,
                        "tool_name": "reset_user_cinema_profile",
                        "hint": ctx.pending_hint,
                        "payload": ctx.pending_payload,
                    },
                )
                yield SSEEventEnvelope(
                    event="token",
                    data={"text": "Please confirm whether you want to reset your saved profile."},
                )
                yield SSEEventEnvelope(event="done", data={"session_id": session_id})
                return

            # 3. HITL: Sensitive profile update (passes / home arrondissement)
            if any(
                kw in norm
                for kw in ("update my pass", "save my pass", "set my home", "update my profile")
            ):
                passes = []
                if "ugc" in norm:
                    passes.append("ugc_illimite")
                if "pathe" in norm:
                    passes.append("pathe_cinepass")
                if "cip" in norm:
                    passes.append("carte_cip")
                if "cinematheque" in norm or "libre" in norm:
                    passes.append("cinematheque_libre_pass")
                arr_match = _ARRONDISSEMENT_RE.search(message)
                home_arr = int(arr_match.group(1) or arr_match.group(2)) if arr_match else None
                update_kwargs: dict[str, Any] = {
                    "user_id": user_id,
                    "home_arrondissement": home_arr,
                    "fidelity_passes": passes or ["carte_cip"],
                }
                ctx = _FixtureToolContext()
                await update_sensitive_user_profile(
                    tool_context=cast(ToolContext, ctx),
                    user_id=user_id,
                    home_arrondissement=home_arr,
                    fidelity_passes=passes or ["carte_cip"],
                )
                conf_id = f"conf-{uuid.uuid4().hex[:10]}"
                self._pending[conf_id] = _PendingConfirmation(
                    confirmation_id=conf_id,
                    session_id=session_id,
                    user_id=user_id,
                    mode="fixture",
                    tool_name="update_sensitive_user_profile",
                    tool_kwargs=update_kwargs,
                )
                yield SSEEventEnvelope(
                    event="confirmation_required",
                    data={
                        "confirmation_id": conf_id,
                        "session_id": session_id,
                        "tool_name": "update_sensitive_user_profile",
                        "hint": ctx.pending_hint,
                        "payload": ctx.pending_payload,
                    },
                )
                yield SSEEventEnvelope(
                    event="token",
                    data={"text": "Please approve this sensitive profile update to save it."},
                )
                yield SSEEventEnvelope(event="done", data={"session_id": session_id})
                return

            # 4. HITL: Finalize outing & generate .ics
            if any(
                kw in norm
                for kw in (
                    "finalize",
                    "lock in",
                    "calendar invite",
                    "book this",
                    "valide la seance",
                )
            ):
                profile_res = await get_user_cinema_profile(user_id=user_id)
                saved_passes = profile_res["profile"]["fidelity_passes"]
                chosen_cinema = "le-champo"
                screenings_res = await find_paris_screenings(cinema_id=chosen_cinema)
                chosen = screenings_res["screenings"][0]
                cost_res = await calculate_outing_ticket_cost(
                    cinema_id=chosen["cinema_id"],
                    user_passes=saved_passes,
                    format_tag=chosen["format_tag"],
                )
                outing_kwargs: dict[str, Any] = {
                    "user_id": user_id,
                    "movies": [
                        {
                            "movie_title": chosen["movie_title"],
                            "cinema_id": chosen["cinema_id"],
                            "cinema_name": chosen["cinema_name"],
                            "arrondissement": chosen["arrondissement"],
                            "date_iso": chosen["date_iso"],
                            "start_time": chosen["start_time"],
                            "end_time": chosen["end_time"],
                            "version": chosen["version"],
                            "format_tag": chosen["format_tag"],
                        }
                    ],
                    "origin_area": "Odéon",
                    "travel_mode": "walking",
                    "estimated_total_eur": cost_res["total_price_eur"],
                    "pass_used": cost_res["recommended_pass_used"],
                }
                ctx = _FixtureToolContext()
                await propose_and_finalize_cinema_outing(
                    tool_context=cast(ToolContext, ctx),
                    **outing_kwargs,
                )
                conf_id = f"conf-{uuid.uuid4().hex[:10]}"
                self._pending[conf_id] = _PendingConfirmation(
                    confirmation_id=conf_id,
                    session_id=session_id,
                    user_id=user_id,
                    mode="fixture",
                    tool_name="propose_and_finalize_cinema_outing",
                    tool_kwargs=outing_kwargs,
                )
                yield SSEEventEnvelope(
                    event="confirmation_required",
                    data={
                        "confirmation_id": conf_id,
                        "session_id": session_id,
                        "tool_name": "propose_and_finalize_cinema_outing",
                        "hint": ctx.pending_hint,
                        "payload": ctx.pending_payload,
                    },
                )
                yield SSEEventEnvelope(
                    event="token",
                    data={
                        "text": (
                            f"Ready to finalize **{chosen['movie_title']}** at "
                            f"**{chosen['cinema_name']}** "
                            f"({chosen['start_time']}, {cost_res['total_price_eur']:.2f} EUR). "
                            "Please confirm to save your outing and generate the `.ics` invite."
                        )
                    },
                )
                yield SSEEventEnvelope(event="done", data={"session_id": session_id})
                return

            # 5. Standard Paris cinema discovery & map payload response
            reply_parts: list[str] = []
            cinema_ids_to_map: list[str] = []
            route_polyline: list[list[float]] | None = None
            highlight_arr: int | None = None

            # Out-of-Paris graceful recovery check
            if any(city in norm for city in ("tokyo", "london", "new york", "berlin")):
                reply_parts.append(
                    "Melies specializes exclusively in cinema outings in **Paris** "
                    "(arrondissements 1er-20e). Tell me a director, actor, mood, or Parisian "
                    "neighborhood (like *Quartier Latin*, *Bastille*, or *Montmartre*) and I'll "
                    "find screenings for you!"
                )
            else:
                profile_res = await get_user_cinema_profile(user_id=user_id)
                user_passes: list[str] = list(profile_res["profile"]["fidelity_passes"])
                if "carte cip" in norm and "carte_cip" not in user_passes:
                    user_passes.append("carte_cip")
                if "ugc" in norm and "ugc_illimite" not in user_passes:
                    user_passes.append("ugc_illimite")

                arr_match = _ARRONDISSEMENT_RE.search(message)
                arr_filter = int(arr_match.group(1) or arr_match.group(2)) if arr_match else None
                highlight_arr = arr_filter

                # Movie History / Movement lookups
                if "varda" in norm:
                    varda = await search_director_filmography("Agnès Varda")
                    if varda["status"] == "ok":
                        titles = ", ".join(f["title"] for f in varda["films"][:4])
                        reply_parts.append(
                            f"**Agnès Varda** — {varda['biography_snippet']} Key films: {titles}."
                        )
                elif "delon" in norm:
                    delon = await search_actor_filmography("Alain Delon")
                    if delon["status"] == "ok":
                        titles = ", ".join(f["title"] for f in delon["films"][:3])
                        reply_parts.append(
                            f"**Alain Delon** — {delon['biography_snippet']} Classics: {titles}."
                        )
                elif "nouvelle vague" in norm or "italian" in norm or "spaghetti" in norm:
                    topic = (
                        "Spaghetti Western"
                        if "spaghetti" in norm
                        else "Italian Cinema"
                        if "italian" in norm
                        else "Nouvelle Vague"
                    )
                    mv = await explore_cinema_movement_or_genre(topic)
                    if mv["status"] == "ok":
                        reply_parts.append(
                            f"**{mv['movement_name']}** ({mv['era']}): {mv['summary']} "
                            f"Essential films: {', '.join(mv['essential_films'][:4])}."
                        )

                # Festivals & Cinémathèque
                if any(
                    kw in norm for kw in ("festival", "cinematheque", "retrospective", "premiere")
                ):
                    ev_res = await list_paris_festivals_and_premieres()
                    if ev_res["status"] == "ok" and ev_res["events"]:
                        lines = [
                            f"- **{e['name']}** ({e['venue_name']}, {e['arrondissement']}e): "
                            f"{', '.join(e['highlight_films'][:3])}"
                            for e in ev_res["events"][:3]
                        ]
                        reply_parts.append(
                            "**Festivals & Retrospectives in Paris:**\n" + "\n".join(lines)
                        )
                        cinema_ids_to_map.extend(
                            [
                                e["venue_cinema_id"]
                                for e in ev_res["events"][:3]
                                if e.get("venue_cinema_id")
                            ]
                        )

                # Directions / Geography
                if any(
                    kw in norm
                    for kw in ("direction", "route", "how to get", "louxor", "bastille", "locate")
                ):
                    origin = "Bastille" if "bastille" in norm else "Odéon"
                    target = "le-louxor" if "louxor" in norm else "le-champo"
                    area_res = await locate_paris_cinemas_by_area(origin, max_results=3)
                    route_res = await calculate_route_to_cinema(
                        origin=origin,
                        cinema_id=target,
                        travel_mode="transit",
                    )
                    if route_res["status"] == "ok":
                        reply_parts.append(
                            f"**Directions from {origin} to {route_res['cinema_name']}:** "
                            f"{route_res['duration_minutes']} min "
                            f"({route_res['distance_meters']} m) - "
                            f"{route_res['transit_summary']}. "
                            f"[Open in Google Maps]({route_res['google_maps_directions_url']})"
                        )
                        route_polyline = [[p[0], p[1]] for p in route_res["polyline_coords"]]
                        cinema_ids_to_map.append(target)
                    if area_res["status"] == "ok":
                        highlight_arr = highlight_arr or area_res["resolved_arrondissement"]
                        cinema_ids_to_map.extend(c["cinema_id"] for c in area_res["cinemas"][:3])

                # Screenings & pricing
                director_arg = (
                    "Agnès Varda"
                    if "varda" in norm
                    else ("Jean-Luc Godard" if "godard" in norm else None)
                )
                actor_arg = "Alain Delon" if "delon" in norm else None
                cinema_arg = "le-champo" if "champo" in norm else None
                scr_res = await find_paris_screenings(
                    director=director_arg,
                    actor=actor_arg,
                    arrondissement=arr_filter,
                    cinema_id=cinema_arg,
                    version="VOSTFR" if "vostfr" in norm else "ANY",
                )
                screenings = scr_res.get("screenings", []) if scr_res["status"] == "ok" else []
                if not screenings:
                    scr_res = await find_paris_screenings(version="VOSTFR")
                    screenings = scr_res.get("screenings", [])

                if screenings:
                    header = (
                        "**Séances à Paris (mode démonstration local) :**"
                        if is_french
                        else "**Paris Screenings (deterministic demo schedule):**"
                    )
                    concession = "student" if ("student" in norm or "etudiant" in norm) else "none"
                    lines = []
                    for s in screenings[:4]:
                        cost = await calculate_outing_ticket_cost(
                            cinema_id=s["cinema_id"],
                            user_passes=user_passes,
                            format_tag=s["format_tag"],
                            concession_type=concession,
                        )
                        price_str = (
                            f"{cost['total_price_eur']:.2f} EUR"
                            if cost["status"] == "ok"
                            else "check venue"
                        )
                        lines.append(
                            f"- **{s['movie_title']}** ({s['director']}) — *{s['cinema_name']}* "
                            f"({s['arrondissement']}e) at **{s['start_time']}** "
                            f"[{s['version']}, {s['format_tag']}] · Est. **{price_str}**"
                        )
                        cinema_ids_to_map.append(s["cinema_id"])
                    reply_parts.append(header + "\n" + "\n".join(lines))

                if "champo" in norm:
                    details = await get_cinema_details_and_pricing("le-champo")
                    if details["status"] == "ok":
                        c = details["cinema"]
                        reply_parts.append(
                            f"*{c['name']}* ({c['public_address']}): "
                            f"Standard {c['standard_price_eur']:.2f} EUR, "
                            f"Student/Concession {c['concession_price_eur']:.2f} EUR, "
                            f"Morning {c['morning_price_eur']:.2f} EUR."
                        )

                # Emit GeoJSON map update for every venue-bearing response
                unique_cinemas = list(dict.fromkeys(cinema_ids_to_map))[:6]
                if unique_cinemas:
                    map_res = await generate_cinema_map_payload(
                        cinema_ids=unique_cinemas,
                        route_polyline=route_polyline,
                        highlight_arrondissement=highlight_arr,
                    )
                    if map_res["status"] == "ok":
                        yield SSEEventEnvelope(event="map_update", data=map_res)

            final_text = "\n\n".join(reply_parts) or (
                "Bonjour! Ask me about Paris movie screenings, directors, Art et Essai cinemas, "
                "fidelity passes, or transit directions."
            )
            yield SSEEventEnvelope(event="token", data={"text": final_text})

            # Non-blocking async memory consolidation after streaming finishes
            self.consolidator.enqueue_turn(
                user_id=user_id,
                session_id=session_id,
                user_text=message,
                assistant_text=final_text,
            )
            yield SSEEventEnvelope(event="done", data={"session_id": session_id})

    async def _resume_fixture_confirmation(
        self,
        *,
        pending: _PendingConfirmation,
        approved: bool,
        payload: dict[str, Any],
    ) -> AsyncIterator[SSEEventEnvelope]:
        ctx = _FixtureToolContext(
            tool_confirmation=ToolConfirmation(confirmed=approved, payload=payload),
        )
        tctx = cast(ToolContext, ctx)

        if pending.tool_name == "propose_and_finalize_cinema_outing":
            result = await propose_and_finalize_cinema_outing(
                tool_context=tctx,
                **pending.tool_kwargs,
            )
            if result.get("status") == "confirmed":
                yield SSEEventEnvelope(event="outing_created", data=result)
                yield SSEEventEnvelope(
                    event="token",
                    data={
                        "text": (
                            f"Confirmed! Your outing (`{result['outing_id']}`) is saved. "
                            f"Download your calendar invite at `{result['ics_download_path']}`."
                        )
                    },
                )
            else:
                yield SSEEventEnvelope(event="token", data={"text": str(result.get("message"))})
        elif pending.tool_name == "update_sensitive_user_profile":
            result = await update_sensitive_user_profile(
                tool_context=tctx,
                **pending.tool_kwargs,
            )
            yield SSEEventEnvelope(event="token", data={"text": str(result.get("message"))})
        elif pending.tool_name == "reset_user_cinema_profile":
            result = await reset_user_cinema_profile(
                tool_context=tctx,
                **pending.tool_kwargs,
            )
            yield SSEEventEnvelope(event="token", data={"text": str(result.get("message"))})
        else:
            yield SSEEventEnvelope(
                event="error",
                data={
                    "error_code": "UNKNOWN_TOOL",
                    "message": f"Unknown tool: {pending.tool_name}",
                },
            )

        yield SSEEventEnvelope(event="done", data={"session_id": pending.session_id})
