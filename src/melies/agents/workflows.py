"""Composite ADK workflows: Parallel outing research fan-out & Sequential plan+critic pipeline."""

from __future__ import annotations

# ADK 2.17 notes Workflow cannot yet be used as an LlmAgent sub-agent, so ParallelAgent
# and SequentialAgent remain the supported composite sub-agent primitives.
from google.adk.agents import (
    LlmAgent,
    ParallelAgent,  # ty: ignore[deprecated]
    SequentialAgent,  # ty: ignore[deprecated]
)
from google.adk.tools import FunctionTool

from melies.agents.search_subagent import build_live_paris_search_tool
from melies.config.models import AgentRole, ModelRouter
from melies.config.settings import MeliesSettings
from melies.prompts.agents import (
    GEOGRAPHY_BRANCH_INSTRUCTION,
    GROUNDING_CRITIC_INSTRUCTION,
    HISTORY_BRANCH_INSTRUCTION,
    ITINERARY_SYNTHESIZER_INSTRUCTION,
    SCENE_BRANCH_INSTRUCTION,
)
from melies.tools import GEOGRAPHY_TOOLS, MOVIE_HISTORY_TOOLS, PARIS_SCENE_TOOLS


def build_outing_research_fanout(
    settings: MeliesSettings,
) -> ParallelAgent:  # ty: ignore[deprecated]
    """Build the `ParallelAgent` that runs History, Paris Scene, and Geography concurrently."""
    router = ModelRouter(settings)

    history_branch = LlmAgent(
        name="history_research_branch",
        model=router.model_name_for(AgentRole.RESEARCH_HISTORY_BRANCH),
        description="Parallel branch researching candidate films, directors, and runtimes.",
        instruction=HISTORY_BRANCH_INSTRUCTION,
        tools=[FunctionTool(fn) for fn in MOVIE_HISTORY_TOOLS],
        output_key="research_history",
    )

    scene_tools: list[object] = [FunctionTool(fn) for fn in PARIS_SCENE_TOOLS]
    scene_tools.append(build_live_paris_search_tool(settings))
    scene_branch = LlmAgent(
        name="scene_research_branch",
        model=router.model_name_for(AgentRole.RESEARCH_SCENE_BRANCH),
        description="Parallel branch researching Paris screenings, festivals, and pass pricing.",
        instruction=SCENE_BRANCH_INSTRUCTION,
        tools=scene_tools,  # type: ignore[arg-type]
        output_key="research_scene",
    )

    geography_branch = LlmAgent(
        name="geography_research_branch",
        model=router.model_name_for(AgentRole.RESEARCH_GEOGRAPHY_BRANCH),
        description="Parallel branch researching Paris venues, routes, ETAs, and map payloads.",
        instruction=GEOGRAPHY_BRANCH_INSTRUCTION,
        tools=[FunctionTool(fn) for fn in GEOGRAPHY_TOOLS],
        output_key="research_geography",
    )

    return ParallelAgent(  # ty: ignore[deprecated]
        name="outing_research_fanout",
        description=(
            "Runs Movie History, Paris Scene, and Paris Geography research branches concurrently "
            "and stores grounded findings in session state."
        ),
        sub_agents=[history_branch, scene_branch, geography_branch],
    )


def build_outing_planner_pipeline(
    settings: MeliesSettings,
) -> SequentialAgent:  # ty: ignore[deprecated]
    """Build the `SequentialAgent` chaining Parallel Fan-Out -> Pro Synthesizer -> Lite Critic."""
    router = ModelRouter(settings)
    fanout = build_outing_research_fanout(settings)

    synthesizer = LlmAgent(
        name="itinerary_synthesizer_agent",
        model=router.model_name_for(AgentRole.ITINERARY_SYNTHESIZER),
        description=(
            "Pro-tier synthesizer ranking 1-3 concrete single or double-feature Paris cinema "
            "itineraries combining pass-adjusted pricing and transit ETAs."
        ),
        instruction=ITINERARY_SYNTHESIZER_INSTRUCTION,
        output_key="draft_itinerary",
    )

    grounding_critic = LlmAgent(
        name="grounding_critic_agent",
        model=router.model_name_for(AgentRole.GROUNDING_CRITIC),
        description=(
            "Flash-Lite self-evaluation critic verifying cinema names, showtimes, prices, and "
            "double-feature buffers against grounded research state before responding."
        ),
        instruction=GROUNDING_CRITIC_INSTRUCTION,
    )

    return SequentialAgent(  # ty: ignore[deprecated]
        name="outing_planner_pipeline",
        description=(
            "Full multi-constraint Paris cinema outing & double-feature planner executing "
            "parallel domain research, Pro itinerary synthesis, and Flash-Lite grounding review."
        ),
        sub_agents=[fanout, synthesizer, grounding_critic],
    )
