"""Tests for local TXT and Markdown document extraction."""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path

import pytest

from kosha_core.documents.errors import DocumentNotFoundError
from kosha_core.documents.import_service import DocumentImportService
from kosha_core.documents.models import DocumentStatus
from kosha_core.documents.storage import DocumentStorage
from kosha_core.documents.text_extraction import (
    DocumentTextExtractionError,
    DocumentTextExtractionService,
    DocumentTextStorage,
)
from kosha_core.persistence.database import Database
from kosha_core.persistence.repositories.document_extractions import (
    DocumentExtractionRepository,
)
from kosha_core.persistence.repositories.documents import DocumentRepository


@pytest.fixture
def extraction_environment(tmp_path: Path):
    """Create isolated document and extraction services."""

    database = Database(tmp_path / "database" / "kosha.sqlite3")
    database.initialize()

    document_storage = DocumentStorage(tmp_path / "documents")
    text_storage = DocumentTextStorage(tmp_path / "documents")

    document_repository = DocumentRepository(database)
    extraction_repository = DocumentExtractionRepository(database)

    import_service = DocumentImportService(
        document_repository,
        document_storage,
    )

    extraction_service = DocumentTextExtractionService(
        documents=document_repository,
        extractions=extraction_repository,
        document_storage=document_storage,
        text_storage=text_storage,
    )

    return {
        "database": database,
        "document_storage": document_storage,
        "text_storage": text_storage,
        "document_repository": document_repository,
        "extraction_repository": extraction_repository,
        "import_service": import_service,
        "extraction_service": extraction_service,
    }


def import_document(
    tmp_path: Path,
    environment,
    filename: str,
    content: bytes,
):
    """Create a source file and import it into managed storage."""

    source_directory = tmp_path / f"source-{filename}"
    source_directory.mkdir(parents=True, exist_ok=True)

    source = source_directory / filename
    source.write_bytes(content)

    return environment["import_service"].import_file(source)


def test_extracts_plain_text_and_persists_metadata_and_content(
    tmp_path: Path,
    extraction_environment,
) -> None:
    content = (
        "Kosha local knowledge.\n"
        "Document extraction is deterministic.\n"
        "All processing stays on this device."
    )

    document = import_document(
        tmp_path,
        extraction_environment,
        "notes.txt",
        content.encode("utf-8"),
    )

    assert document.status == DocumentStatus.IMPORTED

    processed = extraction_environment["extraction_service"].process(document)

    assert processed.status == DocumentStatus.READY
    assert processed.error_code is None
    assert processed.processed_at is not None

    extraction = extraction_environment["extraction_repository"].get(
        document.id,
    )

    assert extraction is not None
    assert extraction.document_id == document.id
    assert extraction.extractor_name == "plain_text"
    assert extraction.extractor_version == "1.0"
    assert extraction.encoding == "utf-8"
    assert extraction.character_count == len(content)
    assert extraction.word_count == len(content.split())
    assert (
        extraction.content_sha256
        == hashlib.sha256(
            content.encode("utf-8"),
        ).hexdigest()
    )

    stored_text = extraction_environment["text_storage"].read_text(
        extraction.content_storage_key,
    )

    assert stored_text == content

    retrieved_extraction, retrieved_text = extraction_environment["extraction_service"].get_text(
        document.id
    )

    assert retrieved_extraction == extraction
    assert retrieved_text == content


def test_extracts_markdown_preserving_markup_and_normalizing_line_endings(
    tmp_path: Path,
    extraction_environment,
) -> None:
    source_content = (
        b"\xef\xbb\xbf"
        b"# Kosha Notes\r\n"
        b"\r\n"
        b"- First item\r\n"
        b"- Second item\r\n"
        b"\r\n"
        b"```python\r\n"
        b"print('local')\r\n"
        b"```\r\n"
    )

    expected_content = (
        "# Kosha Notes\n\n- First item\n- Second item\n\n```python\nprint('local')\n```\n"
    )

    document = import_document(
        tmp_path,
        extraction_environment,
        "notes.md",
        source_content,
    )

    processed = extraction_environment["extraction_service"].process(document)

    assert processed.status == DocumentStatus.READY

    extraction, extracted_text = extraction_environment["extraction_service"].get_text(document.id)

    assert extraction.extractor_name == "markdown"
    assert extracted_text == expected_content
    assert "\r" not in extracted_text


def test_supports_markdown_long_extension(
    tmp_path: Path,
    extraction_environment,
) -> None:
    document = import_document(
        tmp_path,
        extraction_environment,
        "notes.markdown",
        b"# Long extension",
    )

    processed = extraction_environment["extraction_service"].process(document)

    assert processed.status == DocumentStatus.READY

    extraction = extraction_environment["extraction_repository"].get(
        document.id,
    )

    assert extraction is not None
    assert extraction.extractor_name == "markdown"


def test_invalid_utf8_document_is_marked_failed_without_losing_import(
    tmp_path: Path,
    extraction_environment,
) -> None:
    document = import_document(
        tmp_path,
        extraction_environment,
        "invalid.txt",
        b"\xff\xfe\xfa",
    )

    processed = extraction_environment["extraction_service"].process(document)

    assert processed.status == DocumentStatus.FAILED
    assert processed.error_code == "invalid_text_encoding"
    assert processed.processed_at is not None

    assert extraction_environment["document_repository"].get(document.id) is not None

    assert (
        extraction_environment["extraction_repository"].get(
            document.id,
        )
        is None
    )

    extracted_directory = extraction_environment["text_storage"].root / "extracted"

    assert not extracted_directory.exists()


