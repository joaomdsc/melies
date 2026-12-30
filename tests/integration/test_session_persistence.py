"""Integration tests for ADK MeliesSessionService persistence across restarts."""

from __future__ import annotations

from pathlib import Path

from google.adk.events import Event, EventActions
from google.adk.sessions.base_session_service import GetSessionConfig
from google.genai import types

from melies.storage.session_service import MeliesSessionService
from melies.storage.sqlite_backend import SQLiteStorageBackend


def _make_event(
    *,
    author: str,
    text: str,
    timestamp: float,
    state_delta: dict[str, object] | None = None,
    partial: bool = False,
) -> Event:
    return Event(
        author=author,
        timestamp=timestamp,
        partial=partial,
        content=types.Content(
            role="user" if author == "user" else "model", parts=[types.Part(text=text)]
        ),
        actions=EventActions(state_delta=state_delta or {}),
    )


async def test_adk_session_service_persists_events_and_scopes_across_restart(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "adk_sessions.db"

    # --- Process Run 1 ---
    backend_1 = SQLiteStorageBackend(db_path)
    await backend_1.initialize()
    service_1 = MeliesSessionService(backend_1)

    session = await service_1.create_session(
        app_name="melies",
        user_id="camille",
        session_id="sess-paris-1",
        state={"current_arrondissement": 5, "user:preferred_version": "VOSTFR"},
    )

    # Partial streaming event should NOT be persisted
    await service_1.append_event(
        session,
        _make_event(author="melies_coordinator", text="partial...", timestamp=1000.0, partial=True),
    )

    # Event with session state, cross-session user state, and ephemeral temp state
    await service_1.append_event(
        session,
        _make_event(
            author="user",
            text="Find Nouvelle Vague films near Odéon tonight.",
            timestamp=1001.0,
            state_delta={
                "last_query": "Nouvelle Vague Odéon",
                "user:home_zone": "Left Bank",
                "temp:scratchpad": "ephemeral-value",
            },
        ),
    )
    # Temp state stays available in-memory during the active turn
    assert session.state["temp:scratchpad"] == "ephemeral-value"

    await service_1.append_event(
        session,
        _make_event(
            author="melies_coordinator",
            text="Le Champo has Cléo de 5 à 7 at 18:00.",
            timestamp=1002.0,
            state_delta={"last_cinema": "le-champo"},
        ),
    )

    # Create a second older/newer session to verify ordering in list_sessions
    await service_1.create_session(app_name="melies", user_id="camille", session_id="sess-paris-2")
    await backend_1.close()

    # --- Process Run 2 (Simulated Restart / Cloud Run Revision) ---
    backend_2 = SQLiteStorageBackend(db_path)
    await backend_2.initialize()
    service_2 = MeliesSessionService(backend_2)

    reloaded = await service_2.get_session(
        app_name="melies",
        user_id="camille",
        session_id="sess-paris-1",
    )
    assert reloaded is not None
    assert len(reloaded.events) == 2  # partial event skipped
    assert reloaded.state["current_arrondissement"] == 5
    assert reloaded.state["last_query"] == "Nouvelle Vague Odéon"
    assert reloaded.state["last_cinema"] == "le-champo"
    assert reloaded.state["user:preferred_version"] == "VOSTFR"
    assert reloaded.state["user:home_zone"] == "Left Bank"
    assert "temp:scratchpad" not in reloaded.state  # temp state must NOT persist

    # Verify GetSessionConfig filtering (num_recent_events & after_timestamp)
    recent_only = await service_2.get_session(
        app_name="melies",
        user_id="camille",
        session_id="sess-paris-1",
        config=GetSessionConfig(num_recent_events=1),
    )
    assert recent_only is not None
    assert len(recent_only.events) == 1
    assert recent_only.events[0].author == "melies_coordinator"

    after_ts = await service_2.get_session(
        app_name="melies",
        user_id="camille",
        session_id="sess-paris-1",
        config=GetSessionConfig(after_timestamp=1002.0),
    )
    assert after_ts is not None
    assert len(after_ts.events) == 1

    # Verify cross-session user state via get_user_state() and new session creation
    user_state = await service_2.get_user_state(app_name="melies", user_id="camille")
    assert user_state == {"preferred_version": "VOSTFR", "home_zone": "Left Bank"}

    fresh_sess = await service_2.create_session(app_name="melies", user_id="camille")
    assert fresh_sess.state["user:home_zone"] == "Left Bank"

    # Verify list_sessions orders oldest first
    listed = await service_2.list_sessions(app_name="melies", user_id="camille")
    assert len(listed.sessions) == 3
    times = [s.last_update_time for s in listed.sessions]
    assert times == sorted(times)

    # Delete session cascades cleanly
    await service_2.delete_session(
        app_name="melies",
        user_id="camille",
        session_id="sess-paris-1",
    )
    assert (
        await service_2.get_session(
            app_name="melies",
            user_id="camille",
            session_id="sess-paris-1",
        )
        is None
    )

    await backend_2.close()
