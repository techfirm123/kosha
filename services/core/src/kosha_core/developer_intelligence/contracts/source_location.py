"""Portable source locations used throughout Developer Intelligence."""

from pathlib import PurePosixPath, PureWindowsPath

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class SourceLocation(BaseModel):
    """A source location relative to the selected repository root."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    relative_path: str = Field(min_length=1, max_length=2048)
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    start_column: int | None = Field(default=None, ge=1)
    end_column: int | None = Field(default=None, ge=1)
    start_byte_offset: int | None = Field(default=None, ge=0)
    end_byte_offset: int | None = Field(default=None, ge=0)

    @field_validator("relative_path")
    @classmethod
    def validate_relative_path(cls, value: str) -> str:
        """Reject absolute paths and paths that escape the repository."""

        if "\\" in value:
            raise ValueError("Source paths must use forward slashes.")

        posix_path = PurePosixPath(value)
        windows_path = PureWindowsPath(value)

        if posix_path.is_absolute() or windows_path.is_absolute():
            raise ValueError("Source locations must be repository-relative.")

        if any(part in {"", ".", ".."} for part in value.split("/")):
            raise ValueError("Source locations must not contain traversal segments.")

        if windows_path.drive:
            raise ValueError("Source locations must not contain a drive prefix.")

        return value

    @model_validator(mode="after")
    def validate_ranges(self) -> SourceLocation:
        """Ensure the ending position does not precede the starting position."""

        if self.end_line < self.start_line:
            raise ValueError("end_line must not precede start_line.")

        if (
            self.start_line == self.end_line
            and self.start_column is not None
            and self.end_column is not None
            and self.end_column < self.start_column
        ):
            raise ValueError("end_column must not precede start_column.")

        if (
            self.start_byte_offset is not None
            and self.end_byte_offset is not None
            and self.end_byte_offset < self.start_byte_offset
        ):
            raise ValueError("end_byte_offset must not precede start_byte_offset.")

        return self
