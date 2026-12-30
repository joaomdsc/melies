"""Paris Geography and Google Maps specialist ADK agent (Flash tier)."""

from __future__ import annotations

from google.adk.agents import LlmAgent
from google.adk.tools import FunctionTool

from melies.config.models import AgentRole, ModelRouter
from melies.config.settings import MeliesSettings
from melies.prompts.agents import PARIS_GEOGRAPHY_INSTRUCTION
from melies.tools import GEOGRAPHY_TOOLS


def build_paris_geography_agent(settings: MeliesSettings) -> LlmAgent:
    """Create the `paris_geography_agent` specialist with arrondissement & Google Maps tools."""
    router = ModelRouter(settings)
    return LlmAgent(
        name="paris_geography_agent",
        model=router.model_name_for(AgentRole.PARIS_GEOGRAPHY),
        description=(
            "Specialist in Paris arrondissements (1er-20e), theatre locations, metro and "
            "walking routes via Google Maps, and GeoJSON map pin/route generation."
        ),
        instruction=PARIS_GEOGRAPHY_INSTRUCTION,
        tools=[FunctionTool(fn) for fn in GEOGRAPHY_TOOLS],
    )
