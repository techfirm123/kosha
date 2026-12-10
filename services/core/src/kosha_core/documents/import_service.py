"""Application service for importing documents into Kosha."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from kosha_core.documents.errors import (
    DocumentAlreadyExistsError,
    DocumentImportError,
)
from kosha_core.documents.models import DocumentRecord, DocumentStatus
from kosha_core.documents.storage import DocumentStorage
from kosha_core.persistence.repositories.documents import DocumentRepository


class DocumentImportService:
    """Coordinates managed file storage and document metadata persistence.

    The service stores document bytes before creating the metadata record.
    If metadata persistence fails, the newly stored object is removed.
    """

    def __init__(
        self,
        repository: DocumentRepository,
        storage: DocumentStorage,
    ) -> None:
        self._repository = repository
        self._storage = storage

    def import_file(self, source_path: Path) -> DocumentRecord:
        """Import one supported local file into the document library."""

        document_id = uuid4()
        stored_document = self._storage.store(source_path, document_id)

        try:
            existing_document = self._repository.find_by_sha256(stored_document.sha256)

            if existing_document is not None:
                raise DocumentAlreadyExistsError(
                    "A document with identical content already exists."
                )

            timestamp = datetime.now(UTC).isoformat()

            record = DocumentRecord(
                id=document_id,
                original_filename=stored_document.filename,
                file_extension=stored_document.extension,
                media_type=stored_document.media_type,
                size_bytes=stored_document.size_bytes,
                sha256=stored_document.sha256,
                storage_key=stored_document.storage_key,
                status=DocumentStatus.IMPORTED,
                error_code=None,
                created_at=timestamp,
                updated_at=timestamp,
                processed_at=None,
            )

            return self._repository.create(record)

        except Exception:
            self._remove_stored_object(stored_document.storage_key)
            raise

    def _remove_stored_object(self, storage_key: str) -> None:
        """Remove a newly stored object after an unsuccessful import."""

        try:
            self._storage.delete(storage_key)
        except Exception as error:
            raise DocumentImportError(
                "Document import failed and its stored file could not be cleaned up."
            ) from error
