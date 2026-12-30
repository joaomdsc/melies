"""Unit tests for MeliesSettings validation and 3-tier Strategic Model Routing."""

from __future__ import annotations

import pytest
from google.adk.models import Gemini
from pydantic import ValidationError

from melies.config.models import AgentRole, ModelRouter, ModelTier
from melies.config.settings import MeliesSettings, SecretBackendType


def test_default_three_tier_model_routing(fixture_settings: MeliesSettings) -> None:
    router = ModelRouter(fixture_settings)

    # Pro tier: root orchestration and multi-constraint itinerary synthesis
    assert router.tier_for(AgentRole.COORDINATOR) == ModelTier.PRO
    assert router.tier_for(AgentRole.ITINERARY_SYNTHESIZER) == ModelTier.PRO
    assert router.model_name_for(AgentRole.COORDINATOR) == fixture_settings.model_pro

    # Flash tier: domain specialists & parallel research branches
    for flash_role in (
        AgentRole.MOVIE_HISTORY,
        AgentRole.PARIS_SCENE,
        AgentRole.PARIS_WEB_SEARCH,
        AgentRole.PARIS_GEOGRAPHY,
        AgentRole.RESEARCH_HISTORY_BRANCH,
        AgentRole.RESEARCH_SCENE_BRANCH,
        AgentRole.RESEARCH_GEOGRAPHY_BRANCH,
    ):
        assert router.tier_for(flash_role) == ModelTier.FLASH
        assert router.model_name_for(flash_role) == fixture_settings.model_flash

    # Flash-Lite tier: high-frequency compaction, memory consolidation & self-eval
    for lite_role in (
        AgentRole.GROUNDING_CRITIC,
        AgentRole.HISTORY_SUMMARIZER,
        AgentRole.MEMORY_CONSOLIDATOR,
        AgentRole.GUARDRAIL_EVALUATOR,
    ):
        assert router.tier_for(lite_role) == ModelTier.LITE
        assert router.model_name_for(lite_role) == fixture_settings.model_lite


def test_custom_model_overrides_via_settings() -> None:
    settings = MeliesSettings(
        _env_file=None,  # type: ignore[call-arg]
        MELIES_MODEL_PRO="gemini-pro-custom",
        MELIES_MODEL_FLASH="gemini-flash-custom",
        MELIES_MODEL_LITE="gemini-lite-custom",
    )
    router = ModelRouter(settings)

    decision = router.resolve(AgentRole.COORDINATOR)
    assert decision.model_name == "gemini-pro-custom"
    assert decision.tier == ModelTier.PRO
    assert decision.rationale

    assert router.model_name_for(AgentRole.PARIS_SCENE) == "gemini-flash-custom"
    assert router.model_name_for(AgentRole.HISTORY_SUMMARIZER) == "gemini-lite-custom"

    adk_model = router.adk_model_for(AgentRole.GROUNDING_CRITIC)
    assert isinstance(adk_model, Gemini)
    assert adk_model.model == "gemini-lite-custom"


def test_routing_table_covers_every_agent_role(fixture_settings: MeliesSettings) -> None:
    table = ModelRouter(fixture_settings).routing_table()
    assert set(table.keys()) == {role.value for role in AgentRole}
    for entry in table.values():
        assert entry["tier"] in {tier.value for tier in ModelTier}
        assert entry["model"]


def test_settings_reject_gcp_secret_manager_without_project_id() -> None:
    with pytest.raises(ValidationError, match="MELIES_GCP_PROJECT_ID"):
        MeliesSettings(
            _env_file=None,  # type: ignore[call-arg]
            MELIES_SECRET_BACKEND=SecretBackendType.GCP_SECRET_MANAGER,
            MELIES_GCP_PROJECT_ID=None,
        )


def test_settings_reject_model_armor_without_template() -> None:
    with pytest.raises(ValidationError, match="MELIES_MODEL_ARMOR_TEMPLATE"):
        MeliesSettings(
            _env_file=None,  # type: ignore[call-arg]
            MELIES_ENABLE_MODEL_ARMOR=True,
            MELIES_MODEL_ARMOR_TEMPLATE=None,
        )
