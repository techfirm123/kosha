"""Tests for secure local document storage."""

from __future__ import annotations

import hashlib
import stat
from pathlib import Path
from uuid import uuid4

import pytest

from kosha_core.documents.errors import (
    DocumentSourceError,
    DocumentStorageError,
    DocumentTooLargeError,
    UnsupportedDocumentTypeError,
)
from kosha_core.documents.storage import DocumentStorage


def test_store_creates_managed_object_and_calculates_sha256(
    tmp_path: Path,
) -> None:
    content = b"%PDF-1.7\nKosha test document\n"
    source = tmp_path / "annual-report.pdf"
    source.write_bytes(content)

    storage_root = tmp_path / "managed-documents"
    storage = DocumentStorage(storage_root)
    document_id = uuid4()

    stored = storage.store(source, document_id)

    expected_key = f"objects/{document_id.hex[:2]}/{document_id}.blob"
    managed_file = storage_root / expected_key

    assert stored.filename == "annual-report.pdf"
    assert stored.extension == ".pdf"
    assert stored.media_type == "application/pdf"
    assert stored.size_bytes == len(content)
    assert stored.sha256 == hashlib.sha256(content).hexdigest()
    assert stored.storage_key == expected_key
    assert managed_file.read_bytes() == content

    assert stat.S_IMODE(managed_file.stat().st_mode) & 0o077 == 0
    assert stat.S_IMODE(storage_root.stat().st_mode) & 0o077 == 0


@pytest.mark.parametrize(
    ("filename", "expected_extension", "expected_media_type"),
    [
        ("notes.txt", ".txt", "text/plain"),
        ("guide.md", ".md", "text/markdown"),
        ("guide.markdown", ".markdown", "text/markdown"),
        (
            "manual.docx",
            ".docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ),
    ],
)
def test_store_supports_configured_document_types(
    tmp_path: Path,
    filename: str,
    expected_extension: str,
    expected_media_type: str,
) -> None:
    source = tmp_path / filename
    source.write_bytes(b"test document content")

    storage = DocumentStorage(tmp_path / "managed-documents")

    stored = storage.store(source, uuid4())

    assert stored.extension == expected_extension
    assert stored.media_type == expected_media_type


def test_store_rejects_unsupported_extension(
    tmp_path: Path,
) -> None:
    source = tmp_path / "program.exe"
    source.write_bytes(b"not a document")

    storage_root = tmp_path / "managed-documents"
    storage = DocumentStorage(storage_root)

    with pytest.raises(UnsupportedDocumentTypeError):
        storage.store(source, uuid4())

    assert not storage_root.exists()


def test_store_rejects_document_over_size_limit(
    tmp_path: Path,
) -> None:
    source = tmp_path / "large.txt"
    source.write_bytes(b"12345")

    storage = DocumentStorage(
        tmp_path / "managed-documents",
        max_document_size_bytes=4,
    )

    with pytest.raises(DocumentTooLargeError):
        storage.store(source, uuid4())

    assert list((tmp_path / "managed-documents").rglob("*.blob")) == []


def test_store_accepts_document_at_exact_size_limit(
    tmp_path: Path,
) -> None:
    source = tmp_path / "limit.txt"
    source.write_bytes(b"1234")

    storage = DocumentStorage(
        tmp_path / "managed-documents",
        max_document_size_bytes=4,
    )

    stored = storage.store(source, uuid4())

    assert stored.size_bytes == 4


def test_store_rejects_empty_document(
    tmp_path: Path,
) -> None:
    source = tmp_path / "empty.txt"
    source.write_bytes(b"")

    storage = DocumentStorage(tmp_path / "managed-documents")

    with pytest.raises(DocumentSourceError):
        storage.store(source, uuid4())


def test_store_rejects_relative_source_path(
    tmp_path: Path,
) -> None:
    storage = DocumentStorage(tmp_path / "managed-documents")

    with pytest.raises(DocumentSourceError):
        storage.store(Path("relative.txt"), uuid4())


def test_store_rejects_symbolic_link_source(
    tmp_path: Path,
) -> None:
    original = tmp_path / "original.txt"
    original.write_text("document content", encoding="utf-8")

    source_link = tmp_path / "linked.txt"
    source_link.symlink_to(original)

    storage = DocumentStorage(tmp_path / "managed-documents")

    with pytest.raises(DocumentSourceError):
        storage.store(source_link, uuid4())


def test_delete_removes_managed_object(
    tmp_path: Path,
) -> None:
    source = tmp_path / "notes.txt"
    source.write_text("document content", encoding="utf-8")

    storage_root = tmp_path / "managed-documents"
    storage = DocumentStorage(storage_root)

    stored = storage.store(source, uuid4())
    managed_file = storage_root / stored.storage_key

    assert managed_file.is_file()
    assert storage.delete(stored.storage_key) is True
    assert not managed_file.exists()
    assert storage.delete(stored.storage_key) is False


@pytest.mark.parametrize(
    "storage_key",
    [
        "",
        "../outside.txt",
        "/tmp/outside.txt",
        "objects/../outside.blob",
        "objects/ab/not-a-uuid.blob",
        "objects/ff/00000000-0000-0000-0000-000000000000.blob",
    ],
)
def test_delete_rejects_invalid_storage_key(
    tmp_path: Path,
    storage_key: str,
) -> None:
    storage = DocumentStorage(tmp_path / "managed-documents")

    with pytest.raises(DocumentStorageError):
        storage.delete(storage_key)
