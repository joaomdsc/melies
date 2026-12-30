"""Unit tests for secure secret resolution (env & GCP Secret Manager)."""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from pydantic import SecretStr

from melies.config.secrets import (
    EnvSecretProvider,
    GCPSecretManagerProvider,
    SecretKey,
    SecretResolutionError,
    create_secret_provider,
    export_gemini_api_key,
)
from melies.config.settings import MeliesSettings, SecretBackendType


@dataclass
class _FakePayload:
    data: bytes


@dataclass
class _FakeSecretResponse:
    payload: _FakePayload


class _FakeSecretManagerClient:
    def __init__(self, secrets: dict[str, str]) -> None:
        self._secrets = secrets
        self.calls: list[str] = []

    def access_secret_version(self, request: dict[str, str]) -> _FakeSecretResponse:
        name = request["name"]
        self.calls.append(name)
        if name not in self._secrets:
            raise KeyError(f"Secret not found: {name}")
        return _FakeSecretResponse(payload=_FakePayload(data=self._secrets[name].encode("utf-8")))


def test_env_secret_provider_reads_env_and_strips_blank_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "  test-gemini-value  ")
    monkeypatch.setenv("TMDB_API_KEY", "   ")
    monkeypatch.delenv("GOOGLE_MAPS_API_KEY", raising=False)

    provider = EnvSecretProvider()
    assert provider.get_secret(SecretKey.GEMINI_API_KEY) == "test-gemini-value"
    assert provider.get_secret(SecretKey.TMDB_API_KEY) is None
    assert provider.get_secret(SecretKey.GOOGLE_MAPS_API_KEY) is None

    with pytest.raises(SecretResolutionError, match="melies-tmdb-api-key"):
        provider.require_secret(SecretKey.TMDB_API_KEY)


def test_env_secret_provider_falls_back_to_settings_secret_str(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("TMDB_API_KEY", raising=False)
    settings = MeliesSettings(
        _env_file=None,  # type: ignore[call-arg]
        TMDB_API_KEY=SecretStr("from-settings-tmdb"),
    )
    provider = EnvSecretProvider(settings=settings)
    assert provider.require_secret(SecretKey.TMDB_API_KEY) == "from-settings-tmdb"
    assert "from-settings-tmdb" not in repr(provider)
    assert "from-settings-tmdb" not in repr(settings)


def test_gcp_secret_manager_provider_fetches_caches_and_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "local-fallback-maps-key")
    fake_client = _FakeSecretManagerClient(
        {
            "projects/paris-prod/secrets/melies-gemini-api-key/versions/latest": "sm-gemini-key\n",
        }
    )
    provider = GCPSecretManagerProvider(
        project_id="paris-prod",
        client=fake_client,
        fallback_env=EnvSecretProvider(),
    )

    assert provider.require_secret(SecretKey.GEMINI_API_KEY) == "sm-gemini-key"
    # Second call served from cache without another RPC
    assert provider.require_secret(SecretKey.GEMINI_API_KEY) == "sm-gemini-key"
    assert len(fake_client.calls) == 1

    # Missing secret falls back to env provider if supplied
    assert provider.get_secret(SecretKey.GOOGLE_MAPS_API_KEY) == "local-fallback-maps-key"

    # Missing everywhere raises SecretResolutionError
    monkeypatch.delenv("TMDB_API_KEY", raising=False)
    with pytest.raises(SecretResolutionError, match="melies-tmdb-api-key"):
        provider.require_secret(SecretKey.TMDB_API_KEY)

    provider.clear_cache()
    assert provider.require_secret(SecretKey.GEMINI_API_KEY) == "sm-gemini-key"
    assert len(fake_client.calls) == 4  # initial + maps miss + tmdb miss + post-clear fetch
    assert "sm-gemini-key" not in repr(provider)


def test_create_secret_provider_selects_configured_backend() -> None:
    env_settings = MeliesSettings(
        _env_file=None,  # type: ignore[call-arg]
        MELIES_SECRET_BACKEND=SecretBackendType.ENV,
    )
    assert isinstance(create_secret_provider(env_settings), EnvSecretProvider)

    gcp_settings = MeliesSettings(
        _env_file=None,  # type: ignore[call-arg]
        MELIES_SECRET_BACKEND=SecretBackendType.GCP_SECRET_MANAGER,
        MELIES_GCP_PROJECT_ID="melies-demo-proj",
    )
    assert isinstance(create_secret_provider(gcp_settings), GCPSecretManagerProvider)


def test_export_gemini_api_key_populates_env_from_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)

    settings = MeliesSettings(
        _env_file=None,  # type: ignore[call-arg]
        GEMINI_API_KEY=SecretStr("from-dotenv-gemini-key"),
    )
    provider = EnvSecretProvider(settings=settings)
    assert export_gemini_api_key(provider) is True
    assert os.environ["GEMINI_API_KEY"] == "from-dotenv-gemini-key"

    # Existing env var is preserved rather than overwritten
    monkeypatch.setenv("GEMINI_API_KEY", "existing-env-key")
    assert export_gemini_api_key(provider) is True
    assert os.environ["GEMINI_API_KEY"] == "existing-env-key"

    # Returns False when no key is available anywhere
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    empty_provider = EnvSecretProvider(settings=None)
    assert export_gemini_api_key(empty_provider) is False
