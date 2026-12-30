"""Tool runtime container, schema contract metadata, and guided error builders."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from melies.config.secrets import SecretProvider, create_secret_provider
from melies.config.settings import MeliesSettings, get_settings
from melies.data.catalog import ParisCatalog, get_catalog
from melies.privacy.redactor import PIIRedactor, default_redactor
from melies.schemas.common import ToolError
from melies.storage import StorageBackend, create_storage_backend
from melies.tools._clients import ExternalAPIClients, ExternalAPIError

_F = TypeVar("_F", bound=Callable[..., Any])


@dataclass
class ToolRuntime:
    """Shared dependency container injected into Melies ADK tools."""

    settings: MeliesSettings
    secret_provider: SecretProvider
    catalog: ParisCatalog
    storage: StorageBackend
    redactor: PIIRedactor
    http_clients: ExternalAPIClients
    _storage_initialized: bool = False
    _init_lock: asyncio.Lock | None = None

    async def ensure_storage(self) -> StorageBackend:
        """Lazily initialize the configured `StorageBackend` on first async tool access."""
        if self._storage_initialized:
            return self.storage
        if self._init_lock is None:
            self._init_lock = asyncio.Lock()
        async with self._init_lock:
            if not self._storage_initialized:
                await self.storage.initialize()
                self._storage_initialized = True
        return self.storage

    async def close(self) -> None:
        """Cleanly close HTTP and storage resources."""
        await self.http_clients.close()
        if self._storage_initialized:
            await self.storage.close()
            self._storage_initialized = False


_ACTIVE_RUNTIME: ToolRuntime | None = None


def create_tool_runtime(
    settings: MeliesSettings | None = None,
    *,
    storage: StorageBackend | None = None,
    secret_provider: SecretProvider | None = None,
    catalog: ParisCatalog | None = None,
    redactor: PIIRedactor | None = None,
    http_clients: ExternalAPIClients | None = None,
    storage_initialized: bool = False,
) -> ToolRuntime:
    """Build a `ToolRuntime` with sensible defaults for FastAPI, ADK CLI, or tests."""
    active_settings = settings or get_settings()
    active_secrets = secret_provider or create_secret_provider(active_settings)
    active_catalog = catalog or get_catalog()
    active_storage = storage or create_storage_backend(active_settings)
    active_redactor = redactor or default_redactor()
    active_clients = http_clients or ExternalAPIClients(secret_provider=active_secrets)
    return ToolRuntime(
        settings=active_settings,
        secret_provider=active_secrets,
        catalog=active_catalog,
        storage=active_storage,
        redactor=active_redactor,
        http_clients=active_clients,
        _storage_initialized=storage_initialized,
    )


def set_tool_runtime(runtime: ToolRuntime) -> None:
    """Register the active `ToolRuntime` used by all Melies ADK tools."""
    global _ACTIVE_RUNTIME
    _ACTIVE_RUNTIME = runtime


def get_tool_runtime() -> ToolRuntime:
    """Return the active `ToolRuntime`, lazily creating a default one if unset."""
    global _ACTIVE_RUNTIME
    if _ACTIVE_RUNTIME is None:
        _ACTIVE_RUNTIME = create_tool_runtime()
    return _ACTIVE_RUNTIME


def reset_tool_runtime() -> None:
    """Clear the module-level runtime singleton (used in test teardown)."""
    global _ACTIVE_RUNTIME
    _ACTIVE_RUNTIME = None


def tool_contract(
    *,
    input_schema: type[BaseModel],
    output_schema: type[BaseModel],
    requires_hitl: bool = False,
) -> Callable[[_F], _F]:
    """Attach explicit Pydantic v2 JSON schema contract metadata to an ADK tool function."""

    def _decorator(fn: _F) -> _F:
        fn_obj: Any = fn
        fn_obj.__tool_input_schema__ = input_schema
        fn_obj.__tool_output_schema__ = output_schema
        fn_obj.__tool_requires_hitl__ = requires_hitl
        return fn

    return _decorator


def validation_tool_error(exc: ValidationError, *, recovery_hint: str) -> dict[str, Any]:
    """Convert a Pydantic `ValidationError` into a guided `ToolError` dict."""
    issues = "; ".join(
        f"{'.'.join(str(loc) for loc in err['loc']) or 'input'}: {err['msg']}"
        for err in exc.errors()[:3]
    )
    return ToolError(
        error_code="INVALID_TOOL_INPUT",
        message=f"Invalid tool arguments: {issues}",
        retryable=True,
        recovery_instruction=recovery_hint,
    ).model_dump(mode="json")


def api_tool_error(exc: ExternalAPIError) -> dict[str, Any]:
    """Convert an `ExternalAPIError` into a guided `ToolError` dict."""
    return ToolError(
        error_code=exc.error_code,
        message=exc.message,
        retryable=exc.retryable,
        recovery_instruction=exc.recovery_instruction,
    ).model_dump(mode="json")


def make_tool_error(
    *,
    error_code: str,
    message: str,
    retryable: bool,
    recovery_instruction: str,
) -> dict[str, Any]:
    """Construct a serialized `ToolError` dictionary."""
    return ToolError(
        error_code=error_code,
        message=message,
        retryable=retryable,
        recovery_instruction=recovery_instruction,
    ).model_dump(mode="json")
