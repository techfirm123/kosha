"""Tests for the local SQLite persistence foundation."""

import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from kosha_core.persistence.database import Database, DatabaseError


def write_migration(
    migrations_dir: Path,
    filename: str,
    sql: str,
) -> None:
    migrations_dir.mkdir(parents=True, exist_ok=True)
    (migrations_dir / filename).write_text(sql, encoding="utf-8")


def test_initializes_database_and_applies_initial_migration(tmp_path: Path) -> None:
    database_path = tmp_path / "database" / "kosha.sqlite3"
    database = Database(database_path)

    database.initialize()

    assert database_path.is_file()

    with database.connection() as connection:
        tables = {
            row["name"]
            for row in connection.execute(
                """
                SELECT name
                FROM sqlite_master
                WHERE type = 'table'
                """
            ).fetchall()
        }

        assert "schema_migrations" in tables
        assert "app_metadata" in tables

        migration = connection.execute(
            """
            SELECT version, name, checksum
            FROM schema_migrations
            """
        ).fetchone()

        assert migration["version"] == 1
        assert migration["name"] == "initial_schema"
        assert len(migration["checksum"]) == 64


def test_database_uses_expected_sqlite_pragmas(tmp_path: Path) -> None:
    database = Database(tmp_path / "database" / "kosha.sqlite3")
    database.initialize()

    with database.connection() as connection:
        journal_mode = connection.execute("PRAGMA journal_mode").fetchone()[0]

        foreign_keys = connection.execute("PRAGMA foreign_keys").fetchone()[0]

        busy_timeout = connection.execute("PRAGMA busy_timeout").fetchone()[0]

        synchronous = connection.execute("PRAGMA synchronous").fetchone()[0]

    assert journal_mode.lower() == "wal"
    assert foreign_keys == 1
    assert busy_timeout == 5_000
    assert synchronous == 2


def test_migrations_are_idempotent_across_restarts(tmp_path: Path) -> None:
    database = Database(tmp_path / "database" / "kosha.sqlite3")

    database.initialize()

    with database.connection() as connection:
        initial_history = [
            tuple(row)
            for row in connection.execute(
                """
                SELECT version, name, checksum, applied_at
                FROM schema_migrations
                ORDER BY version
                """
            ).fetchall()
        ]

    database.initialize()

    with database.connection() as connection:
        final_history = [
            tuple(row)
            for row in connection.execute(
                """
                SELECT version, name, checksum, applied_at
                FROM schema_migrations
                ORDER BY version
                """
            ).fetchall()
        ]

    assert initial_history
    assert final_history == initial_history


def test_applied_migration_checksum_cannot_change(tmp_path: Path) -> None:
    database_path = tmp_path / "database" / "kosha.sqlite3"
    migrations_dir = tmp_path / "migrations"

    write_migration(
        migrations_dir,
        "0001_initial.sql",
        """
        CREATE TABLE sample (
            id INTEGER PRIMARY KEY
        );
        """,
    )

    database = Database(
        database_path,
        migrations_dir=migrations_dir,
    )

    database.initialize()

    write_migration(
        migrations_dir,
        "0001_initial.sql",
        """
        CREATE TABLE sample (
            id INTEGER PRIMARY KEY,
            name TEXT
        );
        """,
    )

    with pytest.raises(DatabaseError, match="checksum mismatch"):
        database.initialize()


