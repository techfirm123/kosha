"""Local PDF text extraction using the PDFium engine."""

from __future__ import annotations

import hashlib
import logging
import os
import stat
import threading
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from kosha_core.documents.errors import DocumentNotFoundError, DocumentRepositoryError
from kosha_core.documents.extraction_models import DocumentExtractionRecord
from kosha_core.documents.models import DocumentRecord, DocumentStatus
from kosha_core.documents.storage import STORAGE_KEY_PATTERN, DocumentStorage
from kosha_core.documents.text_extraction import (
    DocumentTextExtractionError as DocumentTextStorageError,
)
from kosha_core.documents.text_extraction import (
    DocumentTextStorage,
)
from kosha_core.persistence.repositories.document_extractions import (
    DocumentExtractionRepository,
)
from kosha_core.persistence.repositories.documents import DocumentRepository

logger = logging.getLogger("kosha_core.documents.pdf_extraction")

PDF_EXTRACTOR_VERSION = "1.0"

MAX_PDF_PAGE_COUNT = 2_000
MAX_PDF_EXTRACTED_TEXT_BYTES = 64 * 1024 * 1024

# PDFium is not thread-safe. All PDFium operations must be serialized,
# including document opening, page access, text extraction and closing.
_PDFIUM_LOCK = threading.Lock()


