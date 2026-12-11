"""Domain model for persisted document text extraction metadata."""

from __future__ import annotations

import re
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")


class DocumentExtractionRecord(BaseModel):
    """Metadata describing an extracted document text artifact."""

    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
    )

    document_id: UUID
    extractor_name: Literal["plain_text", "markdown", "pdf", "docx"]
    extractor_version: str = Field(min_length=1, max_length=32)
    encoding: Literal["utf-8"] = "utf-8"
    content_storage_key: str = Field(min_length=1, max_length=128)
    content_sha256: str = Field(min_length=64, max_length=64)
    character_count: int = Field(ge=0)
    word_count: int = Field(ge=0)
    page_count: int | None = Field(default=None, ge=1)
    extracted_at: str = Field(min_length=1)

    @field_validator("content_sha256")
    @classmethod
    def validate_content_sha256(cls, value: str) -> str:
        if SHA256_PATTERN.fullmatch(value) is None:
            raise ValueError("Extracted content SHA-256 digest is invalid.")

        return value

    @model_validator(mode="after")
    def validate_extraction_metadata(self) -> DocumentExtractionRecord:
        expected_key = f"extracted/{self.document_id}.txt"

        if self.content_storage_key != expected_key:
            raise ValueError("Extracted content storage key is invalid.")

        if self.extractor_name == "pdf" and self.page_count is None:
            raise ValueError("PDF extraction metadata requires a page count.")

        if self.extractor_name != "pdf" and self.page_count is not None:
            raise ValueError("Only PDF extraction metadata may contain a page count.")

        return self
