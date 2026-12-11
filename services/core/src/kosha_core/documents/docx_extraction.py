"""Local DOCX text extraction using python-docx."""

from __future__ import annotations

import hashlib
import logging
import os
import stat
import zlib
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path, PurePosixPath
from uuid import UUID
from zipfile import BadZipFile, ZipFile

from docx import Document as WordDocument
from docx.document import Document as DocumentObject
from docx.table import Table, _Cell
from docx.text.paragraph import Paragraph

from kosha_core.documents.errors import DocumentNotFoundError, DocumentRepositoryError
from kosha_core.documents.extraction_models import DocumentExtractionRecord
from kosha_core.documents.models import DocumentRecord, DocumentStatus
from kosha_core.documents.storage import STORAGE_KEY_PATTERN, DocumentStorage
from kosha_core.documents.text_extraction import (
    DocumentTextExtractionError as DocumentTextStorageError,
)
from kosha_core.documents.text_extraction import DocumentTextStorage
from kosha_core.persistence.repositories.document_extractions import (
    DocumentExtractionRepository,
)
from kosha_core.persistence.repositories.documents import DocumentRepository

logger = logging.getLogger("kosha_core.documents.docx_extraction")

DOCX_EXTRACTOR_VERSION = "1.0"

MAX_DOCX_PACKAGE_ENTRIES = 10_000
MAX_DOCX_PACKAGE_UNCOMPRESSED_BYTES = 256 * 1024 * 1024
MAX_DOCX_PACKAGE_ENTRY_BYTES = 128 * 1024 * 1024
MAX_DOCX_EXTRACTED_TEXT_BYTES = 64 * 1024 * 1024
MAX_DOCX_NESTED_TABLE_DEPTH = 32

DOCX_REQUIRED_PACKAGE_PARTS = {
    "[Content_Types].xml",
    "word/document.xml",
}

ZIP_READ_CHUNK_BYTES = 64 * 1024