class DocumentPdfExtractionError(RuntimeError):
    """Raised when a PDF cannot be safely parsed or persisted."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "pdf_extraction_failed",
    ) -> None:
        super().__init__(message)
        self.code = code


class PdfTextExtractionService:
    """Extracts selectable text from locally managed PDF documents."""

    def __init__(
        self,
        documents: DocumentRepository,
        extractions: DocumentExtractionRepository,
        document_storage: DocumentStorage,
        text_storage: DocumentTextStorage,
        *,
        max_page_count: int = MAX_PDF_PAGE_COUNT,
        max_extracted_text_bytes: int = MAX_PDF_EXTRACTED_TEXT_BYTES,
    ) -> None:
        if (
            not isinstance(max_page_count, int)
            or isinstance(max_page_count, bool)
            or max_page_count <= 0
        ):
            raise ValueError("Maximum PDF page count must be a positive integer.")

        if (
            not isinstance(max_extracted_text_bytes, int)
            or isinstance(max_extracted_text_bytes, bool)
            or max_extracted_text_bytes <= 0
        ):
            raise ValueError("Maximum extracted PDF text size must be positive.")

        self._documents = documents
        self._extractions = extractions
        self._document_storage = document_storage
        self._text_storage = text_storage
        self._max_page_count = max_page_count
        self._max_extracted_text_bytes = max_extracted_text_bytes

    def process(self, document: DocumentRecord) -> DocumentRecord:
        """Extract one PDF and update its persistent lifecycle state."""

        if document.file_extension != ".pdf":
            return document

        existing = self._extractions.get(document.id)

        if existing is not None:
            current = self._documents.get(document.id)

            if current is None:
                raise DocumentNotFoundError("Document no longer exists in the local library.")

            if current.status == DocumentStatus.READY:
                return current

            ready = self._documents.update_status(
                document.id,
                DocumentStatus.READY,
            )

            if ready is None:
                raise DocumentNotFoundError("Document no longer exists in the local library.")

            return ready

        processing = self._documents.update_status(
            document.id,
            DocumentStatus.PROCESSING,
        )

        if processing is None:
            raise DocumentNotFoundError("Document no longer exists in the local library.")

        content_storage_key: str | None = None

        try:
            source_bytes = self._read_managed_source(document)

            page_count, extracted_text = self._extract_pdf(source_bytes)

            content_bytes = extracted_text.encode("utf-8")
            content_sha256 = hashlib.sha256(content_bytes).hexdigest()

            content_storage_key = self._text_storage.store(
                document.id,
                extracted_text,
            )

            extraction = DocumentExtractionRecord(
                document_id=document.id,
                extractor_name="pdf",
                extractor_version=PDF_EXTRACTOR_VERSION,
                encoding="utf-8",
                content_storage_key=content_storage_key,
                content_sha256=content_sha256,
                character_count=len(extracted_text),
                word_count=len(extracted_text.split()),
                page_count=page_count,
                extracted_at=datetime.now(UTC).isoformat(),
            )

            return self._extractions.complete(extraction)

        except DocumentPdfExtractionError as error:
            self._cleanup_failed_artifact(content_storage_key)

            return self._mark_failed(
                document.id,
                error.code,
            )

        except DocumentTextStorageError:
            self._cleanup_failed_artifact(content_storage_key)

            logger.exception(
                "Could not store extracted PDF text for document %s.",
                document.id,
            )

            return self._mark_failed(
                document.id,
                "pdf_extraction_storage_failed",
            )

        except DocumentRepositoryError:
            self._cleanup_failed_artifact(content_storage_key)

            logger.exception(
                "Could not persist PDF extraction metadata for document %s.",
                document.id,
            )

            return self._mark_failed(
                document.id,
                "extraction_persistence_failed",
            )

        except Exception:
            self._cleanup_failed_artifact(content_storage_key)

            logger.exception(
                "Unexpected PDF extraction failure for document %s.",
                document.id,
            )

            return self._mark_failed(
                document.id,
                "pdf_extraction_failed",
            )

    def process_pending(self) -> tuple[DocumentRecord, ...]:
        """Recover imported or interrupted PDF extraction jobs."""

        pending: list[DocumentRecord] = []
        limit = 200
        offset = 0

        while True:
            page, total = self._documents.list(
                limit=limit,
                offset=offset,
            )

            if not page:
                break

            pending.extend(
                document
                for document in page
                if document.file_extension == ".pdf"
                and document.status
                in {
                    DocumentStatus.IMPORTED,
                    DocumentStatus.PROCESSING,
                }
            )

            offset += len(page)

            if offset >= total:
                break

        return tuple(self.process(document) for document in pending)

    def _extract_pdf(self, source_bytes: bytes) -> tuple[int, str]:
        """Parse a PDF and preserve page boundaries in its extracted text."""

        try:
            with _PDFIUM_LOCK:
                with pdfium.PdfDocument(source_bytes) as pdf:
                    page_count = len(pdf)

                    if page_count <= 0:
                        raise DocumentPdfExtractionError(
                            "The PDF does not contain any pages.",
                            code="pdf_no_pages",
                        )

                    if page_count > self._max_page_count:
                        raise DocumentPdfExtractionError(
                            "The PDF exceeds the maximum supported page count "
                            f"of {self._max_page_count}.",
                            code="pdf_too_many_pages",
                        )

                    page_sections: list[str] = []
                    total_bytes = 0

                    for page_index in range(page_count):
                        # PdfPage is AutoCloseable but is not a context manager.
                        page = pdf[page_index]
                        text_page = None

                        try:
                            # PdfTextPage is also explicitly closed.
                            text_page = page.get_textpage()

                            page_text = text_page.get_text_bounded(
                                errors="replace",
                            )

                        finally:
                            try:
                                if text_page is not None:
                                    text_page.close()
                            finally:
                                page.close()

                        normalized_page = (
                            page_text.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
                        )

                        total_bytes += len(normalized_page.encode("utf-8"))

                        if page_index > 0:
                            total_bytes += len(b"\n\f\n")

                        if total_bytes > self._max_extracted_text_bytes:
                            raise DocumentPdfExtractionError(
                                "Extracted PDF text exceeds the configured size limit.",
                                code="pdf_extracted_text_too_large",
                            )

                        page_sections.append(normalized_page)

                    if not any(section.strip() for section in page_sections):
                        raise DocumentPdfExtractionError(
                            "The PDF contains no selectable text. It may be scanned "
                            "or image-only. OCR is not available yet.",
                            code="pdf_no_extractable_text",
                        )

                    # A form-feed separator preserves the original page boundary
                    # without adding artificial page-heading text.
                    extracted_text = "\n\f\n".join(page_sections)

                    if len(extracted_text.encode("utf-8")) > self._max_extracted_text_bytes:
                        raise DocumentPdfExtractionError(
                            "Extracted PDF text exceeds the configured size limit.",
                            code="pdf_extracted_text_too_large",
                        )

                    return page_count, extracted_text

        except DocumentPdfExtractionError:
            raise

        except pdfium.PdfiumError as error:
            error_code = error.err_code

            if error_code == pdfium_c.FPDF_ERR_PASSWORD:
                raise DocumentPdfExtractionError(
                    "The PDF is password-protected. Password entry is not supported yet.",
                    code="pdf_password_required",
                ) from error

            if error_code == pdfium_c.FPDF_ERR_SECURITY:
                raise DocumentPdfExtractionError(
                    "The PDF uses an unsupported security scheme.",
                    code="pdf_security_unsupported",
                ) from error

            if error_code in {
                pdfium_c.FPDF_ERR_FORMAT,
                pdfium_c.FPDF_ERR_PAGE,
            }:
                raise DocumentPdfExtractionError(
                    "The PDF is malformed or its page content could not be read.",
                    code="invalid_pdf",
                ) from error

            logger.warning(
                "PDFium could not read a PDF. Error code: %s.",
                error_code,
            )

            raise DocumentPdfExtractionError(
                "The local PDF engine could not read this document.",
                code="pdf_read_failed",
            ) from error

        except Exception as error:
            logger.exception("Unexpected PDFium parsing error.")

            raise DocumentPdfExtractionError(
                "The local PDF engine could not read this document.",
                code="pdf_read_failed",
            ) from error

    def _read_managed_source(
        self,
        document: DocumentRecord,
    ) -> bytes:
        """Read the original managed object and verify its import checksum."""

        match = STORAGE_KEY_PATTERN.fullmatch(document.storage_key)

        if match is None:
            raise DocumentPdfExtractionError(
                "Document storage key is invalid.",
                code="source_integrity_failed",
            )

        document_id = match.group("document_id")
        shard = match.group("shard")

        if document_id != str(document.id) or shard != document.id.hex[:2]:
            raise DocumentPdfExtractionError(
                "Document storage key does not match its identifier.",
                code="source_integrity_failed",
            )

        root = self._document_storage.root
        objects_directory = root / "objects"
        shard_directory = objects_directory / shard
        source_path = shard_directory / f"{document.id}.blob"

        self._require_source_directory(root)
        self._require_source_directory(objects_directory)
        self._require_source_directory(shard_directory)

        descriptor: int | None = None

        try:
            flags = os.O_RDONLY
            flags |= getattr(os, "O_NOFOLLOW", 0)
            flags |= getattr(os, "O_NONBLOCK", 0)

            descriptor = os.open(source_path, flags)
            metadata = os.fstat(descriptor)

            if not stat.S_ISREG(metadata.st_mode):
                raise DocumentPdfExtractionError(
                    "Managed document source is not a regular file.",
                    code="source_integrity_failed",
                )

            maximum_size = self._document_storage.max_document_size_bytes

            if metadata.st_size != document.size_bytes:
                raise DocumentPdfExtractionError(
                    "Managed document size differs from its imported metadata.",
                    code="source_integrity_failed",
                )

            if metadata.st_size > maximum_size:
                raise DocumentPdfExtractionError(
                    "Managed document exceeds the PDF extraction size limit.",
                    code="source_integrity_failed",
                )

            with os.fdopen(descriptor, "rb") as source:
                descriptor = None
                content = source.read(maximum_size + 1)

            if len(content) != document.size_bytes:
                raise DocumentPdfExtractionError(
                    "Managed document changed while being read.",
                    code="source_integrity_failed",
                )

            if hashlib.sha256(content).hexdigest() != document.sha256:
                raise DocumentPdfExtractionError(
                    "Managed document content no longer matches its import checksum.",
                    code="source_integrity_failed",
                )

            return content

        except DocumentPdfExtractionError:
            raise

        except OSError as error:
            raise DocumentPdfExtractionError(
                "Cannot read the managed PDF source safely.",
                code="source_unavailable",
            ) from error

        finally:
            if descriptor is not None:
                os.close(descriptor)

    @staticmethod
    def _require_source_directory(path: Path) -> None:
        try:
            metadata = path.lstat()
        except OSError as error:
            raise DocumentPdfExtractionError(
                "Managed document storage directory is unavailable.",
                code="source_unavailable",
            ) from error

        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
            raise DocumentPdfExtractionError(
                "Managed document storage paths must be regular directories.",
                code="source_integrity_failed",
            )

    def _mark_failed(
        self,
        document_id: UUID,
        error_code: str,
    ) -> DocumentRecord:
        failed = self._documents.update_status(
            document_id,
            DocumentStatus.FAILED,
            error_code=error_code,
        )

        if failed is None:
            raise DocumentNotFoundError(
                "Document no longer exists while recording PDF extraction failure."
            )

        return failed

    def _cleanup_failed_artifact(
        self,
        storage_key: str | None,
    ) -> None:
        if storage_key is None:
            return

        try:
            self._text_storage.delete(storage_key)
        except Exception:
            logger.exception(
                "Could not clean up failed PDF extracted artifact %s.",
                storage_key,
            )
