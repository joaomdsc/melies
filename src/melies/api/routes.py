"""FastAPI REST and SSE routes shared by the Melies Web UI and Textual TUI."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from sse_starlette.sse import EventSourceResponse

from melies import __version__
from melies.api.rate_limit import SlidingWindowRateLimiter
from melies.api.runtime import MeliesChatRuntime
from melies.config.secrets import SecretKey
from melies.observability.logging import bind_request_context, clear_request_context
from melies.schemas.api import (
    ChatRequest,
    ClientConfigResponse,
    ConfirmRequest,
    HealthResponse,
    ReadinessResponse,
    UserProfileResponse,
)
from melies.schemas.profile import UserProfile


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _enforce_rate_limit(request: Request, limiter: SlidingWindowRateLimiter) -> None:
    allowed, retry_after = limiter.check(_client_ip(request))
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Rate limit exceeded. Please wait before sending another cinema query.",
            headers={"Retry-After": str(retry_after)},
        )


def build_router(
    *,
    runtime: MeliesChatRuntime,
    rate_limiter: SlidingWindowRateLimiter,
) -> APIRouter:
    """Create the Melies FastAPI router with health, config, SSE chat, HITL, profile & .ics."""
    router = APIRouter()

    @router.get("/healthz", response_model=HealthResponse)
    async def healthz() -> HealthResponse:
        return HealthResponse(status="ok", version=__version__)

    @router.get("/readyz", response_model=ReadinessResponse)
    async def readyz(response: Response) -> ReadinessResponse:
        await runtime.start()
        ok = await runtime.tool_runtime.storage.healthcheck()
        if not ok:
            response.status_code = 503
        return ReadinessResponse(
            status="ready" if ok else "degraded",
            storage=runtime.settings.storage_backend.value,
            data_mode=runtime.settings.data_mode.value,
        )

    @router.get("/api/v1/config", response_model=ClientConfigResponse)
    async def client_config() -> ClientConfigResponse:
        # Only expose the browser-restricted Google Maps JS key (never server API keys)
        maps_js_key = runtime.tool_runtime.secret_provider.get_secret(
            SecretKey.GOOGLE_MAPS_JS_API_KEY
        )
        return ClientConfigResponse(
            maps_provider="google" if maps_js_key else "leaflet",
            google_maps_js_api_key=maps_js_key,
            data_mode=runtime.settings.data_mode.value,
        )

    @router.post("/api/v1/chat/stream")
    async def chat_stream(payload: ChatRequest, request: Request) -> EventSourceResponse:
        _enforce_rate_limit(request, rate_limiter)
        request_id = request.headers.get("x-request-id") or f"req-{uuid.uuid4().hex[:12]}"

        async def _event_generator() -> AsyncIterator[dict[str, Any]]:
            bind_request_context(
                request_id=request_id,
                session_id=payload.session_id,
                user_id=payload.user_id,
            )
            try:
                async for env in runtime.stream_chat(
                    user_id=payload.user_id,
                    message=payload.message,
                    session_id=payload.session_id,
                ):
                    yield {"event": env.event, "data": json.dumps(env.data)}
            finally:
                clear_request_context()

        return EventSourceResponse(_event_generator())

    @router.post("/api/v1/confirm")
    async def confirm_action(payload: ConfirmRequest, request: Request) -> EventSourceResponse:
        _enforce_rate_limit(request, rate_limiter)
        request_id = request.headers.get("x-request-id") or f"req-{uuid.uuid4().hex[:12]}"

        async def _event_generator() -> AsyncIterator[dict[str, Any]]:
            bind_request_context(
                request_id=request_id,
                session_id=payload.session_id,
                user_id=payload.user_id,
            )
            try:
                async for env in runtime.stream_confirm(
                    user_id=payload.user_id,
                    session_id=payload.session_id,
                    confirmation_id=payload.confirmation_id,
                    approved=payload.approved,
                    payload=payload.payload,
                ):
                    yield {"event": env.event, "data": json.dumps(env.data)}
            finally:
                clear_request_context()

        return EventSourceResponse(_event_generator())

    @router.get("/api/v1/profiles/{user_id}", response_model=UserProfileResponse)
    async def get_profile(user_id: str) -> UserProfileResponse:
        await runtime.start()
        storage = runtime.tool_runtime.storage
        profile = await storage.get_user_profile(user_id) or UserProfile(user_id=user_id)
        memories = await storage.list_memory_notes(user_id=user_id, limit=15)
        outings = await storage.list_outings(user_id=user_id, limit=15)
        return UserProfileResponse(
            profile=profile,
            recent_memories=memories,
            saved_outings=outings,
        )

    @router.get("/api/v1/outings/{outing_id}.ics")
    async def download_outing_ics(outing_id: str) -> Response:
        await runtime.start()
        fetched = await runtime.tool_runtime.storage.get_outing(outing_id)
        if fetched is None:
            raise HTTPException(status_code=404, detail=f"Outing '{outing_id}' not found.")
        _, ics_content = fetched
        return Response(
            content=ics_content,
            media_type="text/calendar; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{outing_id}.ics"',
            },
        )

    return router