def test_binary_nul_content_is_not_treated_as_text(
    tmp_path: Path,
    extraction_environment,
) -> None:
    document = import_document(
        tmp_path,
        extraction_environment,
        "binary-like.txt",
        b"valid text\x00unexpected content",
    )

    processed = extraction_environment["extraction_service"].process(document)

    assert processed.status == DocumentStatus.FAILED
    assert processed.error_code == "invalid_text_content"


def test_source_checksum_is_verified_before_extraction(
    tmp_path: Path,
    extraction_environment,
) -> None:
    document = import_document(
        tmp_path,
        extraction_environment,
        "tampered.txt",
        b"Original imported content",
    )

    managed_path = extraction_environment["document_storage"].root / document.storage_key

    managed_path.write_bytes(b"Modified content")

    processed = extraction_environment["extraction_service"].process(document)

    assert processed.status == DocumentStatus.FAILED
    assert processed.error_code == "source_integrity_failed"

    assert (
        extraction_environment["extraction_repository"].get(
            document.id,
        )
        is None
    )


def test_unsupported_pdf_and_docx_remain_imported(
    tmp_path: Path,
    extraction_environment,
) -> None:
    pdf = import_document(
        tmp_path,
        extraction_environment,
        "report.pdf",
        b"PDF content placeholder",
    )

    docx = import_document(
        tmp_path,
        extraction_environment,
        "report.docx",
        b"DOCX content placeholder",
    )

    processed_pdf = extraction_environment["extraction_service"].process(pdf)
    processed_docx = extraction_environment["extraction_service"].process(docx)

    assert processed_pdf.status == DocumentStatus.IMPORTED
    assert processed_docx.status == DocumentStatus.IMPORTED

    assert extraction_environment["extraction_repository"].get(pdf.id) is None
    assert extraction_environment["extraction_repository"].get(docx.id) is None


def test_process_pending_recovers_existing_text_documents(
    tmp_path: Path,
    extraction_environment,
) -> None:
    plain_text = import_document(
        tmp_path,
        extraction_environment,
        "existing.txt",
        b"Previously imported text.",
    )

    markdown = import_document(
        tmp_path,
        extraction_environment,
        "existing.md",
        b"# Previously imported Markdown",
    )

    docx = import_document(
        tmp_path,
        extraction_environment,
        "existing.docx",
        b"Word document placeholder",
    )

    processed = extraction_environment["extraction_service"].process_pending()

    assert len(processed) == 2

    results = {document.id: document.status for document in processed}

    assert results[plain_text.id] == DocumentStatus.READY
    assert results[markdown.id] == DocumentStatus.READY

    assert (
        extraction_environment["document_repository"]
        .get(
            docx.id,
        )
        .status
        == DocumentStatus.IMPORTED
    )

    # Recovery is idempotent. Ready documents are not processed again.
    assert extraction_environment["extraction_service"].process_pending() == ()


def test_extracted_content_permissions_are_private(
    tmp_path: Path,
    extraction_environment,
) -> None:
    document = import_document(
        tmp_path,
        extraction_environment,
        "private.txt",
        b"Private extracted content.",
    )

    processed = extraction_environment["extraction_service"].process(document)

    assert processed.status == DocumentStatus.READY

    extracted_directory = extraction_environment["text_storage"].root / "extracted"
    extracted_file = extracted_directory / f"{document.id}.txt"

    assert extracted_directory.is_dir()
    assert extracted_file.is_file()

    if os.name == "posix":
        directory_mode = stat.S_IMODE(extracted_directory.stat().st_mode)
        file_mode = stat.S_IMODE(extracted_file.stat().st_mode)

        assert directory_mode == 0o700
        assert file_mode == 0o600


def test_extracted_content_checksum_is_verified_when_read(
    tmp_path: Path,
    extraction_environment,
) -> None:
    document = import_document(
        tmp_path,
        extraction_environment,
        "checksum.txt",
        b"Content with a verified checksum.",
    )

    processed = extraction_environment["extraction_service"].process(document)

    assert processed.status == DocumentStatus.READY

    extraction = extraction_environment["extraction_repository"].get(
        document.id,
    )

    assert extraction is not None

    extracted_path = extraction_environment["text_storage"].root / extraction.content_storage_key

    extracted_path.write_text(
        "Modified extracted text.",
        encoding="utf-8",
    )

    with pytest.raises(
        DocumentTextExtractionError,
        match="integrity check",
    ):
        extraction_environment["extraction_service"].get_text(document.id)


def test_get_text_rejects_documents_without_extraction(
    extraction_environment,
) -> None:
    from uuid import uuid4

    with pytest.raises(DocumentNotFoundError):
        extraction_environment["extraction_service"].get_text(uuid4())


def test_document_extractions_migration_is_applied(
    extraction_environment,
) -> None:
    database = extraction_environment["database"]

    with database.connection() as connection:
        migration = connection.execute(
            """
            SELECT version, name
            FROM schema_migrations
            WHERE version = 4
            """
        ).fetchone()

        table = connection.execute(
            """
            SELECT name
            FROM sqlite_master
            WHERE type = 'table'
              AND name = 'document_extractions'
            """
        ).fetchone()

        columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(document_extractions)").fetchall()
        }

    assert migration is not None
    assert migration["name"] == "document_extractions"
    assert table is not None

    assert {
        "document_id",
        "extractor_name",
        "extractor_version",
        "encoding",
        "content_storage_key",
        "content_sha256",
        "character_count",
        "word_count",
        "extracted_at",
    }.issubset(columns)
