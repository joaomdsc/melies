"""Unit tests verifying Category 1 tool contracts, happy paths, and HITL ToolConfirmation."""

from __future__ import annotations

import inspect
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import pytest
from google.adk.tools import FunctionTool, ToolContext
from google.adk.tools.agent_tool import AgentTool
from google.adk.tools.tool_confirmation import ToolConfirmation
from pydantic import BaseModel, ValidationError

from melies.agents.search_subagent import (
    build_live_paris_search_tool,
    search_live_paris_cinema_web,
)
from melies.config.settings import DataMode, MeliesSettings
from melies.schemas.common import PassType
from melies.schemas.profile import MemoryCategory, MemoryNote, UserProfile
from melies.tools import (
    ALL_DOMAIN_TOOL_FUNCTIONS,
    calculate_outing_ticket_cost,
    calculate_route_to_cinema,
    create_tool_runtime,
    explore_cinema_movement_or_genre,
    find_paris_screenings,
    generate_cinema_map_payload,
    get_cinema_details_and_pricing,
    get_movie_details,
    get_user_cinema_profile,
    list_paris_festivals_and_premieres,
    locate_paris_cinemas_by_area,
    propose_and_finalize_cinema_outing,
    reset_tool_runtime,
    reset_user_cinema_profile,
    search_actor_filmography,
    search_director_filmography,
    search_user_cinema_memories,
    set_tool_runtime,
    update_sensitive_user_profile,
)

_APPROVED_ACTION_VERBS = {
    "search",
    "get",
    "explore",
    "find",
    "list",
    "calculate",
    "locate",
    "generate",
    "propose",
    "update",
    "reset",
}


@dataclass
class _FakeToolContext:
    """Minimal stand-in implementing ADK ToolContext attributes needed by HITL & state tools."""

    tool_confirmation: ToolConfirmation | None = None
    state: dict[str, Any] = field(default_factory=dict)
    requested_confirmations: list[dict[str, Any]] = field(default_factory=list)

    def request_confirmation(self, *, hint: str | None = None, payload: Any | None = None) -> None:
        self.requested_confirmations.append({"hint": hint, "payload": payload})


@pytest.fixture
async def tool_runtime(fixture_settings: MeliesSettings) -> Any:
    runtime = create_tool_runtime(fixture_settings)
    await runtime.ensure_storage()
    set_tool_runtime(runtime)
    try:
        yield runtime
    finally:
        await runtime.close()
        reset_tool_runtime()


def test_every_tool_meets_category_1_docstring_naming_and_schema_contracts() -> None:
    all_tools = (*ALL_DOMAIN_TOOL_FUNCTIONS, search_live_paris_cinema_web)
    assert len(ALL_DOMAIN_TOOL_FUNCTIONS) == 16

    for fn in all_tools:
        fn_any: Any = fn
        fn_name: str = fn_any.__name__

        # 1. Descriptive verb_noun naming
        name_parts = fn_name.split("_")
        assert len(name_parts) >= 2, f"Tool '{fn_name}' must use descriptive verb_noun naming"
        assert name_parts[0] in _APPROVED_ACTION_VERBS, (
            f"Tool '{fn_name}' should start with a clear action verb"
        )

        # 2. Comprehensive Google-style docstring documenting every parameter & return
        doc = inspect.getdoc(fn) or ""
        assert len(doc) >= 120, f"Tool '{fn_name}' docstring is too brief"
        assert "Args:" in doc and "Returns:" in doc, (
            f"Tool '{fn_name}' docstring must contain Args: and Returns: sections"
        )
        sig = inspect.signature(fn)
        for param_name in sig.parameters:
            if param_name == "tool_context":
                continue
            assert f"{param_name}:" in doc, (
                f"Parameter '{param_name}' missing from docstring of '{fn_name}'"
            )

        # 3. Explicit Pydantic v2 Input & Output JSON Schemas (extra='forbid' on inputs)
        input_schema: type[BaseModel] = fn_any.__tool_input_schema__
        output_schema: type[BaseModel] = fn_any.__tool_output_schema__
        assert issubclass(input_schema, BaseModel)
        assert issubclass(output_schema, BaseModel)
        assert input_schema.model_config.get("extra") == "forbid"
        assert "properties" in input_schema.model_json_schema()
        assert "properties" in output_schema.model_json_schema()

        # Verify unknown extra fields are rejected by strict input schema
        with pytest.raises(ValidationError):
            input_schema.model_validate({"__unexpected_llm_field__": "bad"})

        # 4. Native ADK FunctionTool wraps cleanly
        wrapped = FunctionTool(fn)
        assert wrapped.name == fn_name


