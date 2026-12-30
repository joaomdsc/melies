"""Strategic 3-tier Gemini model routing for Melies agents and background tasks."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from google.adk.models import Gemini

from melies.config.settings import MeliesSettings


class ModelTier(StrEnum):
    """Capability and cost tiers for strategic Gemini model selection."""

    PRO = "pro"
    FLASH = "flash"
    LITE = "lite"


class AgentRole(StrEnum):
    """Named agent and background-task roles mapped to model tiers."""

    # Pro tier: root orchestration and complex multi-constraint itinerary synthesis
    COORDINATOR = "melies_coordinator"
    ITINERARY_SYNTHESIZER = "itinerary_synthesizer_agent"

    # Flash tier: fast domain specialists & parallel research branches
    MOVIE_HISTORY = "movie_history_agent"
    PARIS_SCENE = "paris_scene_agent"
    PARIS_WEB_SEARCH = "paris_web_search_agent"
    PARIS_GEOGRAPHY = "paris_geography_agent"
    RESEARCH_HISTORY_BRANCH = "history_research_branch"
    RESEARCH_SCENE_BRANCH = "scene_research_branch"
    RESEARCH_GEOGRAPHY_BRANCH = "geography_research_branch"

    # Flash-Lite tier: high-frequency background compaction, memory & self-eval
    GROUNDING_CRITIC = "grounding_critic_agent"
    HISTORY_SUMMARIZER = "history_compaction_summarizer"
    MEMORY_CONSOLIDATOR = "async_memory_consolidator"
    GUARDRAIL_EVALUATOR = "guardrail_self_evaluator"


ROLE_TO_TIER: dict[AgentRole, ModelTier] = {
    AgentRole.COORDINATOR: ModelTier.PRO,
    AgentRole.ITINERARY_SYNTHESIZER: ModelTier.PRO,
    AgentRole.MOVIE_HISTORY: ModelTier.FLASH,
    AgentRole.PARIS_SCENE: ModelTier.FLASH,
    AgentRole.PARIS_WEB_SEARCH: ModelTier.FLASH,
    AgentRole.PARIS_GEOGRAPHY: ModelTier.FLASH,
    AgentRole.RESEARCH_HISTORY_BRANCH: ModelTier.FLASH,
    AgentRole.RESEARCH_SCENE_BRANCH: ModelTier.FLASH,
    AgentRole.RESEARCH_GEOGRAPHY_BRANCH: ModelTier.FLASH,
    AgentRole.GROUNDING_CRITIC: ModelTier.LITE,
    AgentRole.HISTORY_SUMMARIZER: ModelTier.LITE,
    AgentRole.MEMORY_CONSOLIDATOR: ModelTier.LITE,
    AgentRole.GUARDRAIL_EVALUATOR: ModelTier.LITE,
}


@dataclass(frozen=True, slots=True)
class ModelRouteDecision:
    """Resolved model routing metadata for observability and ADK instantiation."""

    role: AgentRole
    tier: ModelTier
    model_name: str
    rationale: str


_TIER_RATIONALES: dict[ModelTier, str] = {
    ModelTier.PRO: "High-reasoning tier for orchestration and multi-constraint itinerary planning.",
    ModelTier.FLASH: "Balanced low-latency workhorse tier for domain specialists and tool calling.",
    ModelTier.LITE: "Cost-optimized fast tier for compaction, memory extraction, and self-eval.",
}


class ModelRouter:
    """Resolves the optimal Gemini model identifier for each Melies role.

    Model identifiers are driven exclusively by `MeliesSettings` so deployments can
    track newer Gemini releases via environment configuration without code changes.
    """

    def __init__(self, settings: MeliesSettings) -> None:
        self._tier_models: dict[ModelTier, str] = {
            ModelTier.PRO: settings.model_pro,
            ModelTier.FLASH: settings.model_flash,
            ModelTier.LITE: settings.model_lite,
        }

    def tier_for(self, role: AgentRole) -> ModelTier:
        """Return the configured `ModelTier` for an `AgentRole`."""
        return ROLE_TO_TIER[role]

    def model_for_tier(self, tier: ModelTier) -> str:
        """Return the Gemini model name string assigned to `tier`."""
        return self._tier_models[tier]

    def resolve(self, role: AgentRole) -> ModelRouteDecision:
        """Resolve a complete `ModelRouteDecision` for `role`."""
        tier = self.tier_for(role)
        return ModelRouteDecision(
            role=role,
            tier=tier,
            model_name=self._tier_models[tier],
            rationale=_TIER_RATIONALES[tier],
        )

    def model_name_for(self, role: AgentRole) -> str:
        """Return the resolved Gemini model name string for `role`."""
        return self.resolve(role).model_name

    def adk_model_for(self, role: AgentRole) -> Gemini:
        """Instantiate an ADK `Gemini` wrapper for `role` without deprecated sampling kwargs."""
        return Gemini(model=self.model_name_for(role))

    def routing_table(self) -> dict[str, dict[str, str]]:
        """Return an auditable summary of all role-to-model mappings."""
        return {
            role.value: {
                "tier": self.tier_for(role).value,
                "model": self.model_name_for(role),
            }
            for role in AgentRole
        }
