"""Storage backend factory and exports for SQLite (local) and Firestore (Cloud Run)."""

from __future__ import annotations

from melies.config.settings import MeliesSettings, StorageBackendType
from melies.storage.base import StorageBackend, StoredSessionRecord
from melies.storage.firestore_backend import FirestoreStorageBackend
from melies.storage.session_service import MeliesSessionService
from melies.storage.sqlite_backend import SQLiteStorageBackend


def create_storage_backend(settings: MeliesSettings) -> StorageBackend:
    """Instantiate the configured `StorageBackend` (SQLite locally, Firestore on Cloud Run)."""
    if settings.storage_backend == StorageBackendType.FIRESTORE:
        return FirestoreStorageBackend(
            project_id=settings.gcp_project_id,
            database=settings.firestore_database,
        )
    return SQLiteStorageBackend(db_path=settings.sqlite_path)


__all__ = [
    "FirestoreStorageBackend",
    "MeliesSessionService",
    "SQLiteStorageBackend",
    "StorageBackend",
    "StoredSessionRecord",
    "create_storage_backend",
]