class DocumentDocxExtractionError(RuntimeError):
    """Raised when a DOCX cannot be safely parsed or persisted."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "docx_extraction_failed",
    ) -> None:
        super().__init__(message)
        self.code = code


class BoundedTextBuilder:
    """Accumulates extracted text without exceeding a configured byte limit."""

    def __init__(self, max_content_size_bytes: int) -> None:
        self._max_content_size_bytes = max_content_size_bytes
        self._parts: list[str] = []
        self._content_size_bytes = 0
        self._has_parts = False

    def append(
        self,
        value: str,
        *,
        separator: str = "",
    ) -> None:
        """Append text and an optional separator between logical blocks."""

        prefix = separator if self._has_parts else ""

        addition_size = len(prefix.encode("utf-8")) + len(value.encode("utf-8"))

        if self._content_size_bytes + addition_size > self._max_content_size_bytes:
            raise DocumentDocxExtractionError(
                "Extracted DOCX text exceeds the configured size limit.",
                code="docx_extracted_text_too_large",
            )

        if prefix:
            self._parts.append(prefix)

        self._parts.append(value)
        self._content_size_bytes += addition_size
        self._has_parts = True

    def build(self) -> str:
        """Return the accumulated text."""

        return "".join(self._parts)


class DocxTextExtractionService:
    """Extracts textual content from locally managed DOCX documents."""

    def __init__(
        self,
        documents: DocumentRepository,
        extractions: DocumentExtractionRepository,
        document_storage: DocumentStorage,
        text_storage: DocumentTextStorage,
        *,
        max_package_entries: int = MAX_DOCX_PACKAGE_ENTRIES,
        max_package_uncompressed_size_bytes: int = MAX_DOCX_PACKAGE_UNCOMPRESSED_BYTES,
        max_package_entry_size_bytes: int = MAX_DOCX_PACKAGE_ENTRY_BYTES,
        max_extracted_text_bytes: int = MAX_DOCX_EXTRACTED_TEXT_BYTES,
        max_nested_table_depth: int = MAX_DOCX_NESTED_TABLE_DEPTH,
    ) -> None:
        limits = {
            "Maximum DOCX package entry count": max_package_entries,
            "Maximum DOCX package size": max_package_uncompressed_size_bytes,
            "Maximum DOCX package entry size": max_package_entry_size_bytes,
            "Maximum extracted DOCX text size": max_extracted_text_bytes,
            "Maximum nested table depth": max_nested_table_depth,
        }

        for description, value in limits.items():
            if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
                raise ValueError(f"{description} must be a positive integer.")

        self._documents = documents
        self._extractions = extractions
        self._document_storage = document_storage
        self._text_storage = text_storage

        self._max_package_entries = max_package_entries
        self._max_package_uncompressed_size_bytes = max_package_uncompressed_size_bytes
        self._max_package_entry_size_bytes = max_package_entry_size_bytes
        self._max_extracted_text_bytes = max_extracted_text_bytes
        self._max_nested_table_depth = max_nested_table_depth

    def process(self, document: DocumentRecord) -> DocumentRecord:
        """Extract one DOCX and update its persistent lifecycle state."""

        if document.file_extension != ".docx":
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
            extracted_text = self._extract_docx(source_bytes)

            content_bytes = extracted_text.encode("utf-8")
            content_sha256 = hashlib.sha256(content_bytes).hexdigest()

            content_storage_key = self._text_storage.store(
                document.id,
                extracted_text,
            )

            extraction = DocumentExtractionRecord(
                document_id=document.id,
                extractor_name="docx",
                extractor_version=DOCX_EXTRACTOR_VERSION,
                encoding="utf-8",
                content_storage_key=content_storage_key,
                content_sha256=content_sha256,
                character_count=len(extracted_text),
                word_count=len(extracted_text.split()),
                extracted_at=datetime.now(UTC).isoformat(),
            )

            return self._extractions.complete(extraction)

        except DocumentDocxExtractionError as error:
            self._cleanup_failed_artifact(content_storage_key)

            return self._mark_failed(
                document.id,
                error.code,
            )

        except DocumentTextStorageError:
            self._cleanup_failed_artifact(content_storage_key)

            logger.exception(
                "Could not store extracted DOCX text for document %s.",
                document.id,
            )

            return self._mark_failed(
                document.id,
                "docx_extraction_storage_failed",
            )

        except DocumentRepositoryError:
            self._cleanup_failed_artifact(content_storage_key)

            logger.exception(
                "Could not persist DOCX extraction metadata for document %s.",
                document.id,
            )

            return self._mark_failed(
                document.id,
                "extraction_persistence_failed",
            )

        except Exception:
            self._cleanup_failed_artifact(content_storage_key)

            logger.exception(
                "Unexpected DOCX extraction failure for document %s.",
                document.id,
            )

            return self._mark_failed(
                document.id,
                "docx_extraction_failed",
            )

    def process_pending(self) -> tuple[DocumentRecord, ...]:
        """Recover imported or interrupted DOCX extraction jobs."""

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
                if document.file_extension == ".docx"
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

    def _extract_docx(self, source_bytes: bytes) -> str:
        """Validate and extract text from a DOCX package."""

        self._validate_package(source_bytes)

        try:
            document = WordDocument(BytesIO(source_bytes))

            extracted_text = self._render_container(
                document,
                depth=0,
            )

        except DocumentDocxExtractionError:
            raise

        except Exception as error:
            logger.warning(
                "The DOCX parser could not read a document.",
                exc_info=True,
            )

            raise DocumentDocxExtractionError(
                "The Word document is malformed or uses unsupported content.",
                code="invalid_docx",
            ) from error

        normalized_text = extracted_text.replace("\r\n", "\n").replace("\r", "\n")

        if not normalized_text.strip():
            raise DocumentDocxExtractionError(
                "The Word document contains no extractable text.",
                code="docx_no_extractable_text",
            )

        return normalized_text

    def _validate_package(self, source_bytes: bytes) -> None:
        """Validate DOCX ZIP structure and bound decompression work."""

        try:
            with ZipFile(BytesIO(source_bytes)) as archive:
                package_entries = archive.infolist()

                if not package_entries:
                    raise DocumentDocxExtractionError(
                        "The Word document package is empty.",
                        code="invalid_docx",
                    )

                if len(package_entries) > self._max_package_entries:
                    raise DocumentDocxExtractionError(
                        "The Word document contains too many package entries.",
                        code="docx_package_too_complex",
                    )

                seen_names: set[str] = set()
                required_parts: set[str] = set()
                declared_package_size = 0
                actual_package_size = 0

                for info in package_entries:
                    name = info.filename

                    if (
                        not name
                        or "\\" in name
                        or name.startswith("/")
                        or ".." in PurePosixPath(name).parts
                    ):
                        raise DocumentDocxExtractionError(
                            "The Word document contains an unsafe package path.",
                            code="invalid_docx",
                        )

                    if name in seen_names:
                        raise DocumentDocxExtractionError(
                            "The Word document contains duplicate package entries.",
                            code="invalid_docx",
                        )

                    seen_names.add(name)

                    if info.flag_bits & 0x1:
                        raise DocumentDocxExtractionError(
                            "Encrypted Word packages are not supported.",
                            code="docx_encrypted_package",
                        )

                    file_mode = (info.external_attr >> 16) & 0xFFFF

                    if stat.S_ISLNK(file_mode):
                        raise DocumentDocxExtractionError(
                            "The Word document contains an unsupported symbolic link.",
                            code="invalid_docx",
                        )

                    if info.is_dir():
                        continue

                    required_parts.add(name)

                    if info.file_size > self._max_package_entry_size_bytes:
                        raise DocumentDocxExtractionError(
                            "A Word document package entry exceeds the configured size limit.",
                            code="docx_package_too_large",
                        )

                    declared_package_size += info.file_size

                    if declared_package_size > self._max_package_uncompressed_size_bytes:
                        raise DocumentDocxExtractionError(
                            "The Word document package exceeds the configured size limit.",
                            code="docx_package_too_large",
                        )

                    # Read each entry in bounded chunks. This validates the
                    # actual decompressed size and CRC before python-docx parses
                    # the package, including entries not used for text extraction.
                    actual_entry_size = 0

                    with archive.open(info, "r") as package_entry:
                        while True:
                            chunk = package_entry.read(ZIP_READ_CHUNK_BYTES)

                            if not chunk:
                                break

                            actual_entry_size += len(chunk)
                            actual_package_size += len(chunk)

                            if (
                                actual_entry_size > self._max_package_entry_size_bytes
                                or actual_package_size > self._max_package_uncompressed_size_bytes
                            ):
                                raise DocumentDocxExtractionError(
                                    "The Word document package exceeds the configured size limit.",
                                    code="docx_package_too_large",
                                )

                    if actual_entry_size != info.file_size:
                        raise DocumentDocxExtractionError(
                            "A Word document package entry has an inconsistent size.",
                            code="invalid_docx",
                        )

                missing_parts = DOCX_REQUIRED_PACKAGE_PARTS - required_parts

                if missing_parts:
                    raise DocumentDocxExtractionError(
                        "The file is not a valid Word Open XML document.",
                        code="invalid_docx",
                    )

        except DocumentDocxExtractionError:
            raise

        except (
            BadZipFile,
            EOFError,
            OSError,
            RuntimeError,
            ValueError,
            NotImplementedError,
            zlib.error,
        ) as error:
            raise DocumentDocxExtractionError(
                "The Word document package is malformed or cannot be decompressed.",
                code="invalid_docx",
            ) from error

    def _render_container(
        self,
        container: DocumentObject | _Cell,
        *,
        depth: int,
    ) -> str:
        """Render paragraphs and tables from a document or table cell in order."""

        if depth > self._max_nested_table_depth:
            raise DocumentDocxExtractionError(
                "The Word document contains excessively nested tables.",
                code="docx_structure_too_deep",
            )

        builder = BoundedTextBuilder(self._max_extracted_text_bytes)

        for block in container.iter_inner_content():
            if isinstance(block, Paragraph):
                builder.append(
                    block.text,
                    separator="\n",
                )

            elif isinstance(block, Table):
                builder.append(
                    self._render_table(
                        block,
                        depth=depth + 1,
                    ),
                    separator="\n",
                )

        return builder.build()

    def _render_table(
        self,
        table: Table,
        *,
        depth: int,
    ) -> str:
        """Render table rows and nested cell content into tab-separated text."""

        if depth > self._max_nested_table_depth:
            raise DocumentDocxExtractionError(
                "The Word document contains excessively nested tables.",
                code="docx_structure_too_deep",
            )

        builder = BoundedTextBuilder(self._max_extracted_text_bytes)

        for row in table.rows:
            cell_texts = [""] * row.grid_cols_before
            seen_cells: set[int] = set()

            for cell in row.cells:
                # python-docx represents a horizontally merged cell in each
                # occupied grid position. Avoid duplicating its text in output.
                cell_identity = id(cell._tc)

                if cell_identity in seen_cells:
                    continue

                seen_cells.add(cell_identity)

                cell_texts.append(
                    self._render_container(
                        cell,
                        depth=depth + 1,
                    )
                )

            cell_texts.extend([""] * row.grid_cols_after)

            builder.append(
                "\t".join(cell_texts),
                separator="\n",
            )

        return builder.build()

    def _read_managed_source(
        self,
        document: DocumentRecord,
    ) -> bytes:
        """Read the original managed object and verify its import checksum."""

        match = STORAGE_KEY_PATTERN.fullmatch(document.storage_key)

        if match is None:
            raise DocumentDocxExtractionError(
                "Document storage key is invalid.",
                code="source_integrity_failed",
            )

        document_id = match.group("document_id")
        shard = match.group("shard")

        if document_id != str(document.id) or shard != document.id.hex[:2]:
            raise DocumentDocxExtractionError(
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
                raise DocumentDocxExtractionError(
                    "Managed document source is not a regular file.",
                    code="source_integrity_failed",
                )

            maximum_size = self._document_storage.max_document_size_bytes

            if metadata.st_size != document.size_bytes:
                raise DocumentDocxExtractionError(
                    "Managed document size differs from its imported metadata.",
                    code="source_integrity_failed",
                )

            if metadata.st_size > maximum_size:
                raise DocumentDocxExtractionError(
                    "Managed document exceeds the extraction size limit.",
                    code="source_integrity_failed",
                )

            with os.fdopen(descriptor, "rb") as source:
                descriptor = None
                content = source.read(maximum_size + 1)

            if len(content) != document.size_bytes:
                raise DocumentDocxExtractionError(
                    "Managed document changed while being read.",
                    code="source_integrity_failed",
                )

            if hashlib.sha256(content).hexdigest() != document.sha256:
                raise DocumentDocxExtractionError(
                    "Managed document content no longer matches its import checksum.",
                    code="source_integrity_failed",
                )

            return content

        except DocumentDocxExtractionError:
            raise

        except OSError as error:
            raise DocumentDocxExtractionError(
                "Cannot read the managed DOCX source safely.",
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
            raise DocumentDocxExtractionError(
                "Managed document storage directory is unavailable.",
                code="source_unavailable",
            ) from error

        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
            raise DocumentDocxExtractionError(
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
                "Document no longer exists while recording DOCX extraction failure."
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
        except DocumentTextStorageError:
            logger.exception(
                "Could not clean up failed DOCX extracted artifact %s.",
                storage_key,
            )
