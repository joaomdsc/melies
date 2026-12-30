"""Pydantic v2 contracts for FastAPI REST & SSE endpoints shared by Web UI and TUI."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from melies.schemas.cinema import OutingRecord
from melies.schemas.profile import MemoryNote, UserProfile


class ChatRequest(BaseModel):
    """Payload submitted to `POST /api/v1/chat/stream`."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    user_id: str = Field(default="default", min_length=1, max_length=64)
    session_id: str | None = Field(default=None, max_length=128)
    message: str = Field(..., min_length=1, max_length=4000)


class ConfirmRequest(BaseModel):
    """Payload submitted to `POST /api/v1/confirm` to resume an ADK HITL gate."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    user_id: str = Field(default="default", min_length=1, max_length=64)
    session_id: str = Field(..., min_length=1, max_length=128)
    confirmation_id: str = Field(..., min_length=1, max_length=128)
    approved: bool
    payload: dict[str, Any] = Field(default_factory=dict)


class ClientConfigResponse(BaseModel):
    """Safe frontend bootstrap configuration (never exposes server-only API keys)."""

    maps_provider: Literal["google", "leaflet"]
    google_maps_js_api_key: str | None = None
    data_mode: str


class UserProfileResponse(BaseModel):
    """Sanitized user preferences, memories, and saved outings for UI display."""

    profile: UserProfile
    recent_memories: list[MemoryNote] = Field(default_factory=list)
    saved_outings: list[OutingRecord] = Field(default_factory=list)


class HealthResponse(BaseModel):
    """Liveness check payload."""

    status: Literal["ok"] = "ok"
    version: str


class ReadinessResponse(BaseModel):
    """Readiness check payload confirming persistent storage connectivity."""

    status: Literal["ready", "degraded"]
    storage: str
    data_mode: str


class SSEEventEnvelope(BaseModel):
    """Typed envelope serialized onto the FastAPI Server-Sent Events stream."""

    event: Literal[
        "session_init",
        "token",
        "map_update",
        "confirmation_required",
        "outing_created",
        "done",
        "error",
    ]
    data: dict[str, Any]