def test_database_rejects_missing_applied_migration_file(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "database" / "kosha.sqlite3"
    migrations_dir = tmp_path / "migrations"

    write_migration(
        migrations_dir,
        "0001_initial.sql",
        "CREATE TABLE sample (id INTEGER PRIMARY KEY);",
    )

    database = Database(
        database_path,
        migrations_dir=migrations_dir,
    )

    database.initialize()

    (migrations_dir / "0001_initial.sql").unlink()

    with pytest.raises(
        DatabaseError,
        match="not present in this application",
    ):
        database.initialize()


def test_migration_versions_must_be_sequential(
    tmp_path: Path,
) -> None:
    migrations_dir = tmp_path / "migrations"

    write_migration(
        migrations_dir,
        "0002_second.sql",
        "CREATE TABLE sample (id INTEGER PRIMARY KEY);",
    )

    database = Database(
        tmp_path / "database" / "kosha.sqlite3",
        migrations_dir=migrations_dir,
    )

    with pytest.raises(DatabaseError, match="must be sequential"):
        database.initialize()


def test_failed_migration_rolls_back_its_schema_changes(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "database" / "kosha.sqlite3"
    migrations_dir = tmp_path / "migrations"

    write_migration(
        migrations_dir,
        "0001_invalid.sql",
        """
        CREATE TABLE should_rollback (
            id INTEGER PRIMARY KEY
        );

        THIS IS NOT VALID SQL;
        """,
    )

    database = Database(
        database_path,
        migrations_dir=migrations_dir,
    )

    with pytest.raises(DatabaseError, match="migration 0001"):
        database.initialize()

    with closing(sqlite3.connect(database_path)) as connection:
        table = connection.execute(
            """
            SELECT name
            FROM sqlite_master
            WHERE type = 'table'
              AND name = 'should_rollback'
            """
        ).fetchone()

        applied_count = connection.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0]

    assert table is None
    assert applied_count == 0


def test_database_detects_corrupted_database_file(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "database" / "kosha.sqlite3"
    database_path.parent.mkdir(parents=True)

    database_path.write_bytes(b"this is not a SQLite database")

    database = Database(database_path)

    with pytest.raises(DatabaseError):
        database.initialize()


def test_database_rejects_relative_paths() -> None:
    database = Database(Path("relative/kosha.sqlite3"))

    with pytest.raises(DatabaseError, match="must be absolute"):
        database.initialize()


@pytest.mark.skipif(os.name != "posix", reason="Unix permissions required")
def test_database_restricts_directory_and_file_permissions(
    tmp_path: Path,
) -> None:
    database_dir = tmp_path / "database"
    database_path = database_dir / "kosha.sqlite3"

    database = Database(database_path)
    database.initialize()

    directory_mode = database_dir.stat().st_mode & 0o777
    file_mode = database_path.stat().st_mode & 0o777

    assert directory_mode == 0o700
    assert file_mode == 0o600


@pytest.mark.skipif(os.name != "posix", reason="Unix symbolic links required")
def test_database_rejects_symbolic_link_database_file(
    tmp_path: Path,
) -> None:
    database_dir = tmp_path / "database"
    database_dir.mkdir()

    external_database = tmp_path / "external.sqlite3"

    with closing(sqlite3.connect(external_database)) as connection:
        connection.execute("CREATE TABLE external_data (id INTEGER)")

    database_path = database_dir / "kosha.sqlite3"
    database_path.symlink_to(external_database)

    database = Database(database_path)

    with pytest.raises(DatabaseError, match="regular file"):
        database.initialize()


@pytest.mark.skipif(os.name != "posix", reason="Unix symbolic links required")
def test_database_rejects_symbolic_link_directory(
    tmp_path: Path,
) -> None:
    external_dir = tmp_path / "external"
    external_dir.mkdir()

    database_dir = tmp_path / "database"
    database_dir.symlink_to(external_dir)

    database = Database(database_dir / "kosha.sqlite3")

    with pytest.raises(DatabaseError, match="regular directory"):
        database.initialize()


def test_transaction_commits_successful_work(tmp_path: Path) -> None:
    database = Database(tmp_path / "database" / "kosha.sqlite3")
    database.initialize()

    with database.transaction() as connection:
        connection.execute(
            """
            INSERT INTO app_metadata (
                key,
                value,
                created_at,
                updated_at
            )
            VALUES (?, ?, ?, ?)
            """,
            (
                "test.key",
                "test.value",
                "2026-12-07T00:00:00+00:00",
                "2026-12-07T00:00:00+00:00",
            ),
        )

    with database.connection() as connection:
        row = connection.execute(
            "SELECT value FROM app_metadata WHERE key = ?",
            ("test.key",),
        ).fetchone()

    assert row["value"] == "test.value"


def test_transaction_rolls_back_failed_work(tmp_path: Path) -> None:
    database = Database(tmp_path / "database" / "kosha.sqlite3")
    database.initialize()

    with pytest.raises(RuntimeError, match="simulated failure"):
        with database.transaction() as connection:
            connection.execute(
                """
                INSERT INTO app_metadata (
                    key,
                    value,
                    created_at,
                    updated_at
                )
                VALUES (?, ?, ?, ?)
                """,
                (
                    "rollback.test",
                    "must-not-persist",
                    "2026-12-07T00:00:00+00:00",
                    "2026-12-07T00:00:00+00:00",
                ),
            )

            raise RuntimeError("simulated failure")

    with database.connection() as connection:
        row = connection.execute(
            "SELECT value FROM app_metadata WHERE key = ?",
            ("rollback.test",),
        ).fetchone()

    assert row is None
