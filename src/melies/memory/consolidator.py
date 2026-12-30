"""Async background memory consolidation worker for Melies user preferences.

Runs completely off the user-facing response path via a bounded `asyncio.Queue`
and background `asyncio.Task` worker. Every conversation snippet passes through
`DeterministicPIIRedactor` BEFORE extraction or storage.

Security boundary: background consolidation merges ONLY low-stakes taste signals
(`PreferenceDelta`: directors, actors, genres, movements, preferred arrondissements,
favorite cinemas, sanitized episodic notes). Sensitive fields (`home_arrondissement`,
`home_metro`, `fidelity_passes`, `pmr_required`) are strictly excluded and can only
be modified via explicit HITL `ToolConfirmation` tools.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from melies.config.models import AgentRole, ModelRouter
from melies.config.secrets import SecretKey, SecretProvider
from melies.config.settings import DataMode, MeliesSettings
from melies.data.catalog import ParisCatalog, get_catalog, normalize_text
from melies.observability.logging import get_logger
from melies.observability.tracing import get_tracer
from melies.privacy.redactor import PIIRedactor, default_redactor, hash_user_id
from melies.schemas.profile import MemoryCategory, MemoryNote, PreferenceDelta, UserProfile
from melies.storage.base import StorageBackend

_KNOWN_GENRES: tuple[str, ...] = (
    "comedy",
    "thriller",
    "action",
    "drama",
    "documentary",
    "western",
    "science fiction",
    "sci-fi",
    "horror",
    "animation",
    "romance",
    "film noir",
    "crime",
    "silent cinema",
    "comédie",
    "documentaire",
    "polar",
)

_KNOWN_MOVEMENTS: dict[str, str] = {
    "nouvelle vague": "La Nouvelle Vague",
    "french new wave": "La Nouvelle Vague",
    "italian neorealism": "Italian Neorealism",
    "neorealismo": "Italian Neorealism",
    "spaghetti western": "Spaghetti Western",
    "spaghetti westerns": "Spaghetti Western",
    "italian cinema": "Italian Cinema",
    "cinéma italien": "Italian Cinema",
    "cinema italien": "Italian Cinema",
    "french poetic realism": "French Poetic Realism",
    "japanese new wave": "Japanese New Wave",
}

_ARRONDISSEMENT_MENTION_RE = re.compile(
    r"\b(20|1[0-9]|[1-9])(?:er|e|ème|eme|th|st|nd|rd)\b|\b750(0[1-9]|1[0-9]|20)\b",
    flags=re.IGNORECASE,
)

_TASTE_CUE_RE = re.compile(
    r"(?i)\b(?:love|loved|like|liked|adore|adoré|prefer|préfère|favorite|favori|fan of|"
    r"enjoy|enjoyed|great|amazing|j'aime|j'adore|superbe|chef-d'œuvre)\b"
)


@dataclass(frozen=True, slots=True)
class ConsolidationJob:
    """Queued post-turn conversation payload for background memory extraction."""

    user_id: str
    session_id: str
    user_text: str
    assistant_text: str


class PreferenceExtractor(Protocol):
    """Protocol for extracting low-stakes taste deltas from sanitized dialogue."""

    async def extract(self, *, user_text: str, assistant_text: str) -> PreferenceDelta:
        """Return a `PreferenceDelta` derived from PII-scrubbed turn text."""
        ...


def _merge_unique_ci(
    existing: list[str], additions: list[str], *, max_items: int = 25
) -> list[str]:
    """Append additions preserving first-seen casing and deduplicating case-insensitively."""
    seen = {item.strip().lower() for item in existing if item.strip()}
    merged = list(existing)
    for raw in additions:
        cleaned = raw.strip()
        if not cleaned:
            continue
        key = cleaned.lower()
        if key not in seen:
            seen.add(key)
            merged.append(cleaned)
    return merged[:max_items]


def _extract_keywords(text: str) -> list[str]:
    tokens = [tok for tok in normalize_text(text).split() if len(tok) >= 3]
    return list(dict.fromkeys(tokens))[:20]


class RuleBasedPreferenceExtractor:
    """Deterministic zero-network preference extractor grounded in the Melies catalog."""

    def __init__(self, catalog: ParisCatalog | None = None) -> None:
        self._catalog = catalog or get_catalog()
        self._directors: dict[str, str] = {
            normalize_text(item["director"]): str(item["director"])
            for item in self._catalog.fixture_tmdb.get("directors", {}).values()
        }
        self._actors: dict[str, str] = {
            normalize_text(item["actor"]): str(item["actor"])
            for item in self._catalog.fixture_tmdb.get("actors", {}).values()
        }
        self._cinemas: dict[str, str] = {
            normalize_text(c.name): c.name for c in self._catalog.cinemas
        }
        for c in self._catalog.cinemas:
            # Also match common short names (e.g. "Le Champo", "Le Louxor", "Cinémathèque")
            short = c.name.split("\u2013")[0].split("(")[0].strip()
            self._cinemas[normalize_text(short)] = c.name

    async def extract(self, *, user_text: str, assistant_text: str) -> PreferenceDelta:
        """Extract directors, actors, genres, movements, cinemas, areas, and episodic notes."""
        _ = assistant_text
        norm_user = normalize_text(user_text)
        delta = PreferenceDelta()

        for key, canonical in self._directors.items():
            if key and key in norm_user:
                delta.add_directors.append(canonical)

        for key, canonical in self._actors.items():
            if key and key in norm_user:
                delta.add_actors.append(canonical)

        for genre in _KNOWN_GENRES:
            if normalize_text(genre) in norm_user:
                delta.add_genres.append(genre.title())

        for key, canonical in _KNOWN_MOVEMENTS.items():
            if normalize_text(key) in norm_user:
                delta.add_movements.append(canonical)

        for key, canonical in self._cinemas.items():
            if len(key) >= 5 and key in norm_user:
                delta.add_cinemas.append(canonical)

        for match in _ARRONDISSEMENT_MENTION_RE.finditer(user_text):
            raw_num = match.group(1) or match.group(2)
            if raw_num:
                arr = int(raw_num)
                if 1 <= arr <= 20 and arr not in delta.add_arrondissements:
                    delta.add_arrondissements.append(arr)

        # Capture a concise episodic memory note when the user expresses a taste signal
        has_signal = bool(
            delta.add_directors
            or delta.add_actors
            or delta.add_genres
            or delta.add_movements
            or delta.add_cinemas
            or _TASTE_CUE_RE.search(user_text)
        )
        if has_signal:
            snippet = " ".join(user_text.split())[:240]
            category = (
                MemoryCategory.CINEMA_VENUE
                if delta.add_cinemas
                else MemoryCategory.GEOGRAPHY
                if delta.add_arrondissements and not delta.add_directors
                else MemoryCategory.TASTE
            )
            delta.episodic_notes.append((category, snippet))

        return delta


class GeminiPreferenceExtractor:
    """Flash-Lite structured JSON preference extractor with deterministic fallback."""

    def __init__(
        self,
        *,
        settings: MeliesSettings,
        secret_provider: SecretProvider,
        fallback: RuleBasedPreferenceExtractor | None = None,
    ) -> None:
        self._settings = settings
        self._secret_provider = secret_provider
        self._router = ModelRouter(settings)
        self._fallback = fallback or RuleBasedPreferenceExtractor()

    async def extract(self, *, user_text: str, assistant_text: str) -> PreferenceDelta:
        """Extract low-stakes preferences using Gemini Flash-Lite, falling back if offline."""
        if self._settings.data_mode == DataMode.FIXTURE:
            return await self._fallback.extract(user_text=user_text, assistant_text=assistant_text)

        api_key = self._secret_provider.get_secret(SecretKey.GEMINI_API_KEY)
        if not api_key:
            return await self._fallback.extract(user_text=user_text, assistant_text=assistant_text)

        try:
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=api_key)
            model_name = self._router.model_name_for(AgentRole.MEMORY_CONSOLIDATOR)
            prompt = (
                "Extract ONLY low-stakes movie taste preferences from this PII-redacted user turn. "
                "Do NOT extract home addresses, fidelity cards, or personal identity info. "
                "Return JSON matching the PreferenceDelta schema.\n\n"
                f"User turn: {user_text}\nAssistant reply: {assistant_text[:400]}"
            )
            response = await client.aio.models.generate_content(
                model=model_name,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=PreferenceDelta,
                ),
            )
            if response.text:
                return PreferenceDelta.model_validate_json(response.text)
        except Exception as exc:
            get_logger("melies.memory").warning(
                "memory.extractor.fallback",
                reason=type(exc).__name__,
            )

        return await self._fallback.extract(user_text=user_text, assistant_text=assistant_text)


class AsyncMemoryConsolidator:
    """Bounded async queue & worker that consolidates user cinema memories off-thread."""

    def __init__(
        self,
        *,
        backend: StorageBackend,
        extractor: PreferenceExtractor | None = None,
        redactor: PIIRedactor | None = None,
        catalog: ParisCatalog | None = None,
        max_queue_size: int = 128,
    ) -> None:
        self._backend = backend
        self._catalog = catalog or get_catalog()
        self._extractor = extractor or RuleBasedPreferenceExtractor(catalog=self._catalog)
        self._redactor = redactor or default_redactor()
        self._queue: asyncio.Queue[ConsolidationJob | None] = asyncio.Queue(maxsize=max_queue_size)
        self._worker_task: asyncio.Task[None] | None = None
        self._logger = get_logger("melies.memory")
        self.processed_count: int = 0
        self.dropped_count: int = 0
        self.error_count: int = 0

        # Protect known director, actor, and cinema names from name/street false positives
        self._preserve_terms: tuple[str, ...] = tuple(
            [
                *[c.name for c in self._catalog.cinemas],
                *[c.public_address for c in self._catalog.cinemas],
                *[
                    str(item["director"])
                    for item in self._catalog.fixture_tmdb.get("directors", {}).values()
                ],
                *[
                    str(item["actor"])
                    for item in self._catalog.fixture_tmdb.get("actors", {}).values()
                ],
            ]
        )

    @property
    def is_running(self) -> bool:
        """Return True if the background worker task is active."""
        return self._worker_task is not None and not self._worker_task.done()

    def start(self) -> None:
        """Start the background `asyncio.Task` worker (idempotent)."""
        if self.is_running:
            return
        self._worker_task = asyncio.create_task(self._run_worker(), name="melies-memory-worker")

    def enqueue_turn(
        self,
        *,
        user_id: str,
        session_id: str,
        user_text: str,
        assistant_text: str,
    ) -> bool:
        """Non-blockingly enqueue a completed turn for background memory consolidation.

        Returns False and increments `dropped_count` if the bounded queue is full
        so the user-facing response path never stalls under load.
        """
        job = ConsolidationJob(
            user_id=user_id,
            session_id=session_id,
            user_text=user_text,
            assistant_text=assistant_text,
        )
        try:
            self._queue.put_nowait(job)
            return True
        except asyncio.QueueFull:
            self.dropped_count += 1
            self._logger.warning(
                "memory.consolidate.queue_full",
                session_id=session_id,
                user_id_hash=hash_user_id(user_id),
            )
            return False

    async def drain(self) -> None:
        """Await completion of all currently queued consolidation jobs."""
        await self._queue.join()

    async def stop(self) -> None:
        """Gracefully drain pending jobs and terminate the background worker."""
        if not self.is_running:
            return
        await self._queue.join()
        await self._queue.put(None)
        if self._worker_task is not None:
            await self._worker_task
            self._worker_task = None

    async def process_job(self, job: ConsolidationJob) -> None:
        """Scrub PII, extract low-stakes taste deltas, and persist to `StorageBackend`."""
        tracer = get_tracer("melies.memory")
        with tracer.start_as_current_span("melies.memory.consolidate") as span:
            span.set_attribute("melies.session_id", job.session_id)
            span.set_attribute("melies.user_id_hash", hash_user_id(job.user_id))

            clean_user = self._redactor.redact_text(
                job.user_text,
                preserve_terms=self._preserve_terms,
            )
            clean_assistant = self._redactor.redact_text(
                job.assistant_text,
                preserve_terms=self._preserve_terms,
            )

            delta = await self._extractor.extract(
                user_text=clean_user,
                assistant_text=clean_assistant,
            )

            has_profile_changes = bool(
                delta.add_directors
                or delta.add_actors
                or delta.add_genres
                or delta.add_movements
                or delta.add_arrondissements
                or delta.add_cinemas
            )

            if has_profile_changes:
                existing = await self._backend.get_user_profile(job.user_id) or UserProfile(
                    user_id=job.user_id
                )
                # Merge ONLY low-stakes taste preferences; sensitive HITL fields stay untouched.
                existing.favorite_directors = _merge_unique_ci(
                    existing.favorite_directors,
                    delta.add_directors,
                )
                existing.favorite_actors = _merge_unique_ci(
                    existing.favorite_actors,
                    delta.add_actors,
                )
                existing.favorite_genres = _merge_unique_ci(
                    existing.favorite_genres,
                    delta.add_genres,
                )
                existing.favorite_movements = _merge_unique_ci(
                    existing.favorite_movements,
                    delta.add_movements,
                )
                existing.favorite_cinemas = _merge_unique_ci(
                    existing.favorite_cinemas,
                    delta.add_cinemas,
                )
                merged_arrs = list(existing.preferred_arrondissements)
                for arr in delta.add_arrondissements:
                    if 1 <= arr <= 20 and arr not in merged_arrs:
                        merged_arrs.append(arr)
                existing.preferred_arrondissements = merged_arrs[:10]
                existing.updated_at = datetime.now(tz=UTC).isoformat()
                await self._backend.save_user_profile(existing)

            for category, raw_note in delta.episodic_notes:
                sanitized_note = self._redactor.redact_text(
                    raw_note,
                    preserve_terms=self._preserve_terms,
                )
                note = MemoryNote(
                    note_id=f"mem-{uuid.uuid4().hex[:12]}",
                    user_id=job.user_id,
                    category=category,
                    text=sanitized_note,
                    keywords=_extract_keywords(sanitized_note),
                )
                await self._backend.add_memory_note(note)

            self.processed_count += 1
            self._logger.info(
                "memory.consolidate.completed",
                session_id=job.session_id,
                user_id_hash=hash_user_id(job.user_id),
                profile_updated=has_profile_changes,
                notes_added=len(delta.episodic_notes),
            )

    async def _run_worker(self) -> None:
        while True:
            job = await self._queue.get()
            try:
                if job is None:
                    return
                await self.process_job(job)
            except Exception as exc:
                self.error_count += 1
                self._logger.error(
                    "memory.consolidate.failed",
                    error_type=type(exc).__name__,
                    error_message=str(exc),
                )
            finally:
                self._queue.task_done()
