"""Configuration, strategic model routing, and secret management for Melies."""

from melies.config.models import AgentRole, ModelRouter, ModelTier
from melies.config.secrets import (
    EnvSecretProvider,
    GCPSecretManagerProvider,
    SecretKey,
    SecretProvider,
    SecretResolutionError,
    create_secret_provider,
    export_gemini_api_key,
)
from melies.config.settings import (
    DataMode,
    MeliesSettings,
    OtelExporterType,
    SecretBackendType,
    StorageBackendType,
    get_settings,
)

__all__ = [
    "AgentRole",
    "DataMode",
    "EnvSecretProvider",
    "GCPSecretManagerProvider",
    "MeliesSettings",
    "ModelRouter",
    "ModelTier",
    "OtelExporterType",
    "SecretBackendType",
    "SecretKey",
    "SecretProvider",
    "SecretResolutionError",
    "StorageBackendType",
    "create_secret_provider",
    "export_gemini_api_key",
    "get_settings",
]
