"""Shared pytest fixtures for deterministic offline Melies tests."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from melies.config.settings import (
    DataMode,
    MeliesSettings,
    OtelExporterType,
    SecretBackendType,
    StorageBackendType,
)
from melies.observability.logging import clear_request_context


@pytest.fixture(autouse=True)
def _clean_logging_context() -> Iterator[None]:
    """Ensure structlog contextvars never bleed across tests."""
    clear_request_context()
    yield
    clear_request_context()


@pytest.fixture
def fixture_settings(tmp_path: Path) -> MeliesSettings:
    """Return deterministic offline settings backed by a temporary SQLite path."""
    return MeliesSettings(
        _env_file=None,  # type: ignore[call-arg]
        MELIES_ENV="test",
        MELIES_DATA_MODE=DataMode.FIXTURE,
        MELIES_STORAGE_BACKEND=StorageBackendType.SQLITE,
        MELIES_SQLITE_PATH=tmp_path / "melies_test.db",
        MELIES_SECRET_BACKEND=SecretBackendType.ENV,
        MELIES_OTEL_EXPORTER=OtelExporterType.MEMORY,
    )
