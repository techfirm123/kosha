"""Coordinates format-specific document extraction services."""

from __future__ import annotations

from uuid import UUID

from kosha_core.documents.docx_extraction import DocxTextExtractionService
from kosha_core.documents.models import DocumentRecord
from kosha_core.documents.pdf_extraction import PdfTextExtractionService
from kosha_core.documents.text_extraction import DocumentTextExtractionService


class DocumentExtractionCoordinator:
    """Dispatches extraction work to the appropriate local parser."""

    def __init__(
        self,
        text_extractor: DocumentTextExtractionService,
        pdf_extractor: PdfTextExtractionService,
        docx_extractor: DocxTextExtractionService,
    ) -> None:
        self._text_extractor = text_extractor
        self._pdf_extractor = pdf_extractor
        self._docx_extractor = docx_extractor

    def process(self, document: DocumentRecord) -> DocumentRecord:
        """Process a document using its supported format-specific extractor."""

        if document.file_extension == ".pdf":
            return self._pdf_extractor.process(document)

        if document.file_extension == ".docx":
            return self._docx_extractor.process(document)

        return self._text_extractor.process(document)

    def process_pending(self) -> tuple[DocumentRecord, ...]:
        """Recover pending text, Markdown, PDF and DOCX extraction jobs."""

        text_results = self._text_extractor.process_pending()
        pdf_results = self._pdf_extractor.process_pending()
        docx_results = self._docx_extractor.process_pending()

        return (*text_results, *pdf_results, *docx_results)

    def get_text(self, document_id: UUID):
        """Retrieve extracted content and its metadata with integrity checking."""

        return self._text_extractor.get_text(document_id)
