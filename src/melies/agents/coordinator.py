"""Root Melies Coordinator ADK agent (Pro tier)."""

from __future__ import annotations

from google.adk.agents import LlmAgent
from google.adk.tools import FunctionTool

from melies.agents.geography import build_paris_geography_agent
from melies.agents.movie_history import build_movie_history_agent
from melies.agents.paris_scene import build_paris_scene_agent
from melies.agents.workflows import build_outing_planner_pipeline
from melies.config.models import AgentRole, ModelRouter
from melies.config.settings import MeliesSettings
from melies.prompts.agents import COORDINATOR_INSTRUCTION
from melies.tools import PROFILE_AND_OUTING_TOOLS


def build_melies_coordinator(settings: MeliesSettings) -> LlmAgent:
    """Create the root `melies_coordinator` orchestrating specialists, workflows & HITL tools."""
    router = ModelRouter(settings)

    movie_history = build_movie_history_agent(settings)
    paris_scene = build_paris_scene_agent(settings)
    paris_geography = build_paris_geography_agent(settings)
    outing_pipeline = build_outing_planner_pipeline(settings)

    return LlmAgent(
        name="melies_coordinator",
        model=router.model_name_for(AgentRole.COORDINATOR),
        description=(
            "Melies — Parisian cinema concierge orchestrating movie history, the Paris cinema "
            "scene, Google Maps geography, user preferences, and HITL outing finalization."
        ),
        instruction=COORDINATOR_INSTRUCTION,
        tools=[FunctionTool(fn) for fn in PROFILE_AND_OUTING_TOOLS],
        sub_agents=[movie_history, paris_scene, paris_geography, outing_pipeline],
    )
