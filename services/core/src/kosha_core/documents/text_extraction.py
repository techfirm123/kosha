"""Local UTF-8 text and Markdown extraction for managed documents."""

from __future__ import annotations

import hashlib
import logging
import os
import re
import stat
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

from kosha_core.documents.errors import DocumentNotFoundError, DocumentRepositoryError
from kosha_core.documents.extraction_models import DocumentExtractionRecord
from kosha_core.documents.models import DocumentRecord, DocumentStatus
from kosha_core.documents.storage import (
    DEFAULT_MAX_DOCUMENT_SIZE_BYTES,
    STORAGE_KEY_PATTERN,
    DocumentStorage,
)
from kosha_core.persistence.repositories.document_extractions import (
    DocumentExtractionRepository,
)
from kosha_core.persistence.repositories.documents import DocumentRepository

logger = logging.getLogger("kosha_core.documents.text_extraction")

EXTRACTOR_VERSION = "1.0"

SUPPORTED_TEXT_EXTRACTORS = {
    ".txt": "plain_text",
    ".md": "markdown",
    ".markdown": "markdown",
}

EXTRACTED_STORAGE_KEY_PATTERN = re.compile(
    r"^extracted/"
    r"(?P<document_id>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
    r"\.txt$"
)


class DocumentTextExtractionError(RuntimeError):
    """Raised when source text cannot be safely extracted or persisted."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "extraction_failed",
    ) -> None:
        super().__init__(message)
        self.code = code


class DocumentTextStorage:
    """Stores extracted UTF-8 text as private, managed local files."""

    def __init__(
        self,
        root: Path,
        *,
        max_content_size_bytes: int = DEFAULT_MAX_DOCUMENT_SIZE_BYTES,
    ) -> None:
        self.root = Path(root).expanduser()

        if not self.root.is_absolute():
            raise ValueError("Extracted document storage root must be absolute.")

        if (
            not isinstance(max_content_size_bytes, int)
            or isinstance(max_content_size_bytes, bool)
            or max_content_size_bytes <= 0
        ):
            raise ValueError("Maximum extracted content size must be positive.")

        self.max_content_size_bytes = max_content_size_bytes

    def store(self, document_id: UUID, content: str) -> str:
        """Atomically store extracted text and return its opaque storage key."""

        content_bytes = content.encode("utf-8")

        if len(content_bytes) > self.max_content_size_bytes:
            raise DocumentTextExtractionError(
                "Extracted text exceeds the configured storage limit.",
                code="extraction_too_large",
            )

        directory = self._prepare_directory()
        storage_key = f"extracted/{document_id}.txt"
        destination = directory / f"{document_id}.txt"
        temporary = directory / f".{document_id}.{uuid4().hex}.tmp"

        self._validate_existing_destination(destination)

        descriptor: int | None = None

        try:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            flags |= getattr(os, "O_NOFOLLOW", 0)

            descriptor = os.open(
                temporary,
                flags,
                0o600,
            )

            with os.fdopen(descriptor, "wb") as output:
                descriptor = None
                output.write(content_bytes)
                output.flush()
                os.fsync(output.fileno())

            # The temporary file and destination are on the same filesystem.
            # Replacing this generated destination is safe and makes recovery
            # from a previously interrupted extraction idempotent.
            os.replace(temporary, destination)

            self._sync_directory(directory)

            return storage_key

        except OSError as error:
            raise DocumentTextExtractionError(
                "Cannot persist extracted document text.",
                code="extraction_storage_failed",
            ) from error

        finally:
            if descriptor is not None:
                os.close(descriptor)

            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                logger.warning(
                    "Could not remove temporary extraction file %s.",
                    temporary,
                    exc_info=True,
                )

    def read_text(self, storage_key: str) -> str:
        """Read one extracted artifact without following symbolic links."""

        path = self._path_for_storage_key(storage_key)
        self._require_directory(self.root)
        self._require_directory(path.parent)

        descriptor: int | None = None

        try:
            flags = os.O_RDONLY
            flags |= getattr(os, "O_NOFOLLOW", 0)
            flags |= getattr(os, "O_NONBLOCK", 0)

            descriptor = os.open(path, flags)
            metadata = os.fstat(descriptor)

            if not stat.S_ISREG(metadata.st_mode):
                raise DocumentTextExtractionError(
                    "Extracted document content is not a regular file.",
                    code="extraction_storage_failed",
                )

            if metadata.st_size > self.max_content_size_bytes:
                raise DocumentTextExtractionError(
                    "Extracted document content exceeds the configured size limit.",
                    code="extraction_too_large",
                )

            with os.fdopen(descriptor, "rb") as source:
                descriptor = None
                content = source.read(self.max_content_size_bytes + 1)

            if len(content) != metadata.st_size:
                raise DocumentTextExtractionError(
                    "Extracted document content changed while being read.",
                    code="extraction_storage_failed",
                )

            if len(content) > self.max_content_size_bytes:
                raise DocumentTextExtractionError(
                    "Extracted document content exceeds the configured size limit.",
                    code="extraction_too_large",
                )

            return content.decode("utf-8")

        except DocumentTextExtractionError:
            raise

        except (OSError, UnicodeDecodeError) as error:
            raise DocumentTextExtractionError(
                "Cannot read extracted document text safely.",
                code="extraction_storage_failed",
            ) from error

        finally:
            if descriptor is not None:
                os.close(descriptor)

    def delete(self, storage_key: str) -> bool:
        """Delete one extracted artifact without following symbolic links."""

        path = self._path_for_storage_key(storage_key)
        self._require_directory(self.root)

        try:
            metadata = path.parent.lstat()
        except FileNotFoundError:
            return False
        except OSError as error:
            raise DocumentTextExtractionError(
                "Cannot inspect extracted document storage.",
                code="extraction_storage_failed",
            ) from error

        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
            raise DocumentTextExtractionError(
                "Extracted document storage paths must be regular directories.",
                code="extraction_storage_failed",
            )

        try:
            metadata = path.lstat()
        except FileNotFoundError:
            return False
        except OSError as error:
            raise DocumentTextExtractionError(
                "Cannot inspect extracted document content.",
                code="extraction_storage_failed",
            ) from error

        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
            raise DocumentTextExtractionError(
                "Extracted document content must be a regular file.",
                code="extraction_storage_failed",
            )

        try:
            path.unlink()
            return True
        except OSError as error:
            raise DocumentTextExtractionError(
                "Cannot remove extracted document content.",
                code="extraction_storage_failed",
            ) from error

    def _prepare_directory(self) -> Path:
        """Create and secure the extraction directory."""

        self._ensure_directory(self.root)

        directory = self.root / "extracted"
        self._ensure_directory(directory)

        return directory

    @staticmethod
    def _ensure_directory(path: Path) -> None:
        try:
            path.mkdir(
                parents=True,
                exist_ok=True,
                mode=0o700,
            )

            metadata = path.lstat()

        except OSError as error:
            raise DocumentTextExtractionError(
                "Cannot prepare private extracted document storage.",
                code="extraction_storage_failed",
            ) from error

        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
            raise DocumentTextExtractionError(
                "Extracted document storage paths must be regular directories.",
                code="extraction_storage_failed",
            )

        if os.name == "posix":
            try:
                os.chmod(path, 0o700)
            except OSError as error:
                raise DocumentTextExtractionError(
                    "Cannot secure extracted document storage.",
                    code="extraction_storage_failed",
                ) from error

    @staticmethod
    def _require_directory(path: Path) -> None:
        try:
            metadata = path.lstat()
        except OSError as error:
            raise DocumentTextExtractionError(
                "Cannot inspect extracted document storage.",
                code="extraction_storage_failed",
            ) from error

        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
            raise DocumentTextExtractionError(
                "Extracted document storage paths must be regular directories.",
                code="extraction_storage_failed",
            )

    @staticmethod
    def _validate_existing_destination(path: Path) -> None:
        try:
            metadata = path.lstat()
        except FileNotFoundError:
            return
        except OSError as error:
            raise DocumentTextExtractionError(
                "Cannot inspect the extracted document destination.",
                code="extraction_storage_failed",
            ) from error

        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
            raise DocumentTextExtractionError(
                "Extracted document destination must be a regular file.",
                code="extraction_storage_failed",
            )

    def _path_for_storage_key(self, storage_key: str) -> Path:
        match = EXTRACTED_STORAGE_KEY_PATTERN.fullmatch(storage_key)

        if match is None:
            raise DocumentTextExtractionError(
                "Extracted document storage key is invalid.",
                code="extraction_storage_failed",
            )

        document_id = UUID(match.group("document_id"))

        if str(document_id) != match.group("document_id"):
            raise DocumentTextExtractionError(
                "Extracted document storage key is invalid.",
                code="extraction_storage_failed",
            )

        return self.root / "extracted" / f"{document_id}.txt"

    @staticmethod
    def _sync_directory(path: Path) -> None:
        """Best-effort synchronization of the directory entry."""

        if os.name != "posix":
            return

        descriptor: int | None = None

        try:
            descriptor = os.open(path, os.O_RDONLY)
            os.fsync(descriptor)
        except OSError:
            # Some supported filesystems do not permit directory fsync.
            # The file itself has already been flushed and synchronized.
            logger.debug(
                "Directory synchronization is unavailable for %s.",
                path,
                exc_info=True,
            )
        finally:
            if descriptor is not None:
                os.close(descriptor)


class DocumentTextExtractionService:
    """Extracts and persists UTF-8 text from TXT and Markdown documents."""

    def __init__(
        self,
        documents: DocumentRepository,
        extractions: DocumentExtractionRepository,
        document_storage: DocumentStorage,
        text_storage: DocumentTextStorage,
    ) -> None:
        self._documents = documents
        self._extractions = extractions
        self._document_storage = document_storage
        self._text_storage = text_storage

    def process(self, document: DocumentRecord) -> DocumentRecord:
        """Extract one supported document and update its lifecycle state."""

        extractor_name = SUPPORTED_TEXT_EXTRACTORS.get(document.file_extension)

        if extractor_name is None:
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
            text = self._decode_text(source_bytes)

            # Normalize platform-specific line endings while preserving all
            # other text and Markdown formatting.
            normalized_text = text.replace("\r\n", "\n").replace("\r", "\n")

            content_bytes = normalized_text.encode("utf-8")
            content_sha256 = hashlib.sha256(content_bytes).hexdigest()

            content_storage_key = self._text_storage.store(
                document.id,
                normalized_text,
            )

            extraction = DocumentExtractionRecord(
                document_id=document.id,
                extractor_name=extractor_name,
                extractor_version=EXTRACTOR_VERSION,
                encoding="utf-8",
                content_storage_key=content_storage_key,
                content_sha256=content_sha256,
                character_count=len(normalized_text),
                word_count=len(normalized_text.split()),
                extracted_at=datetime.now(UTC).isoformat(),
            )

            return self._extractions.complete(extraction)

        except DocumentTextExtractionError as error:
            self._cleanup_failed_artifact(content_storage_key)
            return self._mark_failed(document.id, error.code)

        except DocumentRepositoryError:
            self._cleanup_failed_artifact(content_storage_key)
            logger.exception(
                "Could not persist extraction for document %s.",
                document.id,
            )

            return self._mark_failed(
                document.id,
                "extraction_persistence_failed",
            )

        except Exception:
            self._cleanup_failed_artifact(content_storage_key)
            logger.exception(
                "Unexpected text extraction failure for document %s.",
                document.id,
            )

            return self._mark_failed(
                document.id,
                "extraction_failed",
            )

    def process_pending(self) -> tuple[DocumentRecord, ...]:
        """Recover imported or interrupted TXT and Markdown documents."""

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
                if document.file_extension in SUPPORTED_TEXT_EXTRACTORS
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

    def get_text(
        self,
        document_id: UUID,
    ) -> tuple[DocumentExtractionRecord, str]:
        """Retrieve persisted extracted text and verify its checksum."""

        extraction = self._extractions.get(document_id)

        if extraction is None:
            raise DocumentNotFoundError("Extracted text is not available for this document.")

        content = self._text_storage.read_text(
            extraction.content_storage_key,
        )

        actual_checksum = hashlib.sha256(
            content.encode("utf-8"),
        ).hexdigest()

        if actual_checksum != extraction.content_sha256:
            raise DocumentTextExtractionError(
                "Extracted document content failed its integrity check.",
                code="extraction_integrity_failed",
            )

        return extraction, content

    def _read_managed_source(
        self,
        document: DocumentRecord,
    ) -> bytes:
        """Read the original managed object and verify its import checksum."""

        match = STORAGE_KEY_PATTERN.fullmatch(document.storage_key)

        if match is None:
            raise DocumentTextExtractionError(
                "Document storage key is invalid.",
                code="source_integrity_failed",
            )

        document_id = match.group("document_id")
        shard = match.group("shard")

        if document_id != str(document.id) or shard != document.id.hex[:2]:
            raise DocumentTextExtractionError(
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
                raise DocumentTextExtractionError(
                    "Managed document source is not a regular file.",
                    code="source_integrity_failed",
                )

            maximum_size = self._document_storage.max_document_size_bytes

            if metadata.st_size != document.size_bytes:
                raise DocumentTextExtractionError(
                    "Managed document size differs from its imported metadata.",
                    code="source_integrity_failed",
                )

            if metadata.st_size > maximum_size:
                raise DocumentTextExtractionError(
                    "Managed document exceeds the extraction size limit.",
                    code="source_integrity_failed",
                )

            with os.fdopen(descriptor, "rb") as source:
                descriptor = None
                content = source.read(maximum_size + 1)

            if len(content) != document.size_bytes:
                raise DocumentTextExtractionError(
                    "Managed document changed while being read.",
                    code="source_integrity_failed",
                )

            if hashlib.sha256(content).hexdigest() != document.sha256:
                raise DocumentTextExtractionError(
                    "Managed document content no longer matches its import checksum.",
                    code="source_integrity_failed",
                )

            return content

        except DocumentTextExtractionError:
            raise

        except OSError as error:
            raise DocumentTextExtractionError(
                "Cannot read the managed document source safely.",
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
            raise DocumentTextExtractionError(
                "Managed document storage directory is unavailable.",
                code="source_unavailable",
            ) from error

        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
            raise DocumentTextExtractionError(
                "Managed document storage paths must be regular directories.",
                code="source_integrity_failed",
            )

    @staticmethod
    def _decode_text(content: bytes) -> str:
        """Decode UTF-8 text, accepting and removing an optional UTF-8 BOM."""

        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError as error:
            raise DocumentTextExtractionError(
                "The document is not valid UTF-8 text.",
                code="invalid_text_encoding",
            ) from error

        if "\x00" in text:
            raise DocumentTextExtractionError(
                "The document contains binary NUL characters and cannot be treated as text.",
                code="invalid_text_content",
            )

        return text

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
                "Document no longer exists while recording extraction failure."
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
        except DocumentTextExtractionError:
            logger.exception(
                "Could not clean up failed extracted artifact %s.",
                storage_key,
            )
