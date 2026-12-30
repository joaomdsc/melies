"""Unit tests for SQLite (WAL + FTS5) and Firestore (mocked) storage backends."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from melies.schemas.cinema import OutingRecord, OutingScreeningItem
from melies.schemas.common import AudioVersion, PassType, TravelMode
from melies.schemas.profile import MemoryCategory, MemoryNote, UserProfile
from melies.storage.base import StoredSessionRecord
from melies.storage.firestore_backend import FirestoreStorageBackend
from melies.storage.sqlite_backend import SQLiteStorageBackend


def _sample_outing(user_id: str = "camille") -> OutingRecord:
    return OutingRecord(
        outing_id="out-champo-001",
        user_id=user_id,
        movies=[
            OutingScreeningItem(
                movie_title="Cléo de 5 à 7",
                cinema_id="le-champo",
                cinema_name="Le Champo \u2013 Espace Jacques Tati",
                arrondissement=5,
                date_iso="2026-12-30",
                start_time="18:00",
                end_time="19:30",
                version=AudioVersion.VOSTFR,
                format_tag="35mm",
            )
        ],
        origin_area="Odéon",
        travel_mode=TravelMode.WALKING,
        estimated_total_eur=0.0,
        pass_used=PassType.UGC_ILLIMITE,
        ics_download_path="/api/v1/outings/out-champo-001.ics",
        google_maps_url="https://www.google.com/maps/dir/?api=1&destination=48.8501,2.3432",
        created_at="2026-12-30T10:00:00+00:00",
    )


async def test_sqlite_backend_profiles_fts5_memories_and_outings(tmp_path: Path) -> None:
    backend = SQLiteStorageBackend(tmp_path / "melies.db")
    await backend.initialize()

    assert await backend.healthcheck() is True
    assert await backend.get_user_profile("camille") is None

    profile = UserProfile(
        user_id="camille",
        favorite_directors=["Agnès Varda", "Jean-Luc Godard"],
        preferred_arrondissements=[5, 6],
        fidelity_passes=[PassType.CARTE_CIP],
    )
    await backend.save_user_profile(profile)
    loaded = await backend.get_user_profile("camille")
    assert loaded is not None
    assert loaded.favorite_directors == ["Agnès Varda", "Jean-Luc Godard"]
    assert loaded.fidelity_passes == [PassType.CARTE_CIP]

    # Add episodic memories and verify diacritic-insensitive FTS5 retrieval
    await backend.add_memory_note(
        MemoryNote(
            note_id="mem-1",
            user_id="camille",
            category=MemoryCategory.TASTE,
            text="Loved Cléo de 5 à 7 by Agnès Varda in 35mm at Le Champo.",
            keywords=["cleo", "varda", "champo", "35mm", "nouvelle", "vague"],
        )
    )
    await backend.add_memory_note(
        MemoryNote(
            note_id="mem-2",
            user_id="camille",
            category=MemoryCategory.TASTE,
            text="Enjoys Spaghetti Westerns by Sergio Leone at Christine Cinéma Club.",
            keywords=["spaghetti", "western", "leone", "christine"],
        )
    )
    await backend.add_memory_note(
        MemoryNote(
            note_id="mem-other",
            user_id="marc",
            category=MemoryCategory.TASTE,
            text="Marc also loves Agnès Varda.",
            keywords=["varda"],
        )
    )

    # Search without accents ("Cleo Varda") should only return camille's matching note
    hits = await backend.search_memory_notes(user_id="camille", query="Cleo Varda!")
    assert len(hits) == 1
    assert hits[0].note_id == "mem-1"
    assert hits[0].relevance_score > 0

    # Save and retrieve outing + .ics payload
    outing = _sample_outing("camille")
    ics_body = "BEGIN:VCALENDAR\r\nSUMMARY:Cléo de 5 à 7\r\nEND:VCALENDAR\r\n"
    await backend.save_outing(outing, ics_body)
    fetched = await backend.get_outing("out-champo-001")
    assert fetched is not None
    assert fetched[0].outing_id == "out-champo-001"
    assert "BEGIN:VCALENDAR" in fetched[1]
    assert len(await backend.list_outings(user_id="camille")) == 1

    # Delete memories for camille only
    deleted = await backend.delete_user_memories("camille")
    assert deleted == 2
    assert await backend.list_memory_notes(user_id="camille") == []
    assert len(await backend.list_memory_notes(user_id="marc")) == 1

    await backend.close()


# --- Lightweight In-Memory Fake Async Firestore Client for Offline Testing ---
class _FakeSnapshot:
    def __init__(self, doc_ref: _FakeDocRef, data: dict[str, Any] | None) -> None:
        self.reference = doc_ref
        self._data = data
        self.exists = data is not None

    def to_dict(self) -> dict[str, Any] | None:
        return dict(self._data) if self._data is not None else None


class _FakeQuery:
    def __init__(
        self,
        collection: _FakeCollection,
        filters: list[tuple[str, str, Any]],
    ) -> None:
        self._collection = collection
        self._filters = filters

    def where(self, field: str, op: str, value: Any) -> _FakeQuery:
        return _FakeQuery(self._collection, [*self._filters, (field, op, value)])

    async def stream(self) -> AsyncIterator[_FakeSnapshot]:
        for doc_id, data in list(self._collection._docs.items()):
            matched = True
            for field, op, value in self._filters:
                actual = data.get(field)
                if (op == "==" and actual != value) or (
                    op == "array_contains_any"
                    and not (isinstance(actual, list) and any(tok in actual for tok in value))
                ):
                    matched = False
                    break
            if matched:
                yield _FakeSnapshot(self._collection.document(doc_id), data)


class _FakeDocRef:
    def __init__(self, collection: _FakeCollection, doc_id: str) -> None:
        self._collection = collection
        self._doc_id = doc_id
        self._subcollections: dict[str, _FakeCollection] = {}

    async def set(self, data: dict[str, Any]) -> None:
        self._collection._docs[self._doc_id] = dict(data)

    async def get(self) -> _FakeSnapshot:
        return _FakeSnapshot(self, self._collection._docs.get(self._doc_id))

    async def delete(self) -> None:
        self._collection._docs.pop(self._doc_id, None)

    def collection(self, name: str) -> _FakeCollection:
        if name not in self._subcollections:
            self._subcollections[name] = _FakeCollection()
        return self._subcollections[name]


class _FakeCollection:
    def __init__(self) -> None:
        self._docs: dict[str, dict[str, Any]] = {}
        self._refs: dict[str, _FakeDocRef] = {}

    def document(self, doc_id: str) -> _FakeDocRef:
        if doc_id not in self._refs:
            self._refs[doc_id] = _FakeDocRef(self, doc_id)
        return self._refs[doc_id]

    def where(self, field: str, op: str, value: Any) -> _FakeQuery:
        return _FakeQuery(self, [(field, op, value)])

    async def stream(self) -> AsyncIterator[_FakeSnapshot]:
        for doc_id, data in list(self._docs.items()):
            yield _FakeSnapshot(self.document(doc_id), data)


class _FakeFirestoreClient:
    def __init__(self) -> None:
        self._collections: dict[str, _FakeCollection] = {}

    def collection(self, name: str) -> _FakeCollection:
        if name not in self._collections:
            self._collections[name] = _FakeCollection()
        return self._collections[name]

    def close(self) -> None:
        return None


async def test_firestore_backend_sessions_keyword_search_and_outings() -> None:
    backend = FirestoreStorageBackend(client=_FakeFirestoreClient())
    await backend.initialize()
    assert await backend.healthcheck() is True

    # Session & event storage
    await backend.create_session_record(
        StoredSessionRecord(
            app_name="melies",
            user_id="camille",
            session_id="s1",
            state={"topic": "varda"},
            last_update_time=100.0,
        )
    )
    await backend.append_session_event(
        app_name="melies",
        user_id="camille",
        session_id="s1",
        state={"topic": "varda", "step": 2},
        event_json='{"id": "ev-1"}',
        last_update_time=105.0,
    )
    loaded_sess = await backend.get_session_record(
        app_name="melies",
        user_id="camille",
        session_id="s1",
    )
    assert loaded_sess is not None
    assert loaded_sess.state["step"] == 2
    assert loaded_sess.events_json == ['{"id": "ev-1"}']

    # Profile + deterministic keyword memory search (no embeddings)
    await backend.save_user_profile(UserProfile(user_id="camille", favorite_directors=["Godard"]))
    assert (await backend.get_user_profile("camille")) is not None

    await backend.add_memory_note(
        MemoryNote(
            note_id="fmem-1",
            user_id="camille",
            category=MemoryCategory.TASTE,
            text="Adored À bout de souffle in VOSTFR at Le Champo.",
            keywords=["godard", "vostfr", "champo"],
        )
    )
    await backend.add_memory_note(
        MemoryNote(
            note_id="fmem-2",
            user_id="camille",
            category=MemoryCategory.TASTE,
            text="Watched Dune in IMAX at Pathé Wepler.",
            keywords=["dune", "imax", "wepler"],
        )
    )
    hits = await backend.search_memory_notes(user_id="camille", query="Godard Champo")
    assert len(hits) == 1
    assert hits[0].note_id == "fmem-1"
    assert hits[0].relevance_score == 1.0

    # Outings
    await backend.save_outing(_sample_outing("camille"), "BEGIN:VCALENDAR\r\nEND:VCALENDAR")
    assert await backend.get_outing("out-champo-001") is not None
    assert len(await backend.list_outings(user_id="camille")) == 1

    assert await backend.delete_user_memories("camille") == 2
    await backend.delete_session_record(app_name="melies", user_id="camille", session_id="s1")
    assert (
        await backend.get_session_record(app_name="melies", user_id="camille", session_id="s1")
        is None
    )
    await backend.close()
