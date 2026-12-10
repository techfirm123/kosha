"""SQLite repository for document metadata."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from uuid import UUID

from kosha_core.documents.errors import (
    DocumentAlreadyExistsError,
    DocumentRepositoryError,
)
from kosha_core.documents.models import DocumentRecord, DocumentStatus
from kosha_core.persistence.database import Database, DatabaseError

DOCUMENT_SELECT = """
    SELECT
        id,
        original_filename,
        file_extension,
        media_type,
        size_bytes,
        sha256,
        storage_key,
        status,
        error_code,
        created_at,
        updated_at,
        processed_at
    FROM documents
"""


def _utc_timestamp() -> str:
    """Return an ISO-8601 UTC timestamp."""

    return datetime.now(UTC).isoformat()


class DocumentRepository:
    """Provides transactional access to document metadata."""

    def __init__(self, database: Database) -> None:
        self._database = database

    def create(self, document: DocumentRecord) -> DocumentRecord:
        """Persist a new document record."""

        try:
            with self._database.transaction() as connection:
                connection.execute(
                    """
                    INSERT INTO documents (
                        id,
                        original_filename,
                        file_extension,
                        media_type,
                        size_bytes,
                        sha256,
                        storage_key,
                        status,
                        error_code,
                        created_at,
                        updated_at,
                        processed_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(document.id),
                        document.original_filename,
                        document.file_extension,
                        document.media_type,
                        document.size_bytes,
                        document.sha256,
                        document.storage_key,
                        document.status.value,
                        document.error_code,
                        document.created_at,
                        document.updated_at,
                        document.processed_at,
                    ),
                )

        except sqlite3.IntegrityError as error:
            if "documents.sha256" in str(error):
                raise DocumentAlreadyExistsError(
                    "A document with identical content already exists."
                ) from error

            raise DocumentRepositoryError(
                "Document metadata violates a database constraint."
            ) from error

        except (DatabaseError, sqlite3.Error) as error:
            raise DocumentRepositoryError("Cannot create document metadata.") from error

        created = self.get(document.id)

        if created is None:
            raise DocumentRepositoryError("Created document could not be retrieved.")

        return created

    def get(self, document_id: UUID) -> DocumentRecord | None:
        """Retrieve one document by its identifier."""

        try:
            with self._database.connection() as connection:
                row = connection.execute(
                    f"""
                    {DOCUMENT_SELECT}
                    WHERE id = ?
                    """,
                    (str(document_id),),
                ).fetchone()

        except (DatabaseError, sqlite3.Error) as error:
            raise DocumentRepositoryError("Cannot retrieve document metadata.") from error

        return self._to_document(row) if row is not None else None

    def find_by_sha256(self, sha256: str) -> DocumentRecord | None:
        """Find an existing document with identical content."""

        try:
            with self._database.connection() as connection:
                row = connection.execute(
                    f"""
                    {DOCUMENT_SELECT}
                    WHERE sha256 = ?
                    """,
                    (sha256,),
                ).fetchone()

        except (DatabaseError, sqlite3.Error) as error:
            raise DocumentRepositoryError("Cannot check for duplicate document content.") from error

        return self._to_document(row) if row is not None else None

    def list(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[tuple[DocumentRecord, ...], int]:
        """List documents ordered by most recently updated."""

        if not 1 <= limit <= 200:
            raise ValueError("Document list limit must be between 1 and 200.")

        if offset < 0:
            raise ValueError("Document list offset cannot be negative.")

        try:
            with self._database.connection() as connection:
                total = connection.execute("SELECT COUNT(*) FROM documents").fetchone()[0]

                rows = connection.execute(
                    f"""
                    {DOCUMENT_SELECT}
                    ORDER BY updated_at DESC, id DESC
                    LIMIT ? OFFSET ?
                    """,
                    (limit, offset),
                ).fetchall()

        except (DatabaseError, sqlite3.Error) as error:
            raise DocumentRepositoryError("Cannot list document metadata.") from error

        documents = tuple(self._to_document(row) for row in rows)

        return documents, int(total)

    def update_status(
        self,
        document_id: UUID,
        status: DocumentStatus,
        *,
        error_code: str | None = None,
    ) -> DocumentRecord | None:
        """Update document processing state.

        A failed document must provide an error code. Other states must
        not retain a previous error code.
        """

        if status == DocumentStatus.FAILED and not error_code:
            raise ValueError("Failed documents require an error code.")

        if status != DocumentStatus.FAILED and error_code is not None:
            raise ValueError("Only failed documents may contain an error code.")

        timestamp = _utc_timestamp()

        processed_at = (
            timestamp
            if status
            in {
                DocumentStatus.READY,
                DocumentStatus.FAILED,
            }
            else None
        )

        try:
            with self._database.transaction() as connection:
                cursor = connection.execute(
                    """
                    UPDATE documents
                    SET
                        status = ?,
                        error_code = ?,
                        updated_at = ?,
                        processed_at = ?
                    WHERE id = ?
                    """,
                    (
                        status.value,
                        error_code,
                        timestamp,
                        processed_at,
                        str(document_id),
                    ),
                )

                if cursor.rowcount == 0:
                    return None

                row = connection.execute(
                    f"""
                    {DOCUMENT_SELECT}
                    WHERE id = ?
                    """,
                    (str(document_id),),
                ).fetchone()

        except (DatabaseError, sqlite3.Error) as error:
            raise DocumentRepositoryError("Cannot update document processing status.") from error

        return self._to_document(row) if row is not None else None

    @staticmethod
    def _to_document(row: sqlite3.Row) -> DocumentRecord:
        """Convert a SQLite row into a validated domain record."""

        try:
            return DocumentRecord.model_validate(dict(row))

        except Exception as error:
            raise DocumentRepositoryError("Stored document metadata is invalid.") from error
