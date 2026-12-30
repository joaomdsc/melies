"""HTTP/SSE remote client and `--local` in-process adapter for the Melies Textual TUI."""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator
from typing import Any, Protocol

import httpx

from melies.api.runtime import MeliesChatRuntime
from melies.config.settings import MeliesSettings
from melies.schemas.api import SSEEventEnvelope


class TUIBackendClient(Protocol):
    """Unified streaming backend protocol for remote HTTP/SSE or local in-process TUI runs."""

    @property
    def target_label(self) -> str:
        """Human-readable label for the TUI header/footer."""
        ...

    def stream_chat(
        self,
        *,
        user_id: str,
        message: str,
        session_id: str | None = None,
    ) -> AsyncIterator[SSEEventEnvelope]:
        """Stream SSE envelopes for a user chat turn."""
        ...

    def stream_confirm(
        self,
        *,
        user_id: str,
        session_id: str,
        confirmation_id: str,
        approved: bool,
    ) -> AsyncIterator[SSEEventEnvelope]:
        """Stream SSE envelopes resuming a HITL ToolConfirmation prompt."""
        ...

    async def close(self) -> None:
        """Release underlying connections or runtime resources."""
        ...


class HttpMeliesClient:
    """Streams chat and HITL confirmations over HTTP/SSE from localhost or Cloud Run."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8080",
        *,
        id_token: str | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._id_token = id_token or os.environ.get("MELIES_ID_TOKEN")
        self._external_client = http_client is not None
        headers: dict[str, str] = {"Accept": "text/event-stream"}
        if self._id_token:
            headers["Authorization"] = f"Bearer {self._id_token}"
        self._client = http_client or httpx.AsyncClient(
            base_url=self._base_url,
            headers=headers,
            timeout=httpx.Timeout(120.0, connect=10.0),
        )

    @property
    def target_label(self) -> str:
        return self._base_url

    async def _iter_sse(
        self,
        path: str,
        body: dict[str, Any],
    ) -> AsyncIterator[SSEEventEnvelope]:
        async with self._client.stream("POST", path, json=body) as response:
            response.raise_for_status()
            event_name = "message"
            data_lines: list[str] = []
            async for raw_line in response.aiter_lines():
                line = raw_line.rstrip("\r")
                if line == "":
                    if data_lines:
                        parsed = json.loads("\n".join(data_lines))
                        yield SSEEventEnvelope.model_validate({"event": event_name, "data": parsed})
                        event_name = "message"
                        data_lines = []
                    continue
                if line.startswith("event:"):
                    event_name = line[6:].strip()
                elif line.startswith("data:"):
                    data_lines.append(line[5:].strip())
            if data_lines:
                parsed = json.loads("\n".join(data_lines))
                yield SSEEventEnvelope.model_validate({"event": event_name, "data": parsed})

    async def stream_chat(
        self,
        *,
        user_id: str,
        message: str,
        session_id: str | None = None,
    ) -> AsyncIterator[SSEEventEnvelope]:
        async for env in self._iter_sse(
            "/api/v1/chat/stream",
            {"user_id": user_id, "session_id": session_id, "message": message},
        ):
            yield env

    async def stream_confirm(
        self,
        *,
        user_id: str,
        session_id: str,
        confirmation_id: str,
        approved: bool,
    ) -> AsyncIterator[SSEEventEnvelope]:
        async for env in self._iter_sse(
            "/api/v1/confirm",
            {
                "user_id": user_id,
                "session_id": session_id,
                "confirmation_id": confirmation_id,
                "approved": approved,
                "payload": {},
            },
        ):
            yield env

    async def close(self) -> None:
        if not self._external_client:
            await self._client.aclose()


class LocalMeliesClient:
    """In-process adapter running `MeliesChatRuntime` directly (`melies tui --local`)."""

    def __init__(
        self,
        settings: MeliesSettings,
        *,
        runtime: MeliesChatRuntime | None = None,
    ) -> None:
        self._runtime = runtime or MeliesChatRuntime(settings)
        self._owns_runtime = runtime is None

    @property
    def target_label(self) -> str:
        return f"local ({self._runtime.settings.data_mode.value})"

    async def stream_chat(
        self,
        *,
        user_id: str,
        message: str,
        session_id: str | None = None,
    ) -> AsyncIterator[SSEEventEnvelope]:
        async for env in self._runtime.stream_chat(
            user_id=user_id,
            message=message,
            session_id=session_id,
        ):
            yield env

    async def stream_confirm(
        self,
        *,
        user_id: str,
        session_id: str,
        confirmation_id: str,
        approved: bool,
    ) -> AsyncIterator[SSEEventEnvelope]:
        async for env in self._runtime.stream_confirm(
            user_id=user_id,
            session_id=session_id,
            confirmation_id=confirmation_id,
            approved=approved,
        ):
            yield env

    async def close(self) -> None:
        if self._owns_runtime:
            await self._runtime.shutdown()
