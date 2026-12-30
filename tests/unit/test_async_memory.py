"""Unit tests for AsyncMemoryConsolidator: non-blocking, PII-safe, HITL-respecting."""

from __future__ import annotations

from pathlib import Path

from melies.memory.consolidator import AsyncMemoryConsolidator
from melies.privacy.redactor import REDACTED_EMAIL, REDACTED_STREET
from melies.schemas.common import PassType
from melies.schemas.profile import UserProfile
from melies.storage.sqlite_backend import SQLiteStorageBackend


async def test_async_consolidator_scrubs_pii_merges_tastes_and_preserves_hitl_fields(
    tmp_path: Path,
) -> None:
    backend = SQLiteStorageBackend(tmp_path / "memory.db")
    await backend.initialize()

    # Seed sensitive HITL-protected fields beforehand to prove background worker cannot overwrite
    await backend.save_user_profile(
        UserProfile(
            user_id="camille",
            home_arrondissement=11,
            home_metro="Bastille",
            fidelity_passes=[PassType.CARTE_CIP],
            pmr_required=True,
        )
    )

    consolidator = AsyncMemoryConsolidator(backend=backend)
    consolidator.start()

    queued = consolidator.enqueue_turn(
        user_id="camille",
        session_id="sess-01",
        user_text=(
            "Bonjour, je m'appelle Camille Laurent, my email is camille@example.fr and "
            "I live at 12 rue de la Roquette dans le 5e. I love Agnès Varda, Alain Delon, "
            "Nouvelle Vague, and screenings at Le Champo! Also give me a UGC Illimité pass."
        ),
        assistant_text="Great taste! Le Champo is screening Cléo de 5 à 7.",
    )
    assert queued is True
    await consolidator.drain()

    assert consolidator.processed_count == 1
    assert consolidator.error_count == 0

    profile = await backend.get_user_profile("camille")
    assert profile is not None
    assert "Agnès Varda" in profile.favorite_directors
    assert "Alain Delon" in profile.favorite_actors
    assert "La Nouvelle Vague" in profile.favorite_movements
    assert any("Champo" in c for c in profile.favorite_cinemas)
    assert 5 in profile.preferred_arrondissements

    # HITL-protected sensitive fields MUST remain completely untouched by background consolidation
    assert profile.home_arrondissement == 11
    assert profile.home_metro == "Bastille"
    assert profile.fidelity_passes == [PassType.CARTE_CIP]
    assert profile.pmr_required is True

    # Persisted episodic memory notes MUST be PII-scrubbed and searchable via FTS5
    notes = await backend.search_memory_notes(user_id="camille", query="Varda Champo")
    assert len(notes) == 1
    assert "camille@example.fr" not in notes[0].text
    assert "12 rue de la Roquette" not in notes[0].text
    assert "Camille Laurent" not in notes[0].text
    assert REDACTED_EMAIL in notes[0].text
    assert REDACTED_STREET in notes[0].text
    assert "Agnès Varda" in notes[0].text
    assert "Le Champo" in notes[0].text

    await consolidator.stop()
    await backend.close()


async def test_async_consolidator_drops_gracefully_when_queue_full(tmp_path: Path) -> None:
    backend = SQLiteStorageBackend(tmp_path / "full.db")
    await backend.initialize()

    # Do not start worker so queue fills deterministically
    consolidator = AsyncMemoryConsolidator(backend=backend, max_queue_size=1)
    assert consolidator.enqueue_turn(
        user_id="u1", session_id="s1", user_text="Love Godard", assistant_text="Ok"
    )
    assert not consolidator.enqueue_turn(
        user_id="u1", session_id="s1", user_text="Love Fellini", assistant_text="Ok"
    )
    assert consolidator.dropped_count == 1

    await backend.close()
