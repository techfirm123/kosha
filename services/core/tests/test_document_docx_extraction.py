"""Tests for local DOCX text extraction."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from importlib.resources import files
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pytest
from docx import Document as WordDocument

from kosha_core.documents.docx_extraction import DocxTextExtractionService
from kosha_core.documents.import_service import DocumentImportService
from kosha_core.documents.models import DocumentRecord, DocumentStatus
from kosha_core.documents.storage import DocumentStorage
from kosha_core.documents.text_extraction import (
    DocumentTextExtractionService,
    DocumentTextStorage,
)
from kosha_core.persistence.database import Database
from kosha_core.persistence.repositories.document_extractions import (
    DocumentExtractionRepository,
)
from kosha_core.persistence.repositories.documents import DocumentRepository


@pytest.fixture
def docx_environment(tmp_path: Path):
    """Create isolated document and DOCX extraction services."""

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

    extraction_service = DocxTextExtractionService(
        documents=document_repository,
        extractions=extraction_repository,
        document_storage=document_storage,
        text_storage=text_storage,
    )

    # Extracted text retrieval is shared across all document formats.
    text_reader = DocumentTextExtractionService(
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
        "text_reader": text_reader,
    }


def build_docx(builder=None) -> bytes:
    """Build an in-memory DOCX fixture."""

    document = WordDocument()

    if builder is not None:
        builder(document)

    output = BytesIO()
    document.save(output)

    return output.getvalue()


def import_docx(
    tmp_path: Path,
    environment,
    filename: str,
    content: bytes,
):
    """Write a DOCX source and import it into managed storage."""

    source_directory = tmp_path / f"source-{filename}"
    source_directory.mkdir(parents=True, exist_ok=True)

    source = source_directory / filename
    source.write_bytes(content)

    return environment["import_service"].import_file(source)


def test_extracts_paragraphs_and_tables_in_document_order(
    tmp_path: Path,
    docx_environment,
) -> None:
    def populate(document) -> None:
        document.add_paragraph("Opening paragraph")

        table = document.add_table(rows=2, cols=2)
        table.cell(0, 0).text = "First row, first cell"
        table.cell(0, 1).text = "First row, second cell"
        table.cell(1, 0).text = "Second row, first cell"
        table.cell(1, 1).text = "Second row, second cell"

        document.add_paragraph("Closing paragraph")

    document = import_docx(
        tmp_path,
        docx_environment,
        "ordered-content.docx",
        build_docx(populate),
    )

    processed = docx_environment["extraction_service"].process(document)

    assert processed.status == DocumentStatus.READY
    assert processed.error_code is None
    assert processed.processed_at is not None

    extraction = docx_environment["extraction_repository"].get(document.id)

    assert extraction is not None
    assert extraction.extractor_name == "docx"
    assert extraction.extractor_version == "1.0"
    assert extraction.encoding == "utf-8"
    assert extraction.page_count is None

    extracted_text = docx_environment["text_storage"].read_text(
        extraction.content_storage_key,
    )

    assert "Opening paragraph" in extracted_text
    assert "First row, first cell" in extracted_text
    assert "First row, second cell" in extracted_text
    assert "Second row, first cell" in extracted_text
    assert "Second row, second cell" in extracted_text
    assert "Closing paragraph" in extracted_text

    assert (
        extracted_text.index("Opening paragraph")
        < extracted_text.index("First row, first cell")
        < extracted_text.index("Closing paragraph")
    )

    assert extraction.character_count == len(extracted_text)
    assert extraction.word_count == len(extracted_text.split())

    assert extraction.content_sha256 == hashlib.sha256(extracted_text.encode("utf-8")).hexdigest()

    # Verify retrieval through the shared extracted-content reader.
    retrieved_extraction, retrieved_text = docx_environment["text_reader"].get_text(
        document.id,
    )

    assert retrieved_extraction == extraction
    assert retrieved_text == extracted_text


def test_extracts_nested_tables_and_cell_paragraphs(
    tmp_path: Path,
    docx_environment,
) -> None:
    def populate(document) -> None:
        table = document.add_table(rows=1, cols=1)
        cell = table.cell(0, 0)

        cell.paragraphs[0].text = "Outer cell opening"

        nested_table = cell.add_table(rows=1, cols=2)
        nested_table.cell(0, 0).text = "Nested cell one"
        nested_table.cell(0, 1).text = "Nested cell two"

        cell.add_paragraph("Outer cell closing")

    document = import_docx(
        tmp_path,
        docx_environment,
        "nested-tables.docx",
        build_docx(populate),
    )

    processed = docx_environment["extraction_service"].process(document)

    assert processed.status == DocumentStatus.READY

    extraction = docx_environment["extraction_repository"].get(document.id)

    assert extraction is not None

    extracted_text = docx_environment["text_storage"].read_text(
        extraction.content_storage_key,
    )

    assert "Outer cell opening" in extracted_text
    assert "Nested cell one" in extracted_text
    assert "Nested cell two" in extracted_text
    assert "Outer cell closing" in extracted_text

    assert (
        extracted_text.index("Outer cell opening")
        < extracted_text.index("Nested cell one")
        < extracted_text.index("Nested cell two")
        < extracted_text.index("Outer cell closing")
    )


def test_extracts_paragraph_tabs_and_line_breaks(
    tmp_path: Path,
    docx_environment,
) -> None:
    def populate(document) -> None:
        document.add_paragraph("Column one\tColumn two\nSecond line")

    document = import_docx(
        tmp_path,
        docx_environment,
        "paragraph-formatting.docx",
        build_docx(populate),
    )

    processed = docx_environment["extraction_service"].process(document)

    assert processed.status == DocumentStatus.READY

    extraction = docx_environment["extraction_repository"].get(document.id)

    assert extraction is not None

    extracted_text = docx_environment["text_storage"].read_text(
        extraction.content_storage_key,
    )

    assert "Column one\tColumn two\nSecond line" in extracted_text


def test_empty_docx_is_retained_and_marked_failed(
    tmp_path: Path,
    docx_environment,
) -> None:
    document = import_docx(
        tmp_path,
        docx_environment,
        "empty.docx",
        build_docx(),
    )

    processed = docx_environment["extraction_service"].process(document)

    assert processed.status == DocumentStatus.FAILED
    assert processed.error_code == "docx_no_extractable_text"
    assert processed.processed_at is not None

    managed_source = docx_environment["document_storage"].root / document.storage_key

    assert managed_source.is_file()

    assert docx_environment["extraction_repository"].get(document.id) is None


def test_malformed_docx_is_retained_and_marked_failed(
    tmp_path: Path,
    docx_environment,
) -> None:
    original_content = b"This is not a valid Word document."

    document = import_docx(
        tmp_path,
        docx_environment,
        "malformed.docx",
        original_content,
    )

    processed = docx_environment["extraction_service"].process(document)

    assert processed.status == DocumentStatus.FAILED
    assert processed.error_code == "invalid_docx"

    managed_source = docx_environment["document_storage"].root / document.storage_key

    assert managed_source.is_file()
    assert managed_source.read_bytes() == original_content

    assert docx_environment["extraction_repository"].get(document.id) is None


def test_docx_package_size_limit_is_enforced(
    tmp_path: Path,
    docx_environment,
) -> None:
    document = import_docx(
        tmp_path,
        docx_environment,
        "oversized-package.docx",
        build_docx(lambda doc: doc.add_paragraph("A normal Word document.")),
    )

    limited_service = DocxTextExtractionService(
        documents=docx_environment["document_repository"],
        extractions=docx_environment["extraction_repository"],
        document_storage=docx_environment["document_storage"],
        text_storage=docx_environment["text_storage"],
        max_package_uncompressed_size_bytes=32,
    )

    processed = limited_service.process(document)

    assert processed.status == DocumentStatus.FAILED
    assert processed.error_code == "docx_package_too_large"

    assert docx_environment["extraction_repository"].get(document.id) is None


def test_managed_docx_checksum_is_verified_before_extraction(
    tmp_path: Path,
    docx_environment,
) -> None:
    original_content = build_docx(
        lambda doc: doc.add_paragraph("Original content"),
    )

    document = import_docx(
        tmp_path,
        docx_environment,
        "tampered.docx",
        original_content,
    )

    managed_source = docx_environment["document_storage"].root / document.storage_key

    managed_source.write_bytes(
        build_docx(lambda doc: doc.add_paragraph("Changed content")),
    )

    processed = docx_environment["extraction_service"].process(document)

    assert processed.status == DocumentStatus.FAILED
    assert processed.error_code == "source_integrity_failed"

    assert docx_environment["extraction_repository"].get(document.id) is None


def test_pending_docx_extraction_is_recovered_idempotently(
    tmp_path: Path,
    docx_environment,
) -> None:
    first = import_docx(
        tmp_path,
        docx_environment,
        "first.docx",
        build_docx(lambda doc: doc.add_paragraph("First pending Word document")),
    )

    second = import_docx(
        tmp_path,
        docx_environment,
        "second.docx",
        build_docx(lambda doc: doc.add_paragraph("Second pending Word document")),
    )

    empty = import_docx(
        tmp_path,
        docx_environment,
        "empty-pending.docx",
        build_docx(),
    )

    processed = docx_environment["extraction_service"].process_pending()

    assert len(processed) == 3

    results = {document.id: document for document in processed}

    assert results[first.id].status == DocumentStatus.READY
    assert results[second.id].status == DocumentStatus.READY

    assert results[empty.id].status == DocumentStatus.FAILED
    assert results[empty.id].error_code == "docx_no_extractable_text"

    assert docx_environment["extraction_repository"].get(first.id) is not None
    assert docx_environment["extraction_repository"].get(second.id) is not None
    assert docx_environment["extraction_repository"].get(empty.id) is None

    assert docx_environment["extraction_service"].process_pending() == ()


def test_docx_migration_preserves_existing_pdf_extraction_metadata(
    tmp_path: Path,
) -> None:
    """An upgrade from schema version 5 must preserve PDF page counts."""

    migrations_directory = tmp_path / "migrations"
    migrations_directory.mkdir()

    package_migrations = files("kosha_core.persistence.migrations")

    for version in range(1, 6):
        filename = next(
            item.name
            for item in package_migrations.iterdir()
            if item.name.startswith(f"{version:04d}_") and item.suffix == ".sql"
        )

        (migrations_directory / filename).write_bytes(
            package_migrations.joinpath(filename).read_bytes()
        )

    database = Database(
        tmp_path / "database" / "legacy.sqlite3",
        migrations_dir=migrations_directory,
    )

    database.initialize()

    document_id = uuid4()
    timestamp = datetime.now(UTC).isoformat()

    document = DocumentRecord(
        id=document_id,
        original_filename="legacy.pdf",
        file_extension=".pdf",
        media_type="application/pdf",
        size_bytes=4,
        sha256="a" * 64,
        storage_key=f"objects/{document_id.hex[:2]}/{document_id}.blob",
        status=DocumentStatus.READY,
        created_at=timestamp,
        updated_at=timestamp,
        processed_at=timestamp,
    )

    DocumentRepository(database).create(document)

    content_key = f"extracted/{document_id}.txt"
    content_hash = hashlib.sha256(b"Legacy PDF text").hexdigest()

    with database.transaction() as connection:
        connection.execute(
            """
            INSERT INTO document_extractions (
                document_id,
                extractor_name,
                extractor_version,
                encoding,
                content_storage_key,
                content_sha256,
                character_count,
                word_count,
                page_count,
                extracted_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(document_id),
                "pdf",
                "1.0",
                "utf-8",
                content_key,
                content_hash,
                len("Legacy PDF text"),
                len("Legacy PDF text".split()),
                3,
                timestamp,
            ),
        )

    migration_filename = "0006_docx_extractions.sql"

    (migrations_directory / migration_filename).write_bytes(
        package_migrations.joinpath(migration_filename).read_bytes()
    )

    database.initialize()

    extraction = DocumentExtractionRepository(database).get(document_id)

    assert extraction is not None
    assert extraction.extractor_name == "pdf"
    assert extraction.content_storage_key == content_key
    assert extraction.content_sha256 == content_hash
    assert extraction.page_count == 3
