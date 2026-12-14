"""Coordinates document extraction and subsequent local indexing."""

from __future__ import annotations

import logging
from uuid import UUID

from kosha_core.documents.docx_extraction import DocxTextExtractionService
from kosha_core.documents.extraction_models import DocumentExtractionRecord
from kosha_core.documents.models import DocumentRecord, DocumentStatus
from kosha_core.documents.pdf_extraction import PdfTextExtractionService
from kosha_core.documents.search_index import DocumentSearchIndexService
from kosha_core.documents.text_extraction import DocumentTextExtractionService

logger = logging.getLogger("kosha_core.documents.extraction_service")


class DocumentExtractionCoordinator:
    """Dispatches extraction work and indexes successfully extracted documents."""

    def __init__(
        self,
        text_extractor: DocumentTextExtractionService,
        pdf_extractor: PdfTextExtractionService,
        docx_extractor: DocxTextExtractionService,
        search_indexer: DocumentSearchIndexService | None = None,
    ) -> None:
        self._text_extractor = text_extractor
        self._pdf_extractor = pdf_extractor
        self._docx_extractor = docx_extractor
        self._search_indexer = search_indexer

    def process(self, document: DocumentRecord) -> DocumentRecord:
        """Process one document and index it when extraction succeeds."""

        if document.file_extension == ".pdf":
            processed = self._pdf_extractor.process(document)

        elif document.file_extension == ".docx":
            processed = self._docx_extractor.process(document)

        else:
            processed = self._text_extractor.process(document)

        return self._index_if_ready(processed)

    def process_pending(self) -> tuple[DocumentRecord, ...]:
        """Recover pending extraction jobs and index their successful results."""

        text_results = self._text_extractor.process_pending()
        pdf_results = self._pdf_extractor.process_pending()
        docx_results = self._docx_extractor.process_pending()

        processed_documents = (
            *text_results,
            *pdf_results,
            *docx_results,
        )

        return tuple(self._index_if_ready(document) for document in processed_documents)

    def get_text(
        self,
        document_id: UUID,
    ) -> tuple[DocumentExtractionRecord, str]:
        """Retrieve extracted content and its metadata with integrity checking."""

        return self._text_extractor.get_text(document_id)

    def _index_if_ready(self, document: DocumentRecord) -> DocumentRecord:
        """Attempt indexing without invalidating a successful extraction."""

        if self._search_indexer is None or document.status != DocumentStatus.READY:
            return document

        try:
            self._search_indexer.index_document(document.id)

        except Exception:
            logger.exception(
                "Document %s is ready, but search indexing failed. "
                "Startup reconciliation will retry.",
                document.id,
            )

        return document
