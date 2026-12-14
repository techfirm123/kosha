"""SQLite repository for the local FTS5 document search index."""

from __future__ import annotations

import hashlib
import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from kosha_core.persistence.database import Database, DatabaseError

MAX_INDEXED_TEXT_BYTES = 100 * 1024 * 1024

SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")


class DocumentSearchIndexRepositoryError(RuntimeError):
    """Raised when the document search index cannot be safely updated."""


@dataclass(frozen=True, slots=True)
class DocumentSearchIndexState:
    """Metadata describing the current indexed version of a document."""

    rowid: int
    original_filename: str
    content_sha256: str
    indexed_at: str


class DocumentSearchIndexRepository:
    """Manages FTS5 entries and their document metadata."""

    def __init__(self, database: Database) -> None:
        self._database = database

    def get_state(
        self,
        document_id: UUID,
    ) -> DocumentSearchIndexState | None:
        """Retrieve the indexed state for one document."""

        try:
            with self._database.connection() as connection:
                row = connection.execute(
                    """
                    SELECT
                        rowid,
                        original_filename,
                        content_sha256,
                        indexed_at
                    FROM document_search_entries
                    WHERE document_id = ?
                    """,
                    (str(document_id),),
                ).fetchone()

        except (DatabaseError, sqlite3.Error) as error:
            raise DocumentSearchIndexRepositoryError(
                "Cannot retrieve document search index state."
            ) from error

        if row is None:
            return None

        return DocumentSearchIndexState(
            rowid=int(row["rowid"]),
            original_filename=str(row["original_filename"]),
            content_sha256=str(row["content_sha256"]),
            indexed_at=str(row["indexed_at"]),
        )

    def upsert(
        self,
        document_id: UUID,
        original_filename: str,
        extracted_text: str,
        content_sha256: str,
    ) -> None:
        """Atomically replace the indexed representation of a document."""

        self._validate_entry(
            original_filename,
            extracted_text,
            content_sha256,
        )

        indexed_at = datetime.now(UTC).isoformat()

        try:
            with self._database.transaction() as connection:
                # Ensure replaced index terms are not recoverable from
                # ordinary free pages in the SQLite database file.
                connection.execute("PRAGMA secure_delete = ON")

                existing = connection.execute(
                    """
                    SELECT rowid
                    FROM document_search_entries
                    WHERE document_id = ?
                    """,
                    (str(document_id),),
                ).fetchone()

                if existing is None:
                    cursor = connection.execute(
                        """
                        INSERT INTO document_search_entries (
                            document_id,
                            original_filename,
                            content_sha256,
                            indexed_at
                        )
                        VALUES (?, ?, ?, ?)
                        """,
                        (
                            str(document_id),
                            original_filename,
                            content_sha256,
                            indexed_at,
                        ),
                    )

                    if cursor.lastrowid is None:
                        raise DocumentSearchIndexRepositoryError(
                            "Could not allocate a document search index row."
                        )

                    rowid = int(cursor.lastrowid)

                else:
                    rowid = int(existing["rowid"])

                    connection.execute(
                        """
                        DELETE FROM document_search_fts
                        WHERE rowid = ?
                        """,
                        (rowid,),
                    )

                    connection.execute(
                        """
                        UPDATE document_search_entries
                        SET
                            original_filename = ?,
                            content_sha256 = ?,
                            indexed_at = ?
                        WHERE document_id = ?
                        """,
                        (
                            original_filename,
                            content_sha256,
                            indexed_at,
                            str(document_id),
                        ),
                    )

                connection.execute(
                    """
                    INSERT INTO document_search_fts (
                        rowid,
                        original_filename,
                        extracted_text
                    )
                    VALUES (?, ?, ?)
                    """,
                    (
                        rowid,
                        original_filename,
                        extracted_text,
                    ),
                )

        except DocumentSearchIndexRepositoryError:
            raise

        except (DatabaseError, sqlite3.Error) as error:
            raise DocumentSearchIndexRepositoryError(
                "Cannot update the document search index."
            ) from error

    @staticmethod
    def _validate_entry(
        original_filename: str,
        extracted_text: str,
        content_sha256: str,
    ) -> None:
        if (
            not isinstance(original_filename, str)
            or not original_filename.strip()
            or len(original_filename) > 255
        ):
            raise ValueError("Document search filename is invalid.")

        if not isinstance(extracted_text, str):
            raise ValueError("Extracted document text must be a string.")

        content_bytes = extracted_text.encode("utf-8")

        if len(content_bytes) > MAX_INDEXED_TEXT_BYTES:
            raise ValueError("Extracted document text exceeds the search index limit.")

        if not isinstance(content_sha256, str) or SHA256_PATTERN.fullmatch(content_sha256) is None:
            raise ValueError("Document search content checksum is invalid.")

        actual_checksum = hashlib.sha256(content_bytes).hexdigest()

        if actual_checksum != content_sha256:
            raise ValueError("Document search content checksum does not match its text.")
