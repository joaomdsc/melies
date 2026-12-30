"""Isolated Google Search grounding subagent wrapped as an ADK AgentTool.

Gemini API rules restrict mixing built-in `google_search` grounding with custom
function-calling tools in a single `LlmAgent` turn. Isolating `google_search` inside
`paris_web_search_agent` and exposing it as `AgentTool` lets `paris_scene_agent`
combine structured Parisian catalog/pricing tools with live web showtime lookups cleanly.
"""

from __future__ import annotations

from typing import Any, Literal

from google.adk.agents import LlmAgent
from google.adk.tools import FunctionTool, google_search
from google.adk.tools.agent_tool import AgentTool
from pydantic import BaseModel, Field, ValidationError

from melies.config.models import AgentRole, ModelRouter
from melies.config.settings import DataMode, MeliesSettings
from melies.schemas.common import DataFreshness, StrictToolInput
from melies.tools._runtime import tool_contract, validation_tool_error


class SearchLiveParisWebInput(StrictToolInput):
    """Input schema for deterministic fixture fallback of `search_live_paris_cinema_web`."""

    query: str = Field(..., min_length=3, max_length=240)


class SearchLiveParisWebOutput(BaseModel):
    """Output schema for `search_live_paris_cinema_web` in offline fixture mode."""

    status: Literal["ok"] = "ok"
    query: str
    summary: str
    cited_urls: list[str] = Field(default_factory=list)
    source_freshness: DataFreshness = DataFreshness.DETERMINISTIC_FIXTURE


@tool_contract(
    input_schema=SearchLiveParisWebInput,
    output_schema=SearchLiveParisWebOutput,
)
async def search_live_paris_cinema_web(query: str) -> dict[str, Any]:
    """Search live Parisian cinema showtimes, festivals, and avant-premières on the web.

    In `fixture` mode, returns an explicit deterministic offline notice directing the
    agent to rely on `find_paris_screenings` and `list_paris_festivals_and_premieres`
    without making external network requests.

    Args:
        query: Focused Paris cinema search query (e.g. "La Cinémathèque française
            retrospective schedule Paris", "Le Champo showtimes today").

    Returns:
        A `SearchLiveParisWebOutput` JSON dict with `summary`, `cited_urls`, and
        `source_freshness`; or a guided `ToolError` dict if the query is invalid.
    """
    try:
        args = SearchLiveParisWebInput(query=query)
    except ValidationError as exc:
        return validation_tool_error(
            exc,
            recovery_hint="Provide a Paris cinema search query between 3 and 240 characters.",
        )

    return SearchLiveParisWebOutput(
        query=args.query,
        summary=(
            "Live web search is disabled in deterministic `fixture` mode. Rely on "
            "`find_paris_screenings`, `list_paris_festivals_and_premieres`, and "
            "`get_cinema_details_and_pricing` for grounded Parisian results."
        ),
        cited_urls=[],
        source_freshness=DataFreshness.DETERMINISTIC_FIXTURE,
    ).model_dump(mode="json")


def build_paris_web_search_agent(settings: MeliesSettings) -> LlmAgent:
    """Create the isolated `paris_web_search_agent` holding only ADK's `google_search`."""
    router = ModelRouter(settings)
    return LlmAgent(
        name="paris_web_search_agent",
        model=router.model_name_for(AgentRole.PARIS_WEB_SEARCH),
        description=(
            "Dedicated live web search specialist for up-to-the-minute Paris cinema "
            "showtimes, Cinémathèque française cycles, Art et Essai schedules, and "
            "upcoming Parisian premieres."
        ),
        instruction=(
            "You are a focused web researcher for Paris cinema schedules. Use Google Search "
            "to find current Paris showtimes, Cinémathèque française retrospectives, Art et "
            "Essai programming, avant-premières, and cinema festivals. Prioritize trusted "
            "Parisian sources (cinematheque.fr, forumdesimages.fr, allocine.fr, "
            "paris-cine.info, mk2.com, ugc.fr, pathe.fr, cinema-lechampo.com). Always cite "
            "dates, cinema names, arrondissements, VOSTFR/VF labels, and source URLs. Never "
            "invent times not present in search results."
        ),
        tools=[google_search],
    )


def build_live_paris_search_tool(settings: MeliesSettings) -> AgentTool | FunctionTool:
    """Return `AgentTool` in `live`/`hybrid` mode or fixture `FunctionTool` in `fixture` mode."""
    if settings.data_mode == DataMode.FIXTURE:
        return FunctionTool(search_live_paris_cinema_web)
    return AgentTool(
        agent=build_paris_web_search_agent(settings),
        propagate_grounding_metadata=True,
    )
