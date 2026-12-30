"""Local async SQLite storage backend with WAL mode and FTS5 memory search."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import aiosqlite

from melies.data.catalog import normalize_text
from melies.schemas.cinema import OutingRecord
from melies.schemas.profile import MemoryCategory, MemoryNote, UserProfile
from melies.storage.base import StoredSessionRecord

_SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS sessions (
    app_name TEXT NOT NULL,
    user_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    state_json TEXT NOT NULL,
    last_update_time REAL NOT NULL,
    PRIMARY KEY (app_name, user_id, session_id)
);

CREATE INDEX IF NOT EXISTS idx_sessions_user_updated
    ON sessions (app_name, user_id, last_update_time);

CREATE TABLE IF NOT EXISTS session_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    app_name TEXT NOT NULL,
    user_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    event_json TEXT NOT NULL,
    created_at REAL NOT NULL,
    FOREIGN KEY (app_name, user_id, session_id)
        REFERENCES sessions (app_name, user_id, session_id)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_session_events_lookup
    ON session_events (app_name, user_id, session_id, seq);

CREATE TABLE IF NOT EXISTS user_states (
    app_name TEXT NOT NULL,
    user_id TEXT NOT NULL,
    state_json TEXT NOT NULL,
    PRIMARY KEY (app_name, user_id)
);

CREATE TABLE IF NOT EXISTS user_profiles (
    user_id TEXT PRIMARY KEY,
    profile_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memory_notes (
    rowid INTEGER PRIMARY KEY AUTOINCREMENT,
    note_id TEXT UNIQUE NOT NULL,
    user_id TEXT NOT NULL,
    category TEXT NOT NULL,
    text TEXT NOT NULL,
    keywords_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_memory_notes_user_created
    ON memory_notes (user_id, created_at DESC);

CREATE VIRTUAL TABLE IF NOT EXISTS memory_notes_fts USING fts5(
    text,
    keywords,
    content='memory_notes',
    content_rowid='rowid',
    tokenize='unicode61 remove_diacritics 2'
);

CREATE TRIGGER IF NOT EXISTS memory_notes_ai AFTER INSERT ON memory_notes BEGIN
    INSERT INTO memory_notes_fts(rowid, text, keywords)
    VALUES (new.rowid, new.text, new.keywords_json);
END;

CREATE TRIGGER IF NOT EXISTS memory_notes_ad AFTER DELETE ON memory_notes BEGIN
    INSERT INTO memory_notes_fts(memory_notes_fts, rowid, text, keywords)
    VALUES ('delete', old.rowid, old.text, old.keywords_json);
END;

CREATE TRIGGER IF NOT EXISTS memory_notes_au AFTER UPDATE ON memory_notes BEGIN
    INSERT INTO memory_notes_fts(memory_notes_fts, rowid, text, keywords)
    VALUES ('delete', old.rowid, old.text, old.keywords_json);
    INSERT INTO memory_notes_fts(rowid, text, keywords)
    VALUES (new.rowid, new.text, new.keywords_json);
END;

CREATE TABLE IF NOT EXISTS saved_outings (
    outing_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    outing_json TEXT NOT NULL,
    ics_content TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_saved_outings_user_created
    ON saved_outings (user_id, created_at DESC);
"""


def _build_fts_query(raw_query: str) -> str:
    """Convert raw user query text into a safe FTS5 MATCH expression."""
    tokens = [tok for tok in normalize_text(raw_query).split() if len(tok) >= 2]
    if not tokens:
        return ""
    # Prefix-match quoted alphanumeric tokens joined with OR for broad recall.
    safe_tokens = [re.sub(r"[^a-z0-9]", "", tok) for tok in tokens]
    safe_tokens = [tok for tok in safe_tokens if tok]
    if not safe_tokens:
        return ""
    return " OR ".join(f'"{tok}"*' for tok in safe_tokens[:12])


