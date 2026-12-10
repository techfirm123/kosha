"""Domain models for locally managed documents."""

from __future__ import annotations

import re
from enum import StrEnum
from pathlib import PurePosixPath, PureWindowsPath
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
EXTENSION_PATTERN = re.compile(r"^\.[a-z0-9]{1,15}$")


class DocumentStatus(StrEnum):
    """Lifecycle states for an imported document."""

    IMPORTED = "imported"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"


class DocumentRecord(BaseModel):
    """Persistent metadata describing one locally managed document.

    Original document bytes are stored outside SQLite. The storage key
    identifies the managed copy without retaining the original filesystem
    path.
    """

    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
    )

    id: UUID

    original_filename: str = Field(
        min_length=1,
        max_length=255,
    )

    file_extension: str = Field(
        default="",
        max_length=16,
    )

    media_type: str | None = Field(
        default=None,
        max_length=255,
    )

    size_bytes: int = Field(
        gt=0,
    )

    sha256: str = Field(
        min_length=64,
        max_length=64,
    )

    storage_key: str = Field(
        min_length=1,
        max_length=256,
    )

    status: DocumentStatus = DocumentStatus.IMPORTED

    error_code: str | None = Field(
        default=None,
        max_length=128,
    )

    created_at: str = Field(min_length=1)
    updated_at: str = Field(min_length=1)
    processed_at: str | None = None

    @field_validator("original_filename")
    @classmethod
    def validate_original_filename(cls, value: str) -> str:
        """Accept a filename, never a path supplied by the caller."""

        if not value.strip():
            raise ValueError("Document filename cannot be empty.")

        if value in {".", ".."}:
            raise ValueError("Document filename is invalid.")

        if "/" in value or "\\" in value:
            raise ValueError("Document filename must not contain path separators.")

        if PurePosixPath(value).is_absolute():
            raise ValueError("Document filename must not be an absolute path.")

        if PureWindowsPath(value).is_absolute() or PureWindowsPath(value).drive:
            raise ValueError("Document filename must not contain a Windows path.")

        if any(ord(character) < 32 or ord(character) == 127 for character in value):
            raise ValueError("Document filename contains control characters.")

        return value

    @field_validator("file_extension")
    @classmethod
    def validate_file_extension(cls, value: str) -> str:
        """Normalize and validate a filename extension."""

        normalized = value.lower()

        if normalized and EXTENSION_PATTERN.fullmatch(normalized) is None:
            raise ValueError("Document file extension is invalid.")

        return normalized

    @field_validator("media_type")
    @classmethod
    def validate_media_type(cls, value: str | None) -> str | None:
        """Reject blank or control-character media types."""

        if value is None:
            return None

        if not value.strip():
            raise ValueError("Document media type cannot be empty.")

        if any(ord(character) < 32 or ord(character) == 127 for character in value):
            raise ValueError("Document media type contains control characters.")

        return value

    @field_validator("sha256")
    @classmethod
    def validate_sha256(cls, value: str) -> str:
        """Require a lowercase hexadecimal SHA-256 digest."""

        if SHA256_PATTERN.fullmatch(value) is None:
            raise ValueError("Document SHA-256 digest is invalid.")

        return value

    @field_validator("storage_key")
    @classmethod
    def validate_storage_key(cls, value: str) -> str:
        """Restrict storage keys to the managed object-key format."""

        if "\\" in value:
            raise ValueError("Document storage keys must use forward slashes.")

        path = PurePosixPath(value)
        windows_path = PureWindowsPath(value)

        if path.is_absolute() or windows_path.is_absolute() or windows_path.drive:
            raise ValueError("Document storage key must be relative.")

        if len(path.parts) != 3:
            raise ValueError("Document storage key has an invalid structure.")

        if path.parts[0] != "objects":
            raise ValueError("Document storage key must use the objects directory.")

        if not re.fullmatch(r"[0-9a-f]{2}", path.parts[1]):
            raise ValueError("Document storage key prefix is invalid.")

        if not path.parts[2].endswith(".blob"):
            raise ValueError("Document storage key must reference a blob.")

        try:
            UUID(path.parts[2][:-5])
        except ValueError as error:
            raise ValueError("Document storage key identifier is invalid.") from error

        return value

    @model_validator(mode="after")
    def validate_document_consistency(self) -> DocumentRecord:
        """Ensure identifiers, filenames, storage keys and states agree."""

        expected_storage_key = f"objects/{self.id.hex[:2]}/{self.id}.blob"

        if self.storage_key != expected_storage_key:
            raise ValueError("Document storage key does not match the document identifier.")

        expected_extension = PurePosixPath(self.original_filename).suffix.lower()

        if self.file_extension != expected_extension:
            raise ValueError("Document file extension does not match its original filename.")

        if self.status == DocumentStatus.FAILED:
            if not self.error_code:
                raise ValueError("Failed documents require an error code.")

            if self.processed_at is None:
                raise ValueError("Failed documents require a processing timestamp.")

        elif self.error_code is not None:
            raise ValueError("Only failed documents may contain a processing error code.")

        if self.status == DocumentStatus.READY and self.processed_at is None:
            raise ValueError("Ready documents require a processing timestamp.")

        if (
            self.status in {DocumentStatus.IMPORTED, DocumentStatus.PROCESSING}
            and self.processed_at is not None
        ):
            raise ValueError("Unprocessed documents must not have a processing timestamp.")

        return self
