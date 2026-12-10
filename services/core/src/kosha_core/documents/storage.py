"""Secure local storage for imported documents."""

from __future__ import annotations

import hashlib
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO
from uuid import UUID, uuid4

from kosha_core.documents.errors import (
    DocumentSourceError,
    DocumentStorageError,
    DocumentTooLargeError,
    UnsupportedDocumentTypeError,
)

DEFAULT_MAX_DOCUMENT_SIZE_BYTES = 100 * 1024 * 1024
COPY_CHUNK_SIZE_BYTES = 1024 * 1024

SUPPORTED_DOCUMENT_TYPES: dict[str, str] = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
}

STORAGE_KEY_PATTERN = re.compile(
    r"^objects/"
    r"(?P<shard>[0-9a-f]{2})/"
    r"(?P<document_id>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
    r"\.blob$"
)


@dataclass(frozen=True, slots=True)
class StoredDocument:
    """Metadata about a document successfully written to managed storage."""

    filename: str
    extension: str
    media_type: str
    size_bytes: int
    sha256: str
    storage_key: str


class DocumentStorage:
    """Stores document content outside SQLite in a private managed directory.

    Each document is stored under a generated, opaque storage key. The
    original filename is retained only as document metadata and is never
    used to construct a filesystem destination.

    Imports are copied to a temporary file, hashed while streaming, flushed,
    and then promoted to their final path using an atomic same-filesystem
    hard link. Existing objects are never overwritten.
    """

    def __init__(
        self,
        root: Path,
        *,
        max_document_size_bytes: int = DEFAULT_MAX_DOCUMENT_SIZE_BYTES,
    ) -> None:
        self.root = Path(root).expanduser()

        if not self.root.is_absolute():
            raise ValueError("Document storage root must be an absolute path.")

        if (
            not isinstance(max_document_size_bytes, int)
            or isinstance(max_document_size_bytes, bool)
            or max_document_size_bytes <= 0
        ):
            raise ValueError("Maximum document size must be a positive integer.")

        self.max_document_size_bytes = max_document_size_bytes

    def store(
        self,
        source_path: Path,
        document_id: UUID,
    ) -> StoredDocument:
        """Copy a supported source file into managed storage."""

        source = Path(source_path).expanduser()

        if not source.is_absolute():
            raise DocumentSourceError("Document source path must be absolute.")

        filename = source.name

        if (
            not filename
            or filename in {".", ".."}
            or any(ord(character) < 32 or ord(character) == 127 for character in filename)
        ):
            raise DocumentSourceError("Document filename is invalid.")

        extension = source.suffix.lower()
        media_type = SUPPORTED_DOCUMENT_TYPES.get(extension)

        if media_type is None:
            raise UnsupportedDocumentTypeError(
                f"Unsupported document extension: {extension or '(none)'}."
            )

        storage_key = self._storage_key(document_id)
        destination_path = self._path_for_storage_key(storage_key)

        self._prepare_directory(destination_path.parent)

        temporary_path = destination_path.parent / (f".{document_id.hex}.{uuid4().hex}.tmp")

        source_descriptor: int | None = None
        destination_descriptor: int | None = None
        destination_created = False
        completed = False

        try:
            source_descriptor = self._open_source(source)
            source_metadata = os.fstat(source_descriptor)

            if not stat.S_ISREG(source_metadata.st_mode):
                raise DocumentSourceError("Document source must be a regular file.")

            if source_metadata.st_size <= 0:
                raise DocumentSourceError("Empty documents cannot be imported.")

            if source_metadata.st_size > self.max_document_size_bytes:
                raise DocumentTooLargeError(
                    "Document exceeds the maximum allowed size of "
                    f"{self.max_document_size_bytes} bytes."
                )

            destination_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            destination_flags |= getattr(os, "O_NOFOLLOW", 0)

            destination_descriptor = os.open(
                temporary_path,
                destination_flags,
                0o600,
            )

            digest = hashlib.sha256()

            with os.fdopen(source_descriptor, "rb") as source_stream:
                source_descriptor = None

                with os.fdopen(destination_descriptor, "wb") as destination_stream:
                    destination_descriptor = None

                    bytes_copied = self._copy_and_hash(
                        source_stream,
                        destination_stream,
                        digest,
                    )

                    destination_stream.flush()
                    os.fsync(destination_stream.fileno())

            if bytes_copied == 0:
                raise DocumentSourceError("Empty documents cannot be imported.")

            if bytes_copied != source_metadata.st_size:
                raise DocumentSourceError("Document source changed while it was being imported.")

            # Atomic creation without replacing an existing destination.
            os.link(temporary_path, destination_path)
            destination_created = True

            temporary_path.unlink()
            completed = True

            return StoredDocument(
                filename=filename,
                extension=extension,
                media_type=media_type,
                size_bytes=bytes_copied,
                sha256=digest.hexdigest(),
                storage_key=storage_key,
            )

        except DocumentSourceError, DocumentStorageError:
            raise

        except OSError as error:
            raise DocumentStorageError(
                "Cannot store the document in managed local storage."
            ) from error

        finally:
            if source_descriptor is not None:
                os.close(source_descriptor)

            if destination_descriptor is not None:
                os.close(destination_descriptor)

            if not completed:
                self._remove_partial_file(temporary_path)

                if destination_created:
                    self._remove_partial_file(destination_path)

    def delete(self, storage_key: str) -> bool:
        """Delete a managed object without following symlinks.

        Returns False when the object does not exist. Only generated storage
        keys are accepted; arbitrary paths cannot be passed to this method.
        """

        destination_path = self._path_for_storage_key(storage_key)

        if not self._directory_exists_and_is_safe(self.root):
            return False

        objects_directory = self.root / "objects"
        if not self._directory_exists_and_is_safe(objects_directory):
            return False

        shard_directory = destination_path.parent
        if not self._directory_exists_and_is_safe(shard_directory):
            return False

        try:
            metadata = destination_path.lstat()
        except FileNotFoundError:
            return False
        except OSError as error:
            raise DocumentStorageError("Cannot inspect the managed document object.") from error

        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
            raise DocumentStorageError("Managed document object must be a regular file.")

        try:
            destination_path.unlink()
        except OSError as error:
            raise DocumentStorageError("Cannot delete the managed document object.") from error

        return True

    def _prepare_directory(self, shard_directory: Path) -> None:
        """Create and secure the storage root, objects directory and shard."""

        objects_directory = self.root / "objects"

        try:
            self._ensure_directory(self.root)
            self._ensure_directory(objects_directory)
            self._ensure_directory(shard_directory)

        except DocumentSourceError, DocumentStorageError:
            raise

        except OSError as error:
            raise DocumentStorageError(
                "Cannot prepare the managed document storage directory."
            ) from error

    @staticmethod
    def _ensure_directory(path: Path) -> None:
        path.mkdir(
            parents=True,
            exist_ok=True,
            mode=0o700,
        )

        metadata = path.lstat()

        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
            raise DocumentStorageError(
                "Managed document storage paths must be regular directories."
            )

        if os.name == "posix":
            os.chmod(path, 0o700)

    @staticmethod
    def _directory_exists_and_is_safe(path: Path) -> bool:
        try:
            metadata = path.lstat()
        except FileNotFoundError:
            return False
        except OSError as error:
            raise DocumentStorageError(
                "Cannot inspect a managed document storage directory."
            ) from error

        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
            raise DocumentStorageError(
                "Managed document storage paths must be regular directories."
            )

        return True

    @staticmethod
    def _open_source(source: Path) -> int:
        """Open a source file without following a final-component symlink."""

        try:
            metadata = source.lstat()
        except OSError as error:
            raise DocumentSourceError("Cannot inspect the selected document source.") from error

        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
            raise DocumentSourceError(
                "Document source must be a regular file, not a symbolic link."
            )

        flags = os.O_RDONLY
        flags |= getattr(os, "O_NOFOLLOW", 0)
        flags |= getattr(os, "O_NONBLOCK", 0)

        try:
            return os.open(source, flags)
        except OSError as error:
            raise DocumentSourceError("Cannot open the selected document source safely.") from error

    @staticmethod
    def _storage_key(document_id: UUID) -> str:
        return f"objects/{document_id.hex[:2]}/{document_id}.blob"

    def _path_for_storage_key(self, storage_key: str) -> Path:
        if not isinstance(storage_key, str):
            raise DocumentStorageError("Document storage key is invalid.")

        match = STORAGE_KEY_PATTERN.fullmatch(storage_key)

        if match is None:
            raise DocumentStorageError("Document storage key is invalid.")

        document_id = UUID(match.group("document_id"))

        if match.group("shard") != document_id.hex[:2]:
            raise DocumentStorageError("Document storage key is inconsistent.")

        return self.root / "objects" / match.group("shard") / f"{document_id}.blob"

    @staticmethod
    def _copy_and_hash(
        source: BinaryIO,
        destination: BinaryIO,
        digest: Any,
    ) -> int:
        """Stream a source file to its temporary destination while hashing."""

        bytes_copied = 0

        while True:
            chunk = source.read(COPY_CHUNK_SIZE_BYTES)

            if not chunk:
                break

            bytes_copied += len(chunk)
            destination.write(chunk)
            digest.update(chunk)

        return bytes_copied

    @staticmethod
    def _remove_partial_file(path: Path) -> None:
        try:
            path.unlink(missing_ok=True)
        except OSError as error:
            raise DocumentStorageError(
                "Cannot clean up an incomplete managed document object."
            ) from error
