"""SQLite repository for extracted document text metadata."""

from __future__ import annotations

import sqlite3
from uuid import UUID

from kosha_core.documents.errors import DocumentRepositoryError
from kosha_core.documents.extraction_models import DocumentExtractionRecord
from kosha_core.documents.models import DocumentRecord, DocumentStatus
from kosha_core.persistence.database import Database, DatabaseError

EXTRACTION_SELECT = """
    SELECT
        document_id,
        extractor_name,
        extractor_version,
        encoding,
        content_storage_key,
        content_sha256,
        character_count,
        word_count,
        page_count,
        extracted_at
    FROM document_extractions
"""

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


class DocumentExtractionRepository:
    """Persists extraction metadata and completes document processing."""

    def __init__(self, database: Database) -> None:
        self._database = database

    def complete(
        self,
        extraction: DocumentExtractionRecord,
    ) -> DocumentRecord:
        """Persist extraction metadata and atomically mark its document ready."""

        try:
            with self._database.transaction() as connection:
                connection.execute(
                    """
                    INSERT INTO document_extractions (
                        document_id,
                        extractor_name,
                        extractor_version,
                        encoding,
                        content_storage_key,
                        content_sha256,
                        character_count,
                        word_count,
                        page_count,
                        extracted_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(document_id) DO UPDATE SET
                        extractor_name = excluded.extractor_name,
                        extractor_version = excluded.extractor_version,
                        encoding = excluded.encoding,
                        content_storage_key = excluded.content_storage_key,
                        content_sha256 = excluded.content_sha256,
                        character_count = excluded.character_count,
                        word_count = excluded.word_count,
                        page_count = excluded.page_count,
                        extracted_at = excluded.extracted_at
                    """,
                    (
                        str(extraction.document_id),
                        extraction.extractor_name,
                        extraction.extractor_version,
                        extraction.encoding,
                        extraction.content_storage_key,
                        extraction.content_sha256,
                        extraction.character_count,
                        extraction.word_count,
                        extraction.page_count,
                        extraction.extracted_at,
                    ),
                )

                cursor = connection.execute(
                    """
                    UPDATE documents
                    SET
                        status = ?,
                        error_code = NULL,
                        updated_at = ?,
                        processed_at = ?
                    WHERE id = ?
                    """,
                    (
                        DocumentStatus.READY.value,
                        extraction.extracted_at,
                        extraction.extracted_at,
                        str(extraction.document_id),
                    ),
                )

                if cursor.rowcount != 1:
                    raise DocumentRepositoryError(
                        "The document could not be found while completing extraction."
                    )

                row = connection.execute(
                    f"""
                    {DOCUMENT_SELECT}
                    WHERE id = ?
                    """,
                    (str(extraction.document_id),),
                ).fetchone()

                if row is None:
                    raise DocumentRepositoryError("Completed document could not be retrieved.")

                return DocumentRecord.model_validate(dict(row))

        except (DatabaseError, sqlite3.Error) as error:
            raise DocumentRepositoryError("Cannot persist document extraction metadata.") from error

    def get(self, document_id: UUID) -> DocumentExtractionRecord | None:
        """Retrieve extraction metadata for one document."""

        try:
            with self._database.connection() as connection:
                row = connection.execute(
                    f"""
                    {EXTRACTION_SELECT}
                    WHERE document_id = ?
                    """,
                    (str(document_id),),
                ).fetchone()

        except (DatabaseError, sqlite3.Error) as error:
            raise DocumentRepositoryError(
                "Cannot retrieve document extraction metadata."
            ) from error

        if row is None:
            return None

        try:
            return DocumentExtractionRecord.model_validate(dict(row))
        except Exception as error:
            raise DocumentRepositoryError(
                "Stored document extraction metadata is invalid."
            ) from error
