"""Unit tests verifying ADK EventsCompactionConfig, ResumabilityConfig, and plugin wiring."""

from __future__ import annotations

from google.adk.apps.llm_event_summarizer import LlmEventSummarizer

from melies.agents import build_compaction_config, build_melies_app, build_melies_runner
from melies.config.settings import MeliesSettings
from melies.storage import MeliesSessionService, SQLiteStorageBackend


def test_compaction_config_uses_flash_lite_summarizer_and_thresholds(
    fixture_settings: MeliesSettings,
) -> None:
    config = build_compaction_config(fixture_settings)

    assert config.compaction_interval == fixture_settings.compaction_interval
    assert config.overlap_size == fixture_settings.compaction_overlap_size
    assert config.token_threshold == fixture_settings.compaction_token_threshold
    assert config.event_retention_size == fixture_settings.compaction_event_retention_size
    assert isinstance(config.summarizer, LlmEventSummarizer)
    assert config.summarizer._llm.model == fixture_settings.model_lite


async def test_melies_app_and_runner_wire_compaction_resumability_and_plugins(
    fixture_settings: MeliesSettings,
) -> None:
    app = build_melies_app(fixture_settings)

    assert app.events_compaction_config is not None
    assert app.events_compaction_config.token_threshold == 24_000
    assert app.resumability_config is not None
    assert app.resumability_config.is_resumable is True

    plugin_names = [p.name for p in app.plugins]
    assert plugin_names == ["melies_observability", "melies_guardrails"]

    backend = SQLiteStorageBackend(fixture_settings.sqlite_path)
    await backend.initialize()
    try:
        runner = build_melies_runner(
            fixture_settings,
            session_service=MeliesSessionService(backend),
        )
        assert runner.app_name == fixture_settings.app_name
    finally:
        await backend.close()
