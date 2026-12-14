"""Application service for indexing extracted documents with SQLite FTS5."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from uuid import UUID

from kosha_core.documents.models import DocumentStatus
from kosha_core.documents.text_extraction import DocumentTextExtractionService
from kosha_core.persistence.repositories.document_extractions import (
    DocumentExtractionRepository,
)
from kosha_core.persistence.repositories.document_search_index import (
    DocumentSearchIndexRepository,
)
from kosha_core.persistence.repositories.documents import DocumentRepository

logger = logging.getLogger("kosha_core.documents.search_index")


class DocumentSearchIndexError(RuntimeError):
    """Raised when a document cannot be indexed consistently."""


@dataclass(frozen=True, slots=True)
class DocumentSearchIndexReconciliation:
    """Summary of a search index reconciliation pass."""

    documents_scanned: int
    indexed_documents: int
    unchanged_documents: int
    failed_documents: int


class DocumentSearchIndexService:
    """Keeps extracted, ready documents represented in the local FTS5 index."""

    def __init__(
        self,
        documents: DocumentRepository,
        extractions: DocumentExtractionRepository,
        text_reader: DocumentTextExtractionService,
        search_index: DocumentSearchIndexRepository,
    ) -> None:
        self._documents = documents
        self._extractions = extractions
        self._text_reader = text_reader
        self._search_index = search_index

    def index_document(self, document_id: UUID) -> bool:
        """Index one ready document when its indexed version is missing or stale.

        Returns True when the index was inserted or replaced.
        Returns False when the document does not need indexing.
        """

        document = self._documents.get(document_id)

        if document is None or document.status != DocumentStatus.READY:
            return False

        extraction = self._extractions.get(document_id)

        if extraction is None:
            raise DocumentSearchIndexError("A ready document does not have extraction metadata.")

        current_state = self._search_index.get_state(document_id)

        if (
            current_state is not None
            and current_state.content_sha256 == extraction.content_sha256
            and current_state.original_filename == document.original_filename
        ):
            return False

        # get_text verifies the extracted artifact against its persisted
        # SHA-256 checksum before the content is sent to the index.
        verified_extraction, extracted_text = self._text_reader.get_text(
            document_id,
        )

        if verified_extraction.content_sha256 != extraction.content_sha256:
            raise DocumentSearchIndexError(
                "Document extraction metadata changed during search indexing."
            )

        self._search_index.upsert(
            document_id=document_id,
            original_filename=document.original_filename,
            extracted_text=extracted_text,
            content_sha256=verified_extraction.content_sha256,
        )

        return True

    def reconcile(self) -> DocumentSearchIndexReconciliation:
        """Index ready documents that are missing or stale.

        This is safe to run repeatedly. Existing index entries with matching
        filenames and extraction checksums are left untouched.
        """

        scanned = 0
        indexed = 0
        unchanged = 0
        failed = 0

        limit = 200
        offset = 0

        while True:
            documents, total = self._documents.list(
                limit=limit,
                offset=offset,
            )

            if not documents:
                break

            for document in documents:
                if document.status != DocumentStatus.READY:
                    continue

                scanned += 1

                try:
                    changed = self.index_document(document.id)

                    if changed:
                        indexed += 1
                    else:
                        unchanged += 1

                except Exception:
                    failed += 1

                    logger.exception(
                        "Could not index document %s.",
                        document.id,
                    )

            offset += len(documents)

            if offset >= total:
                break

        return DocumentSearchIndexReconciliation(
            documents_scanned=scanned,
            indexed_documents=indexed,
            unchanged_documents=unchanged,
            failed_documents=failed,
        )
