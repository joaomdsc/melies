"""ADK App and Runner factory wiring compaction, resumability, observability, and guardrails."""

from __future__ import annotations

from google.adk.apps.app import App, EventsCompactionConfig, ResumabilityConfig
from google.adk.apps.llm_event_summarizer import LlmEventSummarizer
from google.adk.runners import Runner
from google.adk.sessions import BaseSessionService

from melies.agents.coordinator import build_melies_coordinator
from melies.config.models import AgentRole, ModelRouter
from melies.config.settings import MeliesSettings
from melies.plugins.guardrails import MeliesGuardrailPlugin, ModelArmorHook
from melies.plugins.observability import ObservabilityPlugin
from melies.privacy.redactor import PIIRedactor, default_redactor


def build_compaction_config(settings: MeliesSettings) -> EventsCompactionConfig:
    """Configure ADK sliding-window and token-threshold event compaction on Flash-Lite."""
    router = ModelRouter(settings)
    summarizer = LlmEventSummarizer(llm=router.adk_model_for(AgentRole.HISTORY_SUMMARIZER))
    return EventsCompactionConfig(
        compaction_interval=settings.compaction_interval,
        overlap_size=settings.compaction_overlap_size,
        token_threshold=settings.compaction_token_threshold,
        event_retention_size=settings.compaction_event_retention_size,
        summarizer=summarizer,
    )


def build_melies_app(
    settings: MeliesSettings,
    *,
    redactor: PIIRedactor | None = None,
    model_armor_hook: ModelArmorHook | None = None,
) -> App:
    """Assemble the complete ADK `App` with multi-agent graph, compaction, HITL & plugins."""
    active_redactor = redactor or default_redactor()
    root_agent = build_melies_coordinator(settings)
    compaction_config = build_compaction_config(settings)

    return App(
        name=settings.app_name,
        root_agent=root_agent,
        plugins=[
            ObservabilityPlugin(redactor=active_redactor),
            MeliesGuardrailPlugin(
                settings=settings,
                redactor=active_redactor,
                model_armor_hook=model_armor_hook,
            ),
        ],
        events_compaction_config=compaction_config,
        resumability_config=ResumabilityConfig(is_resumable=True),
    )


def build_melies_runner(
    settings: MeliesSettings,
    *,
    session_service: BaseSessionService,
    redactor: PIIRedactor | None = None,
    model_armor_hook: ModelArmorHook | None = None,
) -> Runner:
    """Build an ADK `Runner` combining the Melies `App` with persistent session storage."""
    app = build_melies_app(
        settings,
        redactor=redactor,
        model_armor_hook=model_armor_hook,
    )
    return Runner(
        app=app,
        session_service=session_service,
        auto_create_session=True,
    )
