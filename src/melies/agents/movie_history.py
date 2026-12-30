"""Movie History specialist ADK agent (Flash tier)."""

from __future__ import annotations

from google.adk.agents import LlmAgent
from google.adk.tools import FunctionTool

from melies.config.models import AgentRole, ModelRouter
from melies.config.settings import MeliesSettings
from melies.prompts.agents import MOVIE_HISTORY_INSTRUCTION
from melies.tools import MOVIE_HISTORY_TOOLS


def build_movie_history_agent(settings: MeliesSettings) -> LlmAgent:
    """Create the `movie_history_agent` specialist backed by TMDB and cinema history tools."""
    router = ModelRouter(settings)
    return LlmAgent(
        name="movie_history_agent",
        model=router.model_name_for(AgentRole.MOVIE_HISTORY),
        description=(
            "Specialist in cinema history, director and actor filmographies, movie genres, "
            "and national movements such as la Nouvelle Vague, Italian cinema, and spaghetti "
            "westerns."
        ),
        instruction=MOVIE_HISTORY_INSTRUCTION,
        tools=[FunctionTool(fn) for fn in MOVIE_HISTORY_TOOLS],
    )