async def test_domain_tools_happy_paths_in_fixture_mode(tool_runtime: Any) -> None:
    # Movie History tools
    varda = await search_director_filmography("Agnès Varda", decade="1960s")
    assert varda["status"] == "ok"
    assert any("Cléo" in f["title"] for f in varda["films"])

    delon = await search_actor_filmography("Alain Delon", genre="Thriller")
    assert delon["status"] == "ok"
    assert len(delon["films"]) >= 1

    details = await get_movie_details("Le Samouraï")
    assert details["status"] == "ok"
    assert "Jean-Pierre Melville" in details["directors"]

    nv = await explore_cinema_movement_or_genre("Nouvelle Vague")
    assert nv["status"] == "ok"
    assert "Agnès Varda" in nv["key_directors"]

    # Paris Scene tools
    screenings = await find_paris_screenings(
        arrondissement=5,
        version="VOSTFR",
        accepted_pass="carte_cip",
    )
    assert screenings["status"] == "ok"
    assert screenings["total_matches"] >= 3

    festivals = await list_paris_festivals_and_premieres(category="retrospective")
    assert festivals["status"] == "ok"
    assert festivals["total_events"] >= 2

    champo = await get_cinema_details_and_pricing("Le Champo")
    assert champo["status"] == "ok"
    assert champo["cinema"]["cinema_id"] == "le-champo"

    cost = await calculate_outing_ticket_cost(
        cinema_id="le-champo",
        user_passes=["ugc_illimite"],
        party_size=1,
    )
    assert cost["status"] == "ok"
    assert cost["total_price_eur"] == 0.0

    # Geography & Maps tools
    area = await locate_paris_cinemas_by_area("Quartier Latin", accepted_pass="carte_cip")
    assert area["status"] == "ok"
    assert area["resolved_arrondissement"] == 5
    assert len(area["cinemas"]) >= 5

    route = await calculate_route_to_cinema(
        origin="Bastille",
        cinema_id="le-louxor",
        travel_mode="transit",
    )
    assert route["status"] == "ok"
    assert route["duration_minutes"] == 17
    assert "google.com/maps/dir" in route["google_maps_directions_url"]

    ctx = _FakeToolContext()
    map_payload = await generate_cinema_map_payload(
        cinema_ids=["le-champo", "reflet-medicis"],
        origin_label="Odéon",
        origin_latitude=48.8522,
        origin_longitude=2.3388,
        route_polyline=[[48.8522, 2.3388], [48.8501, 2.3432]],
        highlight_arrondissement=5,
        tool_context=cast(ToolContext, ctx),
    )
    assert map_payload["status"] == "ok"
    assert map_payload["type"] == "FeatureCollection"
    assert len(map_payload["features"]) == 4  # 2 cinemas + 1 origin + 1 route
    assert ctx.state["temp:latest_map_payload"]["type"] == "FeatureCollection"

    # Profile read & memory search tools
    storage = await tool_runtime.ensure_storage()
    await storage.add_memory_note(
        MemoryNote(
            note_id="mem-test-1",
            user_id="camille",
            category=MemoryCategory.TASTE,
            text="Adored Le Samouraï at Christine Cinéma Club.",
            keywords=["samourai", "christine", "delon"],
        )
    )
    prof = await get_user_cinema_profile(user_id="camille")
    assert prof["status"] == "ok"
    assert prof["recent_memories_count"] == 1

    mems = await search_user_cinema_memories(query="Samourai", user_id="camille")
    assert mems["status"] == "ok"
    assert len(mems["memories"]) == 1