class SQLiteStorageBackend:
    """Async SQLite persistence backend with WAL mode and FTS5 deterministic search."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._conn: aiosqlite.Connection | None = None

    async def initialize(self) -> None:
        """Create parent directories, open connection, and apply idempotent DDL."""
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(str(self._db_path))
        self._conn.row_factory = aiosqlite.Row
        await self._conn.executescript(_SCHEMA_SQL)
        await self._conn.commit()

    def _require_conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            msg = "SQLiteStorageBackend has not been initialized. Call initialize() first."
            raise RuntimeError(msg)
        return self._conn

    async def close(self) -> None:
        """Close the active SQLite connection cleanly."""
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    async def healthcheck(self) -> bool:
        """Verify SQLite connection responds to a lightweight probe query."""
        try:
            conn = self._require_conn()
            async with conn.execute("SELECT 1") as cursor:
                row = await cursor.fetchone()
            return row is not None and int(row[0]) == 1
        except Exception:
            return False

    # --- ADK Session & User State Persistence ---
    async def create_session_record(self, record: StoredSessionRecord) -> None:
        conn = self._require_conn()
        await conn.execute(
            """
            INSERT OR REPLACE INTO sessions
                (app_name, user_id, session_id, state_json, last_update_time)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                record.app_name,
                record.user_id,
                record.session_id,
                json.dumps(record.state),
                record.last_update_time,
            ),
        )
        await conn.commit()

    async def get_session_record(
        self,
        *,
        app_name: str,
        user_id: str,
        session_id: str,
    ) -> StoredSessionRecord | None:
        conn = self._require_conn()
        async with conn.execute(
            """
            SELECT state_json, last_update_time
            FROM sessions
            WHERE app_name = ? AND user_id = ? AND session_id = ?
            """,
            (app_name, user_id, session_id),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None

        async with conn.execute(
            """
            SELECT event_json
            FROM session_events
            WHERE app_name = ? AND user_id = ? AND session_id = ?
            ORDER BY seq ASC, id ASC
            """,
            (app_name, user_id, session_id),
        ) as ev_cursor:
            event_rows = await ev_cursor.fetchall()

        return StoredSessionRecord(
            app_name=app_name,
            user_id=user_id,
            session_id=session_id,
            state=json.loads(row["state_json"]),
            events_json=[str(ev["event_json"]) for ev in event_rows],
            last_update_time=float(row["last_update_time"]),
        )

    async def list_session_records(
        self,
        *,
        app_name: str,
        user_id: str | None = None,
    ) -> list[StoredSessionRecord]:
        conn = self._require_conn()
        if user_id is None:
            query = """
                SELECT app_name, user_id, session_id, last_update_time
                FROM sessions
                WHERE app_name = ?
                ORDER BY last_update_time ASC
            """
            params: tuple[Any, ...] = (app_name,)
        else:
            query = """
                SELECT app_name, user_id, session_id, last_update_time
                FROM sessions
                WHERE app_name = ? AND user_id = ?
                ORDER BY last_update_time ASC
            """
            params = (app_name, user_id)

        async with conn.execute(query, params) as cursor:
            rows = await cursor.fetchall()
        return [
            StoredSessionRecord(
                app_name=str(row["app_name"]),
                user_id=str(row["user_id"]),
                session_id=str(row["session_id"]),
                last_update_time=float(row["last_update_time"]),
            )
            for row in rows
        ]

    async def delete_session_record(
        self,
        *,
        app_name: str,
        user_id: str,
        session_id: str,
    ) -> None:
        conn = self._require_conn()
        await conn.execute(
            """
            DELETE FROM sessions
            WHERE app_name = ? AND user_id = ? AND session_id = ?
            """,
            (app_name, user_id, session_id),
        )
        await conn.commit()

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
        conn = self._require_conn()
        async with conn.execute(
            """
            SELECT COALESCE(MAX(seq), 0) AS max_seq
            FROM session_events
            WHERE app_name = ? AND user_id = ? AND session_id = ?
            """,
            (app_name, user_id, session_id),
        ) as cursor:
            row = await cursor.fetchone()
        next_seq = (int(row["max_seq"]) if row is not None else 0) + 1

        await conn.execute(
            """
            INSERT INTO sessions (app_name, user_id, session_id, state_json, last_update_time)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(app_name, user_id, session_id) DO UPDATE SET
                state_json = excluded.state_json,
                last_update_time = excluded.last_update_time
            """,
            (app_name, user_id, session_id, json.dumps(state), last_update_time),
        )
        await conn.execute(
            """
            INSERT INTO session_events (app_name, user_id, session_id, seq, event_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (app_name, user_id, session_id, next_seq, event_json, last_update_time),
        )
        await conn.commit()

    async def get_user_state(self, *, app_name: str, user_id: str) -> dict[str, Any]:
        conn = self._require_conn()
        async with conn.execute(
            "SELECT state_json FROM user_states WHERE app_name = ? AND user_id = ?",
            (app_name, user_id),
        ) as cursor:
            row = await cursor.fetchone()
        return json.loads(row["state_json"]) if row is not None else {}

    async def update_user_state(
        self,
        *,
        app_name: str,
        user_id: str,
        delta: dict[str, Any],
    ) -> None:
        if not delta:
            return
        conn = self._require_conn()
        current = await self.get_user_state(app_name=app_name, user_id=user_id)
        current.update(delta)
        await conn.execute(
            """
            INSERT INTO user_states (app_name, user_id, state_json)
            VALUES (?, ?, ?)
            ON CONFLICT(app_name, user_id) DO UPDATE SET state_json = excluded.state_json
            """,
            (app_name, user_id, json.dumps(current)),
        )
        await conn.commit()

    # --- User Cinema Profiles & FTS5 Memories ---
    async def get_user_profile(self, user_id: str) -> UserProfile | None:
        conn = self._require_conn()
        async with conn.execute(
            "SELECT profile_json FROM user_profiles WHERE user_id = ?",
            (user_id,),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        return UserProfile.model_validate_json(row["profile_json"])

    async def save_user_profile(self, profile: UserProfile) -> None:
        conn = self._require_conn()
        await conn.execute(
            """
            INSERT INTO user_profiles (user_id, profile_json, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                profile_json = excluded.profile_json,
                updated_at = excluded.updated_at
            """,
            (profile.user_id, profile.model_dump_json(), profile.updated_at),
        )
        await conn.commit()

    async def add_memory_note(self, note: MemoryNote) -> None:
        conn = self._require_conn()
        await conn.execute(
            """
            INSERT OR REPLACE INTO memory_notes
                (note_id, user_id, category, text, keywords_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                note.note_id,
                note.user_id,
                note.category.value,
                note.text,
                json.dumps(note.keywords),
                note.created_at,
            ),
        )
        await conn.commit()

    async def search_memory_notes(
        self,
        *,
        user_id: str,
        query: str,
        limit: int = 5,
    ) -> list[MemoryNote]:
        conn = self._require_conn()
        fts_query = _build_fts_query(query)
        if not fts_query:
            return await self.list_memory_notes(user_id=user_id, limit=limit)

        async with conn.execute(
            """
            SELECT m.note_id, m.user_id, m.category, m.text, m.keywords_json, m.created_at,
                   bm25(memory_notes_fts) AS rank_score
            FROM memory_notes_fts
            JOIN memory_notes m ON m.rowid = memory_notes_fts.rowid
            WHERE m.user_id = ? AND memory_notes_fts MATCH ?
            ORDER BY rank_score ASC, m.created_at DESC
            LIMIT ?
            """,
            (user_id, fts_query, limit),
        ) as cursor:
            rows = await cursor.fetchall()

        results: list[MemoryNote] = []
        for row in rows:
            # SQLite bm25() returns negative scores (more negative = better match); invert cleanly.
            raw_rank = float(row["rank_score"])
            relevance = round(1.0 / (1.0 + max(0.0, raw_rank + 10.0)), 4)
            results.append(
                MemoryNote(
                    note_id=str(row["note_id"]),
                    user_id=str(row["user_id"]),
                    category=MemoryCategory(str(row["category"])),
                    text=str(row["text"]),
                    keywords=json.loads(row["keywords_json"]),
                    created_at=str(row["created_at"]),
                    relevance_score=relevance,
                )
            )
        return results

    async def list_memory_notes(self, *, user_id: str, limit: int = 20) -> list[MemoryNote]:
        conn = self._require_conn()
        async with conn.execute(
            """
            SELECT note_id, user_id, category, text, keywords_json, created_at
            FROM memory_notes
            WHERE user_id = ?
            ORDER BY created_at DESC, rowid DESC
            LIMIT ?
            """,
            (user_id, limit),
        ) as cursor:
            rows = await cursor.fetchall()
        return [
            MemoryNote(
                note_id=str(row["note_id"]),
                user_id=str(row["user_id"]),
                category=MemoryCategory(str(row["category"])),
                text=str(row["text"]),
                keywords=json.loads(row["keywords_json"]),
                created_at=str(row["created_at"]),
            )
            for row in rows
        ]

    async def delete_user_memories(self, user_id: str) -> int:
        conn = self._require_conn()
        cursor = await conn.execute(
            "DELETE FROM memory_notes WHERE user_id = ?",
            (user_id,),
        )
        await conn.commit()
        return max(0, cursor.rowcount)

    # --- Confirmed Outings & .ics Artifacts ---
    async def save_outing(self, outing: OutingRecord, ics_content: str) -> None:
        conn = self._require_conn()
        await conn.execute(
            """
            INSERT OR REPLACE INTO saved_outings
                (outing_id, user_id, outing_json, ics_content, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                outing.outing_id,
                outing.user_id,
                outing.model_dump_json(),
                ics_content,
                outing.created_at,
            ),
        )
        await conn.commit()

    async def get_outing(self, outing_id: str) -> tuple[OutingRecord, str] | None:
        conn = self._require_conn()
        async with conn.execute(
            "SELECT outing_json, ics_content FROM saved_outings WHERE outing_id = ?",
            (outing_id,),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        return OutingRecord.model_validate_json(row["outing_json"]), str(row["ics_content"])

    async def list_outings(self, *, user_id: str, limit: int = 20) -> list[OutingRecord]:
        conn = self._require_conn()
        async with conn.execute(
            """
            SELECT outing_json
            FROM saved_outings
            WHERE user_id = ?
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (user_id, limit),
        ) as cursor:
            rows = await cursor.fetchall()
        return [OutingRecord.model_validate_json(row["outing_json"]) for row in rows]
