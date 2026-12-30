"""Secure secret resolution supporting Cloud Run Secret Manager and local .env."""

from __future__ import annotations

import os
from enum import StrEnum
from typing import Any, Protocol

from pydantic import SecretStr

from melies.config.settings import MeliesSettings, SecretBackendType


class SecretKey(StrEnum):
    """Canonical runtime secret identifiers and their GCP Secret Manager names."""

    GEMINI_API_KEY = "GEMINI_API_KEY"
    TMDB_API_KEY = "TMDB_API_KEY"
    GOOGLE_MAPS_API_KEY = "GOOGLE_MAPS_API_KEY"
    GOOGLE_MAPS_JS_API_KEY = "GOOGLE_MAPS_JS_API_KEY"

    @property
    def gcp_secret_id(self) -> str:
        """Return the Terraform-provisioned Secret Manager resource ID."""
        return {
            SecretKey.GEMINI_API_KEY: "melies-gemini-api-key",
            SecretKey.TMDB_API_KEY: "melies-tmdb-api-key",
            SecretKey.GOOGLE_MAPS_API_KEY: "melies-google-maps-api-key",
            SecretKey.GOOGLE_MAPS_JS_API_KEY: "melies-google-maps-js-api-key",
        }[self]


class SecretResolutionError(RuntimeError):
    """Raised when a required secret cannot be retrieved securely."""

    def __init__(self, key: SecretKey, reason: str) -> None:
        self.key = key
        super().__init__(f"Failed to resolve secret '{key.value}': {reason}")


class SecretProvider(Protocol):
    """Protocol for retrieving runtime secrets without hardcoding credentials."""

    def get_secret(self, key: SecretKey) -> str | None:
        """Return the secret value if configured, or `None` if unset."""
        ...

    def require_secret(self, key: SecretKey) -> str:
        """Return the secret value or raise `SecretResolutionError` if missing."""
        ...


def _normalize_secret(raw: str | SecretStr | None) -> str | None:
    if raw is None:
        return None
    value = raw.get_secret_value() if isinstance(raw, SecretStr) else raw
    stripped = value.strip()
    return stripped if stripped else None


class EnvSecretProvider:
    """Resolves secrets from environment variables (Cloud Run mounts or local .env).

    On Cloud Run, Terraform injects Secret Manager secrets directly into container
    environment variables via `secret_key_ref`, making environment lookup zero-latency
    while keeping secret values completely outside code, Docker images, and tfstate.
    """

    def __init__(self, settings: MeliesSettings | None = None) -> None:
        self._settings = settings

    def get_secret(self, key: SecretKey) -> str | None:
        """Lookup `key` from process environment first, then typed `MeliesSettings`."""
        env_val = _normalize_secret(os.environ.get(key.value))
        if env_val is not None:
            return env_val
        if self._settings is not None:
            attr_name = key.value.lower()
            settings_val = getattr(self._settings, attr_name, None)
            return _normalize_secret(settings_val)
        return None

    def require_secret(self, key: SecretKey) -> str:
        """Return `key` or raise `SecretResolutionError` with setup guidance."""
        value = self.get_secret(key)
        if value is None:
            raise SecretResolutionError(
                key,
                f"Set environment variable {key.value} or mount Secret Manager secret "
                f"'{key.gcp_secret_id}'.",
            )
        return value

    def __repr__(self) -> str:
        return "EnvSecretProvider(source=env)"


class GCPSecretManagerProvider:
    """Fetches secrets directly from Google Cloud Secret Manager with in-memory caching.

    Intended as a programmatic fallback when Melies runs outside Terraform's Cloud Run
    `secret_key_ref` mounts (for example, via `adk deploy cloud_run` or local GCP dev).
    """

    def __init__(
        self,
        project_id: str,
        *,
        client: Any | None = None,
        fallback_env: EnvSecretProvider | None = None,
    ) -> None:
        if not project_id.strip():
            msg = "project_id must be a non-empty GCP project identifier."
            raise ValueError(msg)
        self._project_id = project_id
        self._client = client
        self._fallback_env = fallback_env
        self._cache: dict[SecretKey, str | None] = {}

    def _get_client(self) -> Any:
        if self._client is None:
            from google.cloud import secretmanager

            self._client = secretmanager.SecretManagerServiceClient()
        return self._client

    def get_secret(self, key: SecretKey) -> str | None:
        """Fetch latest version of `key` from Secret Manager, caching the result."""
        if key in self._cache:
            return self._cache[key]

        resource_name = f"projects/{self._project_id}/secrets/{key.gcp_secret_id}/versions/latest"
        try:
            response = self._get_client().access_secret_version(request={"name": resource_name})
            decoded = response.payload.data.decode("utf-8")
            value = _normalize_secret(decoded)
        except Exception:
            value = self._fallback_env.get_secret(key) if self._fallback_env else None

        self._cache[key] = value
        return value

    def require_secret(self, key: SecretKey) -> str:
        """Return `key` from Secret Manager or raise `SecretResolutionError`."""
        value = self.get_secret(key)
        if value is None:
            raise SecretResolutionError(
                key,
                f"Secret '{key.gcp_secret_id}' not accessible in project '{self._project_id}'.",
            )
        return value

    def clear_cache(self) -> None:
        """Clear cached secrets (e.g., for rotation or tests)."""
        self._cache.clear()

    def __repr__(self) -> str:
        return f"GCPSecretManagerProvider(project_id={self._project_id!r})"


def create_secret_provider(settings: MeliesSettings) -> SecretProvider:
    """Instantiate the configured `SecretProvider` based on `settings.secret_backend`."""
    env_provider = EnvSecretProvider(settings=settings)
    if settings.secret_backend == SecretBackendType.GCP_SECRET_MANAGER:
        if not settings.gcp_project_id:
            msg = "MELIES_GCP_PROJECT_ID is required for GCP Secret Manager."
            raise ValueError(msg)
        return GCPSecretManagerProvider(
            project_id=settings.gcp_project_id,
            fallback_env=env_provider,
        )
    return env_provider


def export_gemini_api_key(provider: SecretProvider) -> bool:
    """Export resolved `GEMINI_API_KEY` into `os.environ` for ADK / `google-genai`.

    `pydantic-settings` reads `.env` into `MeliesSettings` without mutating
    `os.environ`, whereas ADK's `Gemini` model wrapper constructs `genai.Client()`
    from process environment variables. Calling this at startup bridges both
    `.env` local dev and GCP Secret Manager runtime injection cleanly.
    """
    if _normalize_secret(os.environ.get("GEMINI_API_KEY")) or _normalize_secret(
        os.environ.get("GOOGLE_API_KEY")
    ):
        return True
    api_key = provider.get_secret(SecretKey.GEMINI_API_KEY)
    if api_key is None:
        return False
    os.environ["GEMINI_API_KEY"] = api_key
    return True
