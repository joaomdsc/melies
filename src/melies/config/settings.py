"""Typed application settings for Melies using Pydantic Settings."""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class DataMode(StrEnum):
    """Runtime data-sourcing strategy for cinema, TMDB, and Maps tools."""

    LIVE = "live"
    HYBRID = "hybrid"
    FIXTURE = "fixture"


class StorageBackendType(StrEnum):
    """Persistent storage backend for ADK sessions, profiles, and outings."""

    SQLITE = "sqlite"
    FIRESTORE = "firestore"


class SecretBackendType(StrEnum):
    """Backend used to resolve API keys and runtime credentials."""

    ENV = "env"
    GCP_SECRET_MANAGER = "gcp_secret_manager"  # noqa: S105


class OtelExporterType(StrEnum):
    """OpenTelemetry span exporter target."""

    NONE = "none"
    MEMORY = "memory"
    CONSOLE = "console"
    OTLP = "otlp"
    CLOUD_TRACE = "cloud_trace"


class MeliesSettings(BaseSettings):
    """Central configuration for the Melies multi-agent system.

    Values load from environment variables (injected via Cloud Run Secret Manager
    or container env in production) and an optional local `.env` file during
    development. API keys are stored as `SecretStr` to prevent accidental logging.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Application identity
    app_name: str = Field(default="melies", alias="MELIES_APP_NAME")
    environment: str = Field(default="local", alias="MELIES_ENV")

    # Data & storage
    data_mode: DataMode = Field(default=DataMode.HYBRID, alias="MELIES_DATA_MODE")
    storage_backend: StorageBackendType = Field(
        default=StorageBackendType.SQLITE,
        alias="MELIES_STORAGE_BACKEND",
    )
    sqlite_path: Path = Field(default=Path("data/melies.db"), alias="MELIES_SQLITE_PATH")
    gcp_project_id: str | None = Field(default=None, alias="MELIES_GCP_PROJECT_ID")
    firestore_database: str = Field(default="(default)", alias="MELIES_FIRESTORE_DATABASE")

    # Secret management
    secret_backend: SecretBackendType = Field(
        default=SecretBackendType.ENV,
        alias="MELIES_SECRET_BACKEND",
    )

    # 3-tier strategic Gemini model routing
    model_pro: str = Field(default="gemini-pro-latest", alias="MELIES_MODEL_PRO")
    model_flash: str = Field(default="gemini-flash-latest", alias="MELIES_MODEL_FLASH")
    model_lite: str = Field(default="gemini-flash-lite-latest", alias="MELIES_MODEL_LITE")

    # API keys (mounted from Secret Manager on Cloud Run or local .env)
    gemini_api_key: SecretStr | None = Field(default=None, alias="GEMINI_API_KEY")
    tmdb_api_key: SecretStr | None = Field(default=None, alias="TMDB_API_KEY")
    google_maps_api_key: SecretStr | None = Field(default=None, alias="GOOGLE_MAPS_API_KEY")
    google_maps_js_api_key: SecretStr | None = Field(default=None, alias="GOOGLE_MAPS_JS_API_KEY")

    # Observability & tracing
    log_level: str = Field(default="INFO", alias="MELIES_LOG_LEVEL")
    otel_exporter: OtelExporterType = Field(
        default=OtelExporterType.NONE,
        alias="MELIES_OTEL_EXPORTER",
    )
    otel_otlp_endpoint: str | None = Field(
        default=None,
        alias="MELIES_OTEL_OTLP_ENDPOINT",
    )

    # Context compaction
    compaction_interval: int = Field(default=4, ge=1, alias="MELIES_COMPACTION_INTERVAL")
    compaction_overlap_size: int = Field(default=1, ge=0, alias="MELIES_COMPACTION_OVERLAP")
    compaction_token_threshold: int = Field(
        default=24_000,
        ge=1_000,
        alias="MELIES_COMPACTION_TOKEN_THRESHOLD",
    )
    compaction_event_retention_size: int = Field(
        default=4,
        ge=1,
        alias="MELIES_COMPACTION_RETENTION",
    )

    # Guardrails, budgets & abuse protection
    max_input_chars: int = Field(default=4_000, ge=100, alias="MELIES_MAX_INPUT_CHARS")
    max_turns_per_session: int = Field(default=40, ge=1, alias="MELIES_MAX_TURNS_PER_SESSION")
    max_tokens_per_session: int = Field(
        default=150_000,
        ge=1_000,
        alias="MELIES_MAX_TOKENS_PER_SESSION",
    )
    max_tool_calls_per_turn: int = Field(default=12, ge=1, alias="MELIES_MAX_TOOL_CALLS_PER_TURN")
    rate_limit_rpm: int = Field(default=20, ge=1, alias="MELIES_RATE_LIMIT_RPM")
    enable_model_armor: bool = Field(default=False, alias="MELIES_ENABLE_MODEL_ARMOR")
    model_armor_template: str | None = Field(default=None, alias="MELIES_MODEL_ARMOR_TEMPLATE")

    @model_validator(mode="after")
    def _validate_backend_dependencies(self) -> MeliesSettings:
        if self.secret_backend == SecretBackendType.GCP_SECRET_MANAGER and not self.gcp_project_id:
            msg = "MELIES_GCP_PROJECT_ID is required when MELIES_SECRET_BACKEND=gcp_secret_manager."
            raise ValueError(msg)
        if self.enable_model_armor and not self.model_armor_template:
            msg = "MELIES_MODEL_ARMOR_TEMPLATE is required when MELIES_ENABLE_MODEL_ARMOR=true."
            raise ValueError(msg)
        return self


@lru_cache(maxsize=1)
def get_settings() -> MeliesSettings:
    """Return a cached singleton `MeliesSettings` instance."""
    return MeliesSettings()
