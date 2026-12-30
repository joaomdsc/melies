"""Paris Cinema Scene specialist ADK agent (Flash tier)."""

from __future__ import annotations

from google.adk.agents import LlmAgent
from google.adk.tools import FunctionTool

from melies.agents.search_subagent import build_live_paris_search_tool
from melies.config.models import AgentRole, ModelRouter
from melies.config.settings import MeliesSettings
from melies.prompts.agents import PARIS_SCENE_INSTRUCTION
from melies.tools import PARIS_SCENE_TOOLS


def build_paris_scene_agent(settings: MeliesSettings) -> LlmAgent:
    """Create the `paris_scene_agent` specialist with Paris KB, pricing, and search tools."""
    router = ModelRouter(settings)
    tools: list[object] = [FunctionTool(fn) for fn in PARIS_SCENE_TOOLS]
    tools.append(build_live_paris_search_tool(settings))
    return LlmAgent(
        name="paris_scene_agent",
        model=router.model_name_for(AgentRole.PARIS_SCENE),
        description=(
            "Specialist in the Paris cinema scene: current screenings, La Cinémathèque "
            "française and Art et Essai programming, festivals, upcoming avant-premières, "
            "ticket pricing, and fidelity cards (UGC Illimité, Pathé CinéPass, Carte CIP, "
            "Libre Pass)."
        ),
        instruction=PARIS_SCENE_INSTRUCTION,
        tools=tools,  # type: ignore[arg-type]
    )
