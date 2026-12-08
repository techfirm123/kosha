"""Typed models for repository inventory, classification, and scan limits."""

from enum import StrEnum
from pathlib import PurePosixPath, PureWindowsPath

from pydantic import BaseModel, ConfigDict, Field, field_validator


class FileCategory(StrEnum):
    """Categories of files retained in the initial repository inventory."""

    SOURCE = "source"
    MANIFEST = "manifest"
    CONFIGURATION = "configuration"


class ScanOptions(BaseModel):
    """Hard limits applied to one repository inspection."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_entries: int = Field(default=100_000, ge=1, le=1_000_000)
    max_files: int = Field(default=20_000, ge=1, le=200_000)
    max_depth: int = Field(default=32, ge=1, le=128)
    max_file_size_bytes: int = Field(default=2_000_000, ge=1)
    max_total_bytes: int = Field(default=256_000_000, ge=1)
    max_manifest_bytes: int = Field(default=1_000_000, ge=1)
    max_ignore_file_bytes: int = Field(default=65_536, ge=1)


class RepositoryFile(BaseModel):
    """Read-only metadata for one relevant repository file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    relative_path: str = Field(min_length=1, max_length=2048)
    size_bytes: int = Field(ge=0)
    extension: str = Field(default="", max_length=32)
    category: FileCategory

    @field_validator("relative_path")
    @classmethod
    def validate_relative_path(cls, value: str) -> str:
        """Ensure repository file paths cannot escape the selected root."""

        if "\\" in value:
            raise ValueError("Repository paths must use forward slashes.")

        posix_path = PurePosixPath(value)
        windows_path = PureWindowsPath(value)

        if posix_path.is_absolute() or windows_path.is_absolute():
            raise ValueError("Repository file paths must be relative.")

        if any(part in {"", ".", ".."} for part in value.split("/")):
            raise ValueError("Repository file paths must not contain traversal segments.")

        if windows_path.drive:
            raise ValueError("Repository file paths must not contain a drive prefix.")

        return value


class RepositoryDiagnostic(BaseModel):
    """A non-fatal issue encountered during repository inspection."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    code: str = Field(min_length=1, max_length=128)
    message: str = Field(min_length=1, max_length=2048)
    severity: str = Field(default="warning", pattern="^(info|warning|error)$")
    relative_path: str | None = Field(default=None, max_length=2048)


class ScanStatistics(BaseModel):
    """Counters and completion information for one repository scan."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    entries_seen: int = Field(default=0, ge=0)
    directories_seen: int = Field(default=0, ge=0)
    files_seen: int = Field(default=0, ge=0)
    files_included: int = Field(default=0, ge=0)
    files_skipped: int = Field(default=0, ge=0)
    bytes_seen: int = Field(default=0, ge=0)
    scan_truncated: bool = False
    scan_cancelled: bool = False
    elapsed_ms: float = Field(default=0.0, ge=0)


class RepositoryProject(BaseModel):
    """A detected project or module inside a repository."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    project_id: str = Field(min_length=1, max_length=128)
    root_relative_path: str = Field(min_length=1, max_length=2048)
    languages: tuple[str, ...] = ()
    frameworks: tuple[str, ...] = ()
    build_systems: tuple[str, ...] = ()
    manifests: tuple[str, ...] = ()
    source_file_count: int = Field(default=0, ge=0)


class RepositoryProfile(BaseModel):
    """Read-only repository inventory and discovered project profile."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repository_id: str = Field(min_length=1, max_length=128)
    root_path: str = Field(min_length=1, max_length=4096)
    projects: tuple[RepositoryProject, ...] = ()
    files: tuple[RepositoryFile, ...] = ()
    diagnostics: tuple[RepositoryDiagnostic, ...] = ()
    statistics: ScanStatistics
