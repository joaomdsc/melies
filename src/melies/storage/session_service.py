"""Persistent ADK BaseSessionService backed by Melies SQLite or Firestore storage."""

from __future__ import annotations

import copy
import time
import uuid
from typing import Any

from google.adk.events import Event
from google.adk.sessions import BaseSessionService, Session
from google.adk.sessions.base_session_service import GetSessionConfig, ListSessionsResponse
from google.adk.sessions.state import State

from melies.storage.base import StorageBackend, StoredSessionRecord


def _extract_state_scopes(
    state: dict[str, Any] | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Split a state dictionary into `(session_state, unprefixed_user_state)`."""
    session_state: dict[str, Any] = {}
    user_state: dict[str, Any] = {}
    if not state:
        return session_state, user_state
    for key, value in state.items():
        if key.startswith(State.TEMP_PREFIX):
            continue
        if key.startswith(State.USER_PREFIX):
            user_state[key.removeprefix(State.USER_PREFIX)] = value
        else:
            session_state[key] = value
    return session_state, user_state


def _merge_user_state(
    session_state: dict[str, Any],
    user_state: dict[str, Any],
) -> dict[str, Any]:
    merged = copy.deepcopy(session_state)
    for key, value in user_state.items():
        merged[f"{State.USER_PREFIX}{key}"] = copy.deepcopy(value)
    return merged


class MeliesSessionService(BaseSessionService):
    """ADK `BaseSessionService` persisting sessions, events, and user state to StorageBackend."""

    def __init__(self, backend: StorageBackend) -> None:
        self._backend = backend

    async def create_session(
        self,
        *,
        app_name: str,
        user_id: str,
        state: dict[str, Any] | None = None,
        session_id: str | None = None,
    ) -> Session:
        resolved_id = session_id or str(uuid.uuid4())
        now = time.time()
        session_state, user_delta = _extract_state_scopes(state)

        if user_delta:
            await self._backend.update_user_state(
                app_name=app_name,
                user_id=user_id,
                delta=user_delta,
            )
        existing_user_state = await self._backend.get_user_state(
            app_name=app_name,
            user_id=user_id,
        )

        record = StoredSessionRecord(
            app_name=app_name,
            user_id=user_id,
            session_id=resolved_id,
            state=session_state,
            events_json=[],
            last_update_time=now,
        )
        await self._backend.create_session_record(record)

        return Session(
            id=resolved_id,
            app_name=app_name,
            user_id=user_id,
            state=_merge_user_state(session_state, existing_user_state),
            events=[],
            last_update_time=now,
        )

    async def get_session(
        self,
        *,
        app_name: str,
        user_id: str,
        session_id: str,
        config: GetSessionConfig | None = None,
    ) -> Session | None:
        record = await self._backend.get_session_record(
            app_name=app_name,
            user_id=user_id,
            session_id=session_id,
        )
        if record is None:
            return None

        user_state = await self._backend.get_user_state(app_name=app_name, user_id=user_id)
        events = [Event.model_validate_json(raw) for raw in record.events_json]

        if config is not None:
            if config.after_timestamp is not None:
                events = [ev for ev in events if ev.timestamp >= config.after_timestamp]
            if config.num_recent_events is not None:
                events = (
                    [] if config.num_recent_events == 0 else events[-config.num_recent_events :]
                )

        return Session(
            id=record.session_id,
            app_name=record.app_name,
            user_id=record.user_id,
            state=_merge_user_state(record.state, user_state),
            events=events,
            last_update_time=record.last_update_time,
        )

    async def list_sessions(
        self,
        *,
        app_name: str,
        user_id: str | None = None,
    ) -> ListSessionsResponse:
        records = await self._backend.list_session_records(app_name=app_name, user_id=user_id)
        sessions = [
            Session(
                id=rec.session_id,
                app_name=rec.app_name,
                user_id=rec.user_id,
                state={},
                events=[],
                last_update_time=rec.last_update_time,
            )
            for rec in records
        ]
        return ListSessionsResponse(sessions=sessions)

    async def delete_session(
        self,
        *,
        app_name: str,
        user_id: str,
        session_id: str,
    ) -> None:
        await self._backend.delete_session_record(
            app_name=app_name,
            user_id=user_id,
            session_id=session_id,
        )

    async def get_user_state(self, *, app_name: str, user_id: str) -> dict[str, Any]:
        return await self._backend.get_user_state(app_name=app_name, user_id=user_id)

    async def append_event(self, session: Session, event: Event) -> Event:
        if event.partial:
            return event

        processed = await super().append_event(session, event)
        now = processed.timestamp or time.time()
        session.last_update_time = now

        persisted_state, user_delta = _extract_state_scopes(session.state)
        if user_delta:
            await self._backend.update_user_state(
                app_name=session.app_name,
                user_id=session.user_id,
                delta=user_delta,
            )

        await self._backend.append_session_event(
            app_name=session.app_name,
            user_id=session.user_id,
            session_id=session.id,
            state=persisted_state,
            event_json=processed.model_dump_json(),
            last_update_time=now,
        )
        return processed
