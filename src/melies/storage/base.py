"""Storage protocol and shared persistence models for SQLite and Firestore backends."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from melies.schemas.cinema import OutingRecord
from melies.schemas.profile import MemoryNote, UserProfile


@dataclass(slots=True)
class StoredSessionRecord:
    """Serialized representation of an ADK Session and its ordered event history."""

    app_name: str
    user_id: str
    session_id: str
    state: dict[str, Any] = field(default_factory=dict)
    events_json: list[str] = field(default_factory=list)
    last_update_time: float = 0.0


class StorageBackend(Protocol):
    """Unified async persistence interface implemented by SQLite and Firestore."""

    async def initialize(self) -> None:
        """Prepare schema, indices, or connections."""
        ...

    async def close(self) -> None:
        """Release underlying connections cleanly."""
        ...

    async def healthcheck(self) -> bool:
        """Return True if the persistence store is reachable and ready."""
        ...

    # --- ADK Session & User State Persistence ---
    async def create_session_record(self, record: StoredSessionRecord) -> None:
        """Persist a newly created ADK session."""
        ...

    async def get_session_record(
        self,
        *,
        app_name: str,
        user_id: str,
        session_id: str,
    ) -> StoredSessionRecord | None:
        """Retrieve a session with its ordered event JSON payloads."""
        ...

    async def list_session_records(
        self,
        *,
        app_name: str,
        user_id: str | None = None,
    ) -> list[StoredSessionRecord]:
        """List sessions ordered oldest-first by `last_update_time` (without full events)."""
        ...

    async def delete_session_record(
        self,
        *,
        app_name: str,
        user_id: str,
        session_id: str,
    ) -> None:
        """Delete a session and all associated events."""
        ...

    async def append_session_event(
        self,
        *,
        app_name: str,
        user_id: str,
        session_id: str,
        state: dict[str, Any],
        event_json: str,
        last_update_time: float,
    ) -> None:
        """Atomically append an event and persist updated non-temp session state."""
        ...

    async def get_user_state(self, *, app_name: str, user_id: str) -> dict[str, Any]:
        """Retrieve cross-session user-scoped ADK state (un-prefixed keys)."""
        ...

    async def update_user_state(
        self,
        *,
        app_name: str,
        user_id: str,
        delta: dict[str, Any],
    ) -> None:
        """Merge un-prefixed user-scoped ADK state keys."""
        ...

    # --- User Cinema Profiles & Keyword/FTS5 Memories ---
    async def get_user_profile(self, user_id: str) -> UserProfile | None:
        """Return stored `UserProfile`, or `None` if user has not been saved yet."""
        ...

    async def save_user_profile(self, profile: UserProfile) -> None:
        """Insert or update a sanitized `UserProfile`."""
        ...

    async def add_memory_note(self, note: MemoryNote) -> None:
        """Persist a sanitized `MemoryNote` and update keyword/FTS5 search index."""
        ...

    async def search_memory_notes(
        self,
        *,
        user_id: str,
        query: str,
        limit: int = 5,
    ) -> list[MemoryNote]:
        """Search sanitized episodic memories for `user_id` deterministically."""
        ...

    async def list_memory_notes(self, *, user_id: str, limit: int = 20) -> list[MemoryNote]:
        """Return most recent memory notes for `user_id`."""
        ...

    async def delete_user_memories(self, user_id: str) -> int:
        """Delete all stored memories for `user_id` and return deleted count."""
        ...

    # --- Confirmed Outings & .ics Artifacts ---
    async def save_outing(self, outing: OutingRecord, ics_content: str) -> None:
        """Persist a HITL-confirmed outing along with its RFC-5545 `.ics` invite."""
        ...

    async def get_outing(self, outing_id: str) -> tuple[OutingRecord, str] | None:
        """Retrieve `(OutingRecord, ics_content)` by ID, or `None`."""
        ...

    async def list_outings(self, *, user_id: str, limit: int = 20) -> list[OutingRecord]:
        """List confirmed outings for `user_id`, newest first."""
        ...
