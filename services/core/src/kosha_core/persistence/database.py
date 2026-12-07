"""SQLite database lifecycle, connections and schema migrations."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path

BUSY_TIMEOUT_MS = 5_000

MIGRATION_FILENAME = re.compile(
    r"^(?P<version>[0-9]{4})_(?P<name>[a-z0-9][a-z0-9_]*)\.sql$"
)

MIGRATION_TABLE = "schema_migrations"

EXPECTED_MIGRATION_COLUMNS = [
    "version",
    "name",
    "checksum",
    "applied_at",
]


class DatabaseError(RuntimeError):
    """Raised when the local database cannot be safely initialized or used."""


@dataclass(frozen=True, slots=True)
class Migration:
    """An immutable SQL migration discovered from the application package."""

    version: int
    name: str
    checksum: str
    sql: str


class Database:
    """Owns the SQLite database file and its schema lifecycle.

    The class deliberately does not maintain a shared connection.
    Each operation opens and closes its own connection, which keeps
    connection ownership explicit and avoids cross-thread connection use.
    """

    def __init__(
        self,
        path: Path,
        *,
        migrations_dir: Path | None = None,
    ) -> None:
        self.path = Path(path).expanduser()
        self.migrations_dir = migrations_dir

    def initialize(self) -> None:
        """Create secure storage and apply all pending migrations."""

        if not self.path.is_absolute():
            raise DatabaseError("Kosha database path must be absolute.")

        self._prepare_storage()

        connection = self._open_connection()

        try:
            self._enable_wal(connection)
            self._ensure_migration_table(connection)

            migrations = self._load_migrations()
            self._apply_migrations(connection, migrations)

            self._verify_integrity(connection)
            self._verify_foreign_keys(connection)

        except DatabaseError:
            raise

        except sqlite3.Error as error:
            raise DatabaseError(
                f"Cannot initialize Kosha SQLite database: {error}"
            ) from error

        finally:
            connection.close()

        self._validate_database_file()
        self._secure_file(self.path)

    def connect(self) -> sqlite3.Connection:
        """Open an independent connection to an initialized database."""

        self._validate_database_file()

        return self._open_connection()

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        """Yield a connection and always close it after use."""

        connection = self.connect()

        try:
            yield connection
        finally:
            connection.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Run a unit of work in an explicit write transaction."""

        with self.connection() as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                yield connection
                connection.commit()

            except BaseException:
                if connection.in_transaction:
                    connection.rollback()
                raise

    # --------------------------------------------------
    # Storage preparation
    # --------------------------------------------------

    def _prepare_storage(self) -> None:
        directory = self.path.parent

        try:
            directory.mkdir(
                parents=True,
                exist_ok=True,
                mode=0o700,
            )
        except OSError as error:
            raise DatabaseError(
                f"Cannot create Kosha database directory: {error}"
            ) from error

        self._validate_database_directory()
        self._secure_directory(directory)

        # Create the file with restrictive permissions before SQLite opens it.
        flags = os.O_CREAT | os.O_EXCL | os.O_RDWR

        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW

        try:
            descriptor = os.open(
                self.path,
                flags,
                0o600,
            )
        except FileExistsError:
            pass
        except OSError as error:
            raise DatabaseError(
                f"Cannot create Kosha database file: {error}"
            ) from error
        else:
            os.close(descriptor)

        self._validate_database_file()
        self._secure_file(self.path)

    def _validate_database_directory(self) -> None:
        try:
            metadata = self.path.parent.lstat()
        except OSError as error:
            raise DatabaseError(
                f"Cannot inspect Kosha database directory: {error}"
            ) from error

        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
            raise DatabaseError(
                "Kosha database directory must be a regular directory."
            )

    def _validate_database_file(self) -> None:
        try:
            metadata = self.path.lstat()
        except FileNotFoundError as error:
            raise DatabaseError(
                "Kosha database has not been initialized."
            ) from error
        except OSError as error:
            raise DatabaseError(
                f"Cannot inspect Kosha database file: {error}"
            ) from error

        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
            raise DatabaseError(
                "Kosha database path must refer to a regular file."
            )

    @staticmethod
    def _secure_directory(path: Path) -> None:
        if os.name != "posix":
            return

        try:
            os.chmod(path, 0o700)
        except OSError as error:
            raise DatabaseError(
                f"Cannot secure Kosha database directory: {error}"
            ) from error

    @staticmethod
    def _secure_file(path: Path) -> None:
        if os.name != "posix":
            return

        try:
            os.chmod(path, 0o600)
        except OSError as error:
            raise DatabaseError(
                f"Cannot secure Kosha database file: {error}"
            ) from error

    # --------------------------------------------------
    # Connections and SQLite configuration
    # --------------------------------------------------

    def _open_connection(self) -> sqlite3.Connection:
        connection: sqlite3.Connection | None = None

        try:
            connection = sqlite3.connect(
                str(self.path),
                timeout=BUSY_TIMEOUT_MS / 1_000,
                isolation_level=None,
            )

            connection.row_factory = sqlite3.Row

            connection.execute(
                f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}"
            )
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA synchronous = FULL")

            return connection

        except sqlite3.Error as error:
            if connection is not None:
                connection.close()

            raise DatabaseError(
                f"Cannot open Kosha SQLite database: {error}"
            ) from error

    @staticmethod
    def _enable_wal(connection: sqlite3.Connection) -> None:
        try:
            result = connection.execute(
                "PRAGMA journal_mode = WAL"
            ).fetchone()

            if result is None or str(result[0]).lower() != "wal":
                raise DatabaseError(
                    "SQLite could not enable write-ahead logging."
                )

            connection.execute("PRAGMA synchronous = FULL")

        except sqlite3.Error as error:
            raise DatabaseError(
                f"Cannot configure Kosha SQLite journaling: {error}"
            ) from error

    # --------------------------------------------------
    # Migration history
    # --------------------------------------------------

    @staticmethod
    def _ensure_migration_table(
        connection: sqlite3.Connection,
    ) -> None:
        try:
            connection.execute("BEGIN IMMEDIATE")

            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    checksum TEXT NOT NULL,
                    applied_at TEXT NOT NULL
                )
                """
            )

            columns = [
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(schema_migrations)"
                ).fetchall()
            ]

            if columns != EXPECTED_MIGRATION_COLUMNS:
                raise DatabaseError(
                    "Kosha schema migration history has an unexpected structure."
                )

            connection.commit()

        except BaseException:
            if connection.in_transaction:
                connection.rollback()
            raise

    # --------------------------------------------------
    # Migration discovery
    # --------------------------------------------------

    def _load_migrations(self) -> list[Migration]:
        if self.migrations_dir is None:
            migration_root = files(
                "kosha_core.persistence.migrations"
            )

            entries = [
                entry
                for entry in migration_root.iterdir()
                if entry.is_file() and entry.name.endswith(".sql")
            ]

            sources = [
                (entry.name, entry.read_bytes())
                for entry in entries
            ]

        else:
            if not self.migrations_dir.is_dir():
                raise DatabaseError(
                    "Kosha migrations directory does not exist."
                )

            sources = [
                (entry.name, entry.read_bytes())
                for entry in self.migrations_dir.iterdir()
                if entry.is_file() and entry.suffix == ".sql"
            ]

        sources.sort(key=lambda item: item[0])

        migrations: list[Migration] = []

        for expected_version, (filename, contents) in enumerate(
            sources,
            start=1,
        ):
            match = MIGRATION_FILENAME.fullmatch(filename)

            if match is None:
                raise DatabaseError(
                    f"Invalid Kosha migration filename: {filename}"
                )

            version = int(match.group("version"))

            if version != expected_version:
                raise DatabaseError(
                    "Kosha migration versions must be sequential "
                    f"starting at 0001; expected {expected_version:04d}, "
                    f"found {filename}."
                )

            try:
                sql = contents.decode("utf-8")
            except UnicodeDecodeError as error:
                raise DatabaseError(
                    f"Kosha migration is not valid UTF-8: {filename}"
                ) from error

            if not sql.strip():
                raise DatabaseError(
                    f"Kosha migration is empty: {filename}"
                )

            migrations.append(
                Migration(
                    version=version,
                    name=match.group("name"),
                    checksum=hashlib.sha256(contents).hexdigest(),
                    sql=sql,
                )
            )

        # An empty migration set is checked later, after reading the
        # applied migration history. That allows us to distinguish a
        # new empty database from one whose applied migrations vanished.
        return migrations

    # --------------------------------------------------
    # Migration application
    # --------------------------------------------------

    def _apply_migrations(
        self,
        connection: sqlite3.Connection,
        migrations: list[Migration],
    ) -> None:
        try:
            rows = connection.execute(
                """
                SELECT version, name, checksum
                FROM schema_migrations
                ORDER BY version
                """
            ).fetchall()

        except sqlite3.Error as error:
            raise DatabaseError(
                f"Cannot read Kosha migration history: {error}"
            ) from error

        applied = {
            int(row["version"]): row
            for row in rows
        }

        migration_versions = {
            migration.version
            for migration in migrations
        }

        unknown_versions = set(applied).difference(migration_versions)

        if unknown_versions:
            versions = ", ".join(
                str(version)
                for version in sorted(unknown_versions)
            )

            raise DatabaseError(
                "Database contains migration versions that are not "
                f"present in this application: {versions}."
            )

        # A new database must never initialize without its initial schema.
        # This check deliberately follows the applied-history comparison.
        if not migrations:
            raise DatabaseError(
                "No Kosha database migrations were found."
            )

        for migration in migrations:
            existing = applied.get(migration.version)

            if existing is not None:
                self._validate_applied_migration(
                    migration,
                    existing,
                )
                continue

            # Do not apply an older missing migration after a newer
            # migration has already been recorded.
            if any(
                version > migration.version
                for version in applied
            ):
                raise DatabaseError(
                    "Kosha migration history contains a version gap "
                    f"before migration {migration.version:04d}."
                )

            self._apply_migration(connection, migration)

            applied[migration.version] = {
                "version": migration.version,
                "name": migration.name,
                "checksum": migration.checksum,
            }

    @staticmethod
    def _validate_applied_migration(
        migration: Migration,
        applied: sqlite3.Row | dict[str, object],
    ) -> None:
        if applied["name"] != migration.name:
            raise DatabaseError(
                f"Kosha migration name changed for version "
                f"{migration.version:04d}."
            )

        if applied["checksum"] != migration.checksum:
            raise DatabaseError(
                f"Kosha migration checksum mismatch for version "
                f"{migration.version:04d}. Applied migrations are immutable."
            )

    def _apply_migration(
        self,
        connection: sqlite3.Connection,
        migration: Migration,
    ) -> None:
        try:
            connection.execute("BEGIN IMMEDIATE")

            self._execute_migration_sql(
                connection,
                migration.sql,
            )

            connection.execute(
                """
                INSERT INTO schema_migrations (
                    version,
                    name,
                    checksum,
                    applied_at
                )
                VALUES (?, ?, ?, ?)
                """,
                (
                    migration.version,
                    migration.name,
                    migration.checksum,
                    datetime.now(UTC).isoformat(),
                ),
            )

            connection.commit()

        except BaseException as error:
            if connection.in_transaction:
                connection.rollback()

            if isinstance(error, DatabaseError):
                raise

            if isinstance(error, sqlite3.Error):
                raise DatabaseError(
                    f"Kosha migration {migration.version:04d} "
                    f"({migration.name}) failed: {error}"
                ) from error

            raise

    @staticmethod
    def _execute_migration_sql(
        connection: sqlite3.Connection,
        script: str,
    ) -> None:
        """Execute a SQL script statement-by-statement inside a transaction."""

        buffer = ""

        for line in script.splitlines(keepends=True):
            buffer += line

            if not sqlite3.complete_statement(buffer):
                continue

            statement = buffer.strip()
            buffer = ""

            if not statement:
                continue

            normalized = re.sub(
                r"/\*.*?\*/|--[^\n]*",
                " ",
                statement,
                flags=re.DOTALL,
            ).strip()

            if re.match(
                r"(?i)^(BEGIN|COMMIT|END|ROLLBACK|SAVEPOINT|RELEASE)\b",
                normalized,
            ):
                raise DatabaseError(
                    "Kosha migration files must not control transactions."
                )

            connection.execute(statement)

        if buffer.strip():
            remainder = re.sub(
                r"/\*.*?\*/|--[^\n]*",
                " ",
                buffer,
                flags=re.DOTALL,
            ).strip()

            if remainder:
                raise DatabaseError(
                    "Kosha migration contains an incomplete SQL statement."
                )

    # --------------------------------------------------
    # Database verification
    # --------------------------------------------------

    @staticmethod
    def _verify_integrity(
        connection: sqlite3.Connection,
    ) -> None:
        try:
            result = connection.execute(
                "PRAGMA quick_check"
            ).fetchone()

            if result is None or str(result[0]).lower() != "ok":
                detail = str(result[0]) if result else "No result"

                raise DatabaseError(
                    f"Kosha database integrity check failed: {detail}"
                )

        except sqlite3.Error as error:
            raise DatabaseError(
                f"Cannot verify Kosha database integrity: {error}"
            ) from error

    @staticmethod
    def _verify_foreign_keys(
        connection: sqlite3.Connection,
    ) -> None:
        try:
            violations = connection.execute(
                "PRAGMA foreign_key_check"
            ).fetchall()

            if violations:
                raise DatabaseError(
                    "Kosha database contains foreign-key violations."
                )

        except sqlite3.Error as error:
            raise DatabaseError(
                f"Cannot verify Kosha database foreign keys: {error}"
            ) from error