"""Unit tests verifying Melies multi-agent ADK topology, model routing, and constitution."""

from __future__ import annotations

from google.adk.agents import (
    BaseAgent,
    LlmAgent,
    ParallelAgent,  # ty: ignore[deprecated]
    SequentialAgent,  # ty: ignore[deprecated]
)

from melies.agents import build_melies_app, build_melies_coordinator
from melies.config.settings import MeliesSettings


def _collect_agents(root: BaseAgent) -> list[BaseAgent]:
    found: list[BaseAgent] = [root]
    for child in root.sub_agents:
        found.extend(_collect_agents(child))
    return found


def test_multi_agent_topology_and_strategic_model_tiers(
    fixture_settings: MeliesSettings,
) -> None:
    coordinator = build_melies_coordinator(fixture_settings)
    assert isinstance(coordinator, LlmAgent)
    assert coordinator.name == "melies_coordinator"
    assert coordinator.model == fixture_settings.model_pro

    sub_by_name = {agent.name: agent for agent in coordinator.sub_agents}
    assert set(sub_by_name.keys()) == {
        "movie_history_agent",
        "paris_scene_agent",
        "paris_geography_agent",
        "outing_planner_pipeline",
    }

    # Verify 3 domain specialists use Flash tier
    for specialist_name in ("movie_history_agent", "paris_scene_agent", "paris_geography_agent"):
        spec = sub_by_name[specialist_name]
        assert isinstance(spec, LlmAgent)
        assert spec.model == fixture_settings.model_flash
        assert len(spec.tools) >= 3

    # Verify SequentialAgent outing planner pipeline
    pipeline = sub_by_name["outing_planner_pipeline"]
    assert isinstance(pipeline, SequentialAgent)  # ty: ignore[deprecated]
    assert [a.name for a in pipeline.sub_agents] == [
        "outing_research_fanout",
        "itinerary_synthesizer_agent",
        "grounding_critic_agent",
    ]

    fanout, synthesizer, critic = pipeline.sub_agents
    assert isinstance(fanout, ParallelAgent)  # ty: ignore[deprecated]
    assert [b.name for b in fanout.sub_agents] == [
        "history_research_branch",
        "scene_research_branch",
        "geography_research_branch",
    ]
    for branch, expected_key in zip(
        fanout.sub_agents,
        ("research_history", "research_scene", "research_geography"),
        strict=True,
    ):
        assert isinstance(branch, LlmAgent)
        assert branch.model == fixture_settings.model_flash
        assert branch.output_key == expected_key

    assert isinstance(synthesizer, LlmAgent)
    assert synthesizer.model == fixture_settings.model_pro
    assert synthesizer.output_key == "draft_itinerary"

    assert isinstance(critic, LlmAgent)
    assert critic.model == fixture_settings.model_lite

    # Every agent in the tree must have a unique name & every LlmAgent inherits constitution
    all_agents = _collect_agents(coordinator)
    names = [a.name for a in all_agents]
    assert len(names) == len(set(names))

    for agent in all_agents:
        if isinstance(agent, LlmAgent):
            instr = str(agent.instruction)
            assert "MELIES CONSTITUTION" in instr
            assert "VOSTFR" in instr
            assert "Human-in-the-Loop" in instr


def test_adk_cli_entrypoint_exports_app_and_root_agent(
    fixture_settings: MeliesSettings,
) -> None:
    import melies.agent as agent_mod

    assert agent_mod.app.name == "melies"
    assert agent_mod.root_agent is not None
    assert agent_mod.root_agent.name == "melies_coordinator"
    assert agent_mod.app.root_agent is agent_mod.root_agent

    built = build_melies_app(fixture_settings)
    assert built.root_agent is not None
    assert built.root_agent.name == "melies_coordinator"