async def test_hitl_outing_finalization_and_profile_confirmation_lifecycle(
    tool_runtime: Any,
) -> None:
    movies_arg = [
        {
            "movie_title": "Cléo de 5 à 7",
            "cinema_id": "le-champo",
            "cinema_name": "Le Champo",
            "arrondissement": 5,
            "date_iso": "2026-12-30",
            "start_time": "18:00",
            "end_time": "19:30",
            "version": "VOSTFR",
            "format_tag": "35mm",
        }
    ]

    # 1. Outing finalization pauses without persisting when tool_confirmation is None
    pending_ctx = _FakeToolContext(tool_confirmation=None)
    pending = await propose_and_finalize_cinema_outing(
        tool_context=cast(ToolContext, pending_ctx),
        movies=movies_arg,
        origin_area="Odéon",
        travel_mode="walking",
        estimated_total_eur=0.0,
        pass_used="ugc_illimite",
        user_id="camille",
    )
    assert pending["status"] == "pending_confirmation"
    assert len(pending_ctx.requested_confirmations) == 1
    storage = await tool_runtime.ensure_storage()
    assert await storage.list_outings(user_id="camille") == []

    # 2. Rejection leaves DB untouched
    rejected_ctx = _FakeToolContext(tool_confirmation=ToolConfirmation(confirmed=False))
    rejected = await propose_and_finalize_cinema_outing(
        tool_context=cast(ToolContext, rejected_ctx),
        movies=movies_arg,
        origin_area="Odéon",
        travel_mode="walking",
        estimated_total_eur=0.0,
        pass_used="ugc_illimite",
        user_id="camille",
    )
    assert rejected["status"] == "rejected"
    assert await storage.list_outings(user_id="camille") == []

    # 3. Approval persists outing + RFC-5545 .ics and stashes temp:latest_outing
    approved_ctx = _FakeToolContext(tool_confirmation=ToolConfirmation(confirmed=True))
    confirmed = await propose_and_finalize_cinema_outing(
        tool_context=cast(ToolContext, approved_ctx),
        movies=movies_arg,
        origin_area="Odéon",
        travel_mode="walking",
        estimated_total_eur=0.0,
        pass_used="ugc_illimite",
        user_id="camille",
    )
    assert confirmed["status"] == "confirmed"
    assert confirmed["outing_id"].startswith("out-")
    assert confirmed["ics_download_path"].endswith(".ics")
    assert approved_ctx.state["temp:latest_outing"]["outing_id"] == confirmed["outing_id"]

    fetched = await storage.get_outing(confirmed["outing_id"])
    assert fetched is not None
    _, ics_text = fetched
    assert "BEGIN:VCALENDAR" in ics_text
    assert "TZID=Europe/Paris:20261230T180000" in ics_text
    assert "51 rue des Écoles" in ics_text

    # 4. Sensitive profile update HITL pause -> approve
    upd_pending_ctx = _FakeToolContext(tool_confirmation=None)
    upd_pending = await update_sensitive_user_profile(
        tool_context=cast(ToolContext, upd_pending_ctx),
        user_id="camille",
        home_arrondissement=11,
        home_metro="Bastille",
        fidelity_passes=["carte_cip"],
    )
    assert upd_pending["status"] == "pending_confirmation"
    assert len(upd_pending_ctx.requested_confirmations) == 1

    upd_ok_ctx = _FakeToolContext(tool_confirmation=ToolConfirmation(confirmed=True))
    upd_ok = await update_sensitive_user_profile(
        tool_context=cast(ToolContext, upd_ok_ctx),
        user_id="camille",
        home_arrondissement=11,
        home_metro="Bastille",
        fidelity_passes=["carte_cip"],
    )
    assert upd_ok["status"] == "ok"
    saved_profile = await storage.get_user_profile("camille")
    assert saved_profile is not None
    assert saved_profile.home_arrondissement == 11
    assert saved_profile.fidelity_passes == [PassType.CARTE_CIP]

    # 5. Profile reset HITL pause -> reject -> approve
    await storage.save_user_profile(
        UserProfile(user_id="camille", favorite_directors=["Agnès Varda"])
    )
    await storage.add_memory_note(
        MemoryNote(note_id="mem-del-1", user_id="camille", text="Loved Varda")
    )

    rst_rej_ctx = _FakeToolContext(tool_confirmation=ToolConfirmation(confirmed=False))
    rst_rej = await reset_user_cinema_profile(
        tool_context=cast(ToolContext, rst_rej_ctx),
        confirm_scope="all_preferences_and_memories",
        user_id="camille",
    )
    assert rst_rej["status"] == "rejected"
    assert len(await storage.list_memory_notes(user_id="camille")) == 1

    rst_ok_ctx = _FakeToolContext(tool_confirmation=ToolConfirmation(confirmed=True))
    rst_ok = await reset_user_cinema_profile(
        tool_context=cast(ToolContext, rst_ok_ctx),
        confirm_scope="all_preferences_and_memories",
        user_id="camille",
    )
    assert rst_ok["status"] == "ok"
    assert rst_ok["deleted_memories_count"] == 1
    assert (await storage.get_user_profile("camille")).favorite_directors == []  # type: ignore[union-attr]


async def test_live_paris_search_tool_switches_by_data_mode(tmp_path: Path) -> None:
    fixture_cfg = MeliesSettings(
        _env_file=None,  # type: ignore[call-arg]
        MELIES_DATA_MODE=DataMode.FIXTURE,
        MELIES_SQLITE_PATH=tmp_path / "f.db",
    )
    fixture_tool = build_live_paris_search_tool(fixture_cfg)
    assert isinstance(fixture_tool, FunctionTool)
    res = await search_live_paris_cinema_web("Le Champo showtimes tonight")
    assert res["status"] == "ok"
    assert res["source_freshness"] == "deterministic_fixture"

    hybrid_cfg = MeliesSettings(
        _env_file=None,  # type: ignore[call-arg]
        MELIES_DATA_MODE=DataMode.HYBRID,
        MELIES_SQLITE_PATH=tmp_path / "h.db",
    )
    live_tool = build_live_paris_search_tool(hybrid_cfg)
    assert isinstance(live_tool, AgentTool)
    assert live_tool.agent.name == "paris_web_search_agent"
