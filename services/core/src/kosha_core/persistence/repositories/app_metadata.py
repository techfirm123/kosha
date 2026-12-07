"""Repository for Kosha's internal application metadata."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime

from kosha_core.persistence.database import Database, DatabaseError


class AppMetadataRepositoryError(RuntimeError):
    """Raised when application metadata cannot be accessed or persisted."""


@dataclass(frozen=True, slots=True)
class AppMetadataEntry:
    """An internal application metadata entry."""

    key: str
    value: str
    created_at: str
    updated_at: str


def _utc_timestamp() -> str:
    """Return the current UTC timestamp in ISO 8601 format."""

    return datetime.now(UTC).isoformat()


class AppMetadataRepository:
    """Provides atomic access to the app_metadata table."""

    def __init__(self, database: Database) -> None:
        self._database = database

    def get(self, key: str) -> AppMetadataEntry | None:
        """Retrieve an application metadata entry by key."""

        self._validate_key(key)

        try:
            with self._database.connection() as connection:
                row = connection.execute(
                    """
                    SELECT key, value, created_at, updated_at
                    FROM app_metadata
                    WHERE key = ?
                    """,
                    (key,),
                ).fetchone()

        except (DatabaseError, sqlite3.Error) as error:
            raise AppMetadataRepositoryError(
                "Cannot retrieve application metadata."
            ) from error

        if row is None:
            return None

        return self._to_entry(row)

    def upsert(self, key: str, value: str) -> AppMetadataEntry:
        """Insert or update an entry in an atomic write transaction.

        When the key already exists, its original created_at value is
        preserved and updated_at is refreshed.
        """

        self._validate_key(key)

        if not isinstance(value, str):
            raise TypeError("Application metadata value must be a string.")

        timestamp = _utc_timestamp()

        try:
            with self._database.transaction() as connection:
                connection.execute(
                    """
                    INSERT INTO app_metadata (
                        key,
                        value,
                        created_at,
                        updated_at
                    )
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        value = excluded.value,
                        updated_at = excluded.updated_at
                    """,
                    (
                        key,
                        value,
                        timestamp,
                        timestamp,
                    ),
                )

                row = connection.execute(
                    """
                    SELECT key, value, created_at, updated_at
                    FROM app_metadata
                    WHERE key = ?
                    """,
                    (key,),
                ).fetchone()

                if row is None:
                    raise AppMetadataRepositoryError(
                        "Application metadata was not available after upsert."
                    )

                entry = self._to_entry(row)

        except (DatabaseError, sqlite3.Error) as error:
            raise AppMetadataRepositoryError(
                "Cannot persist application metadata."
            ) from error

        return entry

    def delete(self, key: str) -> bool:
        """Delete an entry and report whether a row was removed."""

        self._validate_key(key)

        try:
            with self._database.transaction() as connection:
                cursor = connection.execute(
                    """
                    DELETE FROM app_metadata
                    WHERE key = ?
                    """,
                    (key,),
                )

                deleted = cursor.rowcount > 0

        except (DatabaseError, sqlite3.Error) as error:
            raise AppMetadataRepositoryError(
                "Cannot delete application metadata."
            ) from error

        return deleted

    @staticmethod
    def _validate_key(key: str) -> None:
        """Reject keys that violate the application metadata contract."""

        if not isinstance(key, str) or not key.strip():
            raise ValueError("Application metadata key must be non-empty.")

    @staticmethod
    def _to_entry(row: sqlite3.Row) -> AppMetadataEntry:
        """Convert a SQLite row into the repository's domain representation."""

        return AppMetadataEntry(
            key=row["key"],
            value=row["value"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )