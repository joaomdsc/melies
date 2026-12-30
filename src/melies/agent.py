"""ADK CLI discovery entrypoint (`adk web src`, `adk run src/melies`, `adk eval`)."""

from __future__ import annotations

from melies.agents.app_factory import build_melies_app
from melies.config.secrets import create_secret_provider, export_gemini_api_key
from melies.config.settings import get_settings
from melies.observability.logging import configure_logging
from melies.observability.tracing import configure_tracing

_settings = get_settings()
export_gemini_api_key(create_secret_provider(_settings))
configure_tracing(_settings)
configure_logging(_settings)

app = build_melies_app(_settings)
root_agent = app.root_agent

__all__ = ["app", "root_agent"]
