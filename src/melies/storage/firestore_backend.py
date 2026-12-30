"""Cloud Run Firestore (Native Mode) async storage backend with keyword indexing."""

from __future__ import annotations

from typing import Any

from melies.data.catalog import normalize_text
from melies.schemas.cinema import OutingRecord
from melies.schemas.profile import MemoryNote, UserProfile
from melies.storage.base import StoredSessionRecord


def _session_doc_id(app_name: str, user_id: str, session_id: str) -> str:
    return f"{app_name}__{user_id}__{session_id}"


def _user_state_doc_id(app_name: str, user_id: str) -> str:
    return f"{app_name}__{user_id}"


def _extract_query_tokens(query: str) -> list[str]:
    tokens = [tok for tok in normalize_text(query).split() if len(tok) >= 2]
    # Preserve order while deduplicating; Firestore array_contains_any caps at 30 items.
    return list(dict.fromkeys(tokens))[:30]


class FirestoreStorageBackend:
    """Serverless Firestore Native Mode persistence backend for Cloud Run deployments.

    Uses deterministic normalized keyword-token indexing (`array_contains_any` +
    token-overlap reranking) for episodic memory search with zero embedding API calls.
    """

    SESSIONS_COLLECTION = "melies_sessions"
    USER_STATES_COLLECTION = "melies_user_states"
    USERS_COLLECTION = "melies_users"
    OUTINGS_COLLECTION = "melies_outings"

    def __init__(
        self,
        *,
        project_id: str | None = None,
        database: str = "(default)",
        client: Any | None = None,
    ) -> None:
        self._project_id = project_id
        self._database = database
        self._client = client

    async def initialize(self) -> None:
        """Instantiate `google.cloud.firestore.AsyncClient` if not injected."""
        if self._client is None:
            from google.cloud import firestore

            self._client = firestore.AsyncClient(
                project=self._project_id,
                database=self._database,
            )

    def _require_client(self) -> Any:
        if self._client is None:
            msg = "FirestoreStorageBackend has not been initialized. Call initialize() first."
            raise RuntimeError(msg)
        return self._client

    async def close(self) -> None:
        """Close the underlying Firestore async client."""
        if self._client is not None:
            close_fn = getattr(self._client, "close", None)
            if callable(close_fn):
                res = close_fn()
                if hasattr(res, "__await__"):
                    await res
            self._client = None

    async def healthcheck(self) -> bool:
        """Verify Firestore client connectivity via a lightweight single-doc read."""
        try:
            client = self._require_client()
            await client.collection(self.USERS_COLLECTION).document("__healthcheck__").get()
            return True
        except Exception:
            return False

    # --- ADK Session & User State Persistence ---
    async def create_session_record(self, record: StoredSessionRecord) -> None:
        client = self._require_client()
        doc_id = _session_doc_id(record.app_name, record.user_id, record.session_id)
        await (
            client.collection(self.SESSIONS_COLLECTION)
            .document(doc_id)
            .set(
                {
                    "app_name": record.app_name,
                    "user_id": record.user_id,
                    "session_id": record.session_id,
                    "state": record.state,
                    "last_update_time": record.last_update_time,
                    "event_count": len(record.events_json),
                }
            )
        )

    async def get_session_record(
        self,
        *,
        app_name: str,
        user_id: str,
        session_id: str,
    ) -> StoredSessionRecord | None:
        client = self._require_client()
        doc_ref = client.collection(self.SESSIONS_COLLECTION).document(
            _session_doc_id(app_name, user_id, session_id)
        )
        snapshot = await doc_ref.get()
        if not snapshot.exists:
            return None
        data = snapshot.to_dict() or {}

        events_docs: list[dict[str, Any]] = []
        async for ev_snap in doc_ref.collection("events").stream():
            ev_data = ev_snap.to_dict() or {}
            events_docs.append(ev_data)
        events_docs.sort(key=lambda item: int(item.get("seq", 0)))

        return StoredSessionRecord(
            app_name=app_name,
            user_id=user_id,
            session_id=session_id,
            state=dict(data.get("state", {})),
            events_json=[str(item["event_json"]) for item in events_docs if "event_json" in item],
            last_update_time=float(data.get("last_update_time", 0.0)),
        )

    async def list_session_records(
        self,
        *,
        app_name: str,
        user_id: str | None = None,
    ) -> list[StoredSessionRecord]:
        client = self._require_client()
        query = client.collection(self.SESSIONS_COLLECTION).where("app_name", "==", app_name)
        if user_id is not None:
            query = query.where("user_id", "==", user_id)

        records: list[StoredSessionRecord] = []
        async for snap in query.stream():
            data = snap.to_dict() or {}
            records.append(
                StoredSessionRecord(
                    app_name=str(data.get("app_name", app_name)),
                    user_id=str(data.get("user_id", "")),
                    session_id=str(data.get("session_id", "")),
                    last_update_time=float(data.get("last_update_time", 0.0)),
                )
            )
        records.sort(key=lambda rec: rec.last_update_time)
        return records

    async def delete_session_record(
        self,
        *,
        app_name: str,
        user_id: str,
        session_id: str,
    ) -> None:
        client = self._require_client()
        doc_ref = client.collection(self.SESSIONS_COLLECTION).document(
            _session_doc_id(app_name, user_id, session_id)
        )
        async for ev_snap in doc_ref.collection("events").stream():
            await ev_snap.reference.delete()
        await doc_ref.delete()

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
        client = self._require_client()
        doc_ref = client.collection(self.SESSIONS_COLLECTION).document(
            _session_doc_id(app_name, user_id, session_id)
        )
        snapshot = await doc_ref.get()
        current_count = (
            int((snapshot.to_dict() or {}).get("event_count", 0)) if snapshot.exists else 0
        )
        next_seq = current_count + 1

        await doc_ref.set(
            {
                "app_name": app_name,
                "user_id": user_id,
                "session_id": session_id,
                "state": state,
                "last_update_time": last_update_time,
                "event_count": next_seq,
            }
        )
        await (
            doc_ref.collection("events")
            .document(f"{next_seq:08d}")
            .set(
                {
                    "seq": next_seq,
                    "event_json": event_json,
                    "created_at": last_update_time,
                }
            )
        )

    async def get_user_state(self, *, app_name: str, user_id: str) -> dict[str, Any]:
        client = self._require_client()
        snap = (
            await client.collection(self.USER_STATES_COLLECTION)
            .document(_user_state_doc_id(app_name, user_id))
            .get()
        )
        if not snap.exists:
            return {}
        return dict((snap.to_dict() or {}).get("state", {}))

    async def update_user_state(
        self,
        *,
        app_name: str,
        user_id: str,
        delta: dict[str, Any],
    ) -> None:
        if not delta:
            return
        current = await self.get_user_state(app_name=app_name, user_id=user_id)
        current.update(delta)
        client = self._require_client()
        await (
            client.collection(self.USER_STATES_COLLECTION)
            .document(_user_state_doc_id(app_name, user_id))
            .set({"app_name": app_name, "user_id": user_id, "state": current})
        )

    # --- User Cinema Profiles & Keyword-Indexed Memories ---
    async def get_user_profile(self, user_id: str) -> UserProfile | None:
        client = self._require_client()
        snap = await client.collection(self.USERS_COLLECTION).document(user_id).get()
        if not snap.exists:
            return None
        return UserProfile.model_validate(snap.to_dict())

    async def save_user_profile(self, profile: UserProfile) -> None:
        client = self._require_client()
        await (
            client.collection(self.USERS_COLLECTION)
            .document(profile.user_id)
            .set(profile.model_dump(mode="json"))
        )

    async def add_memory_note(self, note: MemoryNote) -> None:
        client = self._require_client()
        # Normalize keywords + text tokens for deterministic array_contains_any lookups
        tokens = _extract_query_tokens(" ".join([note.text, *note.keywords]))
        payload = note.model_dump(mode="json")
        payload["search_tokens"] = tokens
        await (
            client.collection(self.USERS_COLLECTION)
            .document(note.user_id)
            .collection("memories")
            .document(note.note_id)
            .set(payload)
        )

    async def search_memory_notes(
        self,
        *,
        user_id: str,
        query: str,
        limit: int = 5,
    ) -> list[MemoryNote]:
        client = self._require_client()
        query_tokens = _extract_query_tokens(query)
        if not query_tokens:
            return await self.list_memory_notes(user_id=user_id, limit=limit)

        mem_col = client.collection(self.USERS_COLLECTION).document(user_id).collection("memories")
        query_ref = mem_col.where("search_tokens", "array_contains_any", query_tokens)
        query_set = set(query_tokens)

        scored: list[MemoryNote] = []
        async for snap in query_ref.stream():
            data = dict(snap.to_dict() or {})
            doc_tokens = set(data.pop("search_tokens", []))
            overlap = len(query_set & doc_tokens)
            score = round(overlap / max(1, len(query_set)), 4)
            note = MemoryNote.model_validate(data)
            note.relevance_score = score
            scored.append(note)

        scored.sort(key=lambda n: (n.relevance_score, n.created_at), reverse=True)
        return scored[:limit]

    async def list_memory_notes(self, *, user_id: str, limit: int = 20) -> list[MemoryNote]:
        client = self._require_client()
        mem_col = client.collection(self.USERS_COLLECTION).document(user_id).collection("memories")
        notes: list[MemoryNote] = []
        async for snap in mem_col.stream():
            data = dict(snap.to_dict() or {})
            data.pop("search_tokens", None)
            notes.append(MemoryNote.model_validate(data))
        notes.sort(key=lambda n: n.created_at, reverse=True)
        return notes[:limit]

    async def delete_user_memories(self, user_id: str) -> int:
        client = self._require_client()
        mem_col = client.collection(self.USERS_COLLECTION).document(user_id).collection("memories")
        deleted = 0
        async for snap in mem_col.stream():
            await snap.reference.delete()
            deleted += 1
        return deleted

    # --- Confirmed Outings & .ics Artifacts ---
    async def save_outing(self, outing: OutingRecord, ics_content: str) -> None:
        client = self._require_client()
        await (
            client.collection(self.OUTINGS_COLLECTION)
            .document(outing.outing_id)
            .set(
                {
                    "user_id": outing.user_id,
                    "created_at": outing.created_at,
                    "outing": outing.model_dump(mode="json"),
                    "ics_content": ics_content,
                }
            )
        )

    async def get_outing(self, outing_id: str) -> tuple[OutingRecord, str] | None:
        client = self._require_client()
        snap = await client.collection(self.OUTINGS_COLLECTION).document(outing_id).get()
        if not snap.exists:
            return None
        data = snap.to_dict() or {}
        return OutingRecord.model_validate(data["outing"]), str(data["ics_content"])

    async def list_outings(self, *, user_id: str, limit: int = 20) -> list[OutingRecord]:
        client = self._require_client()
        query = client.collection(self.OUTINGS_COLLECTION).where("user_id", "==", user_id)
        outings: list[OutingRecord] = []
        async for snap in query.stream():
            data = snap.to_dict() or {}
            outings.append(OutingRecord.model_validate(data["outing"]))
        outings.sort(key=lambda item: item.created_at, reverse=True)
        return outings[:limit]
