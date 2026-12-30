"""Pydantic v2 schemas for user cinema profiles, memories, and non-sensitive deltas."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, Field

from melies.schemas.common import AudioVersion, PassType


def _utc_now_iso() -> str:
    return datetime.now(tz=UTC).isoformat()


class MemoryCategory(StrEnum):
    """Classification of sanitized episodic preference notes."""

    TASTE = "taste"
    CINEMA_VENUE = "cinema_venue"
    GEOGRAPHY = "geography"
    OUTING_HISTORY = "outing_history"
    GENERAL = "general"


class UserProfile(BaseModel):
    """Persistent preference profile for a named Melies user (PII-free)."""

    user_id: str
    favorite_directors: list[str] = Field(default_factory=list)
    favorite_actors: list[str] = Field(default_factory=list)
    favorite_genres: list[str] = Field(default_factory=list)
    favorite_movements: list[str] = Field(default_factory=list)
    preferred_arrondissements: list[int] = Field(default_factory=list)
    favorite_cinemas: list[str] = Field(default_factory=list)
    preferred_version: AudioVersion = AudioVersion.VOSTFR

    # Sensitive fields: only mutated via explicit HITL ToolConfirmation tools
    home_arrondissement: int | None = Field(default=None, ge=1, le=20)
    home_metro: str | None = None
    fidelity_passes: list[PassType] = Field(default_factory=list)
    pmr_required: bool = False

    updated_at: str = Field(default_factory=_utc_now_iso)


class MemoryNote(BaseModel):
    """A sanitized episodic memory note indexed for FTS5 / keyword retrieval."""

    note_id: str
    user_id: str
    category: MemoryCategory = MemoryCategory.GENERAL
    text: str
    keywords: list[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=_utc_now_iso)
    relevance_score: float = 0.0


class PreferenceDelta(BaseModel):
    """Low-stakes taste updates extracted asynchronously after a conversation turn.

    By design, this schema excludes HITL-protected fields (`home_arrondissement`,
    `home_metro`, `fidelity_passes`, `pmr_required`) so background memory
    consolidation can never silently overwrite sensitive user profile settings.
    """

    add_directors: list[str] = Field(default_factory=list)
    add_actors: list[str] = Field(default_factory=list)
    add_genres: list[str] = Field(default_factory=list)
    add_movements: list[str] = Field(default_factory=list)
    add_arrondissements: list[int] = Field(default_factory=list)
    add_cinemas: list[str] = Field(default_factory=list)
    episodic_notes: list[tuple[MemoryCategory, str]] = Field(default_factory=list)
