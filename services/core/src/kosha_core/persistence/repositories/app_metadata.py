"""Repository for Kosha's internal application metadata."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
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

    def set_if_absent(self, key: str, value: str) -> AppMetadataEntry:
        """Insert an entry only when its key does not already exist.

        This operation is atomic. If another process has already inserted
        the key, its existing value and timestamps are preserved.
        """

        self._validate_entry(key, value)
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
                    ON CONFLICT(key) DO NOTHING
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
                        "Application metadata was not available after insertion."
                    )

                entry = self._to_entry(row)

        except (DatabaseError, sqlite3.Error) as error:
            raise AppMetadataRepositoryError(
                "Cannot initialize application metadata."
            ) from error

        return entry

    def upsert(self, key: str, value: str) -> AppMetadataEntry:
        """Insert or update a single application metadata entry."""

        entries = self.upsert_many({key: value})
        return entries[0]

    def upsert_many(
        self,
        values: Mapping[str, str],
    ) -> list[AppMetadataEntry]:
        """Insert or update multiple entries in one atomic transaction.

        All entries in the batch receive the same updated_at timestamp.
        Original created_at values are preserved for existing entries.
        """

        if not isinstance(values, Mapping):
            raise TypeError("Application metadata values must be a mapping.")

        items = list(values.items())

        if not items:
            return []

        for key, value in items:
            self._validate_entry(key, value)

        timestamp = _utc_timestamp()
        entries: list[AppMetadataEntry] = []

        try:
            with self._database.transaction() as connection:
                for key, value in items:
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

                for key, _ in items:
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

                    entries.append(self._to_entry(row))

        except (DatabaseError, sqlite3.Error) as error:
            raise AppMetadataRepositoryError(
                "Cannot persist application metadata."
            ) from error

        return entries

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

    @classmethod
    def _validate_entry(cls, key: str, value: str) -> None:
        """Validate a metadata key and value before persistence."""

        cls._validate_key(key)

        if not isinstance(value, str):
            raise TypeError("Application metadata value must be a string.")

    @staticmethod
    def _to_entry(row: sqlite3.Row) -> AppMetadataEntry:
        """Convert a SQLite row into the repository's domain representation."""

        return AppMetadataEntry(
            key=row["key"],
            value=row["value"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )