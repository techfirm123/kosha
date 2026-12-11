"""Tests for local PDF text extraction."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from uuid import uuid4

import pytest

from kosha_core.documents.import_service import DocumentImportService
from kosha_core.documents.models import DocumentRecord, DocumentStatus
from kosha_core.documents.pdf_extraction import PdfTextExtractionService
from kosha_core.documents.storage import DocumentStorage
from kosha_core.documents.text_extraction import DocumentTextStorage
from kosha_core.persistence.database import Database
from kosha_core.persistence.repositories.document_extractions import (
    DocumentExtractionRepository,
)
from kosha_core.persistence.repositories.documents import DocumentRepository


def build_pdf(page_texts: list[str]) -> bytes:
    """Build a small valid PDF with one text stream per page."""

    objects: dict[int, bytes] = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
    }

    page_ids = [4 + (index * 2) for index in range(len(page_texts))]

    kids = " ".join(f"{page_id} 0 R" for page_id in page_ids)

    objects[2] = (f"<< /Type /Pages /Kids [{kids}] /Count {len(page_texts)} >>").encode("ascii")

    objects[3] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"

    for index, page_text in enumerate(page_texts):
        page_id = page_ids[index]
        content_id = page_id + 1

        escaped_text = (
            page_text.replace("\\", "\\\\")
            .replace("(", "\\(")
            .replace(")", "\\)")
            .replace("\r", "")
            .replace("\n", "\\n")
        )

        if page_text:
            stream = (f"BT\n/F1 12 Tf\n72 720 Td\n({escaped_text}) Tj\nET").encode("latin-1")
        else:
            stream = b""

        objects[page_id] = (
            f"<< /Type /Page /Parent 2 0 R "
            f"/MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> "
            f"/Contents {content_id} 0 R >>"
        ).encode("ascii")

        objects[content_id] = (
            f"<< /Length {len(stream)} >>\nstream\n".encode("ascii") + stream + b"\nendstream"
        )

    output = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]

    for object_id in sorted(objects):
        offsets.append(len(output))
        output.extend(f"{object_id} 0 obj\n".encode("ascii"))
        output.extend(objects[object_id])
        output.extend(b"\nendobj\n")

    xref_offset = len(output)

    output.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    output.extend(b"0000000000 65535 f \n")

    for offset in offsets[1:]:
        output.extend(f"{offset:010d} 00000 n \n".encode("ascii"))

    output.extend(
        (
            f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n"
        ).encode("ascii")
    )

    return bytes(output)


@pytest.fixture
def pdf_environment(tmp_path: Path):
    """Create isolated document and PDF extraction services."""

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

    extraction_service = PdfTextExtractionService(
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


def import_pdf(
    tmp_path: Path,
    environment,
    filename: str,
    content: bytes,
) -> DocumentRecord:
    """Write a PDF source and import it into managed storage."""

    source_directory = tmp_path / f"source-{filename}"
    source_directory.mkdir(parents=True, exist_ok=True)

    source = source_directory / filename
    source.write_bytes(content)

    return environment["import_service"].import_file(source)


def test_extracts_pdf_text_and_persists_page_count_and_metadata(
    tmp_path: Path,
    pdf_environment,
) -> None:
    pdf_content = build_pdf(
        [
            "First page content",
            "Second page content",
        ]
    )

    document = import_pdf(
        tmp_path,
        pdf_environment,
        "two-pages.pdf",
        pdf_content,
    )

    processed = pdf_environment["extraction_service"].process(document)

    assert processed.status == DocumentStatus.READY
    assert processed.error_code is None
    assert processed.processed_at is not None

    extraction = pdf_environment["extraction_repository"].get(document.id)

    assert extraction is not None
    assert extraction.document_id == document.id
    assert extraction.extractor_name == "pdf"
    assert extraction.extractor_version == "1.0"
    assert extraction.encoding == "utf-8"
    assert extraction.page_count == 2
    assert extraction.character_count > 0
    assert extraction.word_count > 0

    extracted_text = pdf_environment["text_storage"].read_text(
        extraction.content_storage_key,
    )

    sections = extracted_text.split("\f")

    assert len(sections) == 2
    assert "First page content" in sections[0]
    assert "Second page content" in sections[1]

    assert (
        extraction.content_sha256
        == hashlib.sha256(
            extracted_text.encode("utf-8"),
        ).hexdigest()
    )


def test_preserves_empty_page_boundary_in_mixed_pdf(
    tmp_path: Path,
    pdf_environment,
) -> None:
    document = import_pdf(
        tmp_path,
        pdf_environment,
        "mixed-pages.pdf",
        build_pdf(
            [
                "Text before a blank page",
                "",
                "Text after a blank page",
            ]
        ),
    )

    processed = pdf_environment["extraction_service"].process(document)

    assert processed.status == DocumentStatus.READY

    extraction = pdf_environment["extraction_repository"].get(document.id)

    assert extraction is not None
    assert extraction.page_count == 3

    extracted_text = pdf_environment["text_storage"].read_text(
        extraction.content_storage_key,
    )

    sections = extracted_text.split("\f")

    assert len(sections) == 3
    assert "Text before a blank page" in sections[0]
    assert sections[1].strip() == ""
    assert "Text after a blank page" in sections[2]


def test_scanned_or_image_only_pdf_is_marked_for_future_ocr(
    tmp_path: Path,
    pdf_environment,
) -> None:
    original_content = build_pdf([""])

    document = import_pdf(
        tmp_path,
        pdf_environment,
        "scanned.pdf",
        original_content,
    )

    processed = pdf_environment["extraction_service"].process(document)

    assert processed.status == DocumentStatus.FAILED
    assert processed.error_code == "pdf_no_extractable_text"
    assert processed.processed_at is not None

    # Failed extraction must not delete the user's imported original.
    managed_source = pdf_environment["document_storage"].root / document.storage_key

    assert managed_source.is_file()
    assert managed_source.read_bytes() == original_content

    assert pdf_environment["extraction_repository"].get(document.id) is None


def test_malformed_pdf_is_retained_and_marked_failed(
    tmp_path: Path,
    pdf_environment,
) -> None:
    document = import_pdf(
        tmp_path,
        pdf_environment,
        "malformed.pdf",
        b"This is not a valid PDF document.",
    )

    processed = pdf_environment["extraction_service"].process(document)

    assert processed.status == DocumentStatus.FAILED
    assert processed.error_code in {
        "invalid_pdf",
        "pdf_read_failed",
    }

    assert pdf_environment["document_repository"].get(document.id).status == DocumentStatus.FAILED

    assert pdf_environment["extraction_repository"].get(document.id) is None


def test_pdf_page_limit_is_enforced(
    tmp_path: Path,
    pdf_environment,
) -> None:
    document = import_pdf(
        tmp_path,
        pdf_environment,
        "too-many-pages.pdf",
        build_pdf(
            [
                "First page",
                "Second page",
            ]
        ),
    )

    limited_service = PdfTextExtractionService(
        documents=pdf_environment["document_repository"],
        extractions=pdf_environment["extraction_repository"],
        document_storage=pdf_environment["document_storage"],
        text_storage=pdf_environment["text_storage"],
        max_page_count=1,
    )

    processed = limited_service.process(document)

    assert processed.status == DocumentStatus.FAILED
    assert processed.error_code == "pdf_too_many_pages"


def test_managed_pdf_checksum_is_verified_before_extraction(
    tmp_path: Path,
    pdf_environment,
) -> None:
    original_content = build_pdf(["Original PDF text"])

    document = import_pdf(
        tmp_path,
        pdf_environment,
        "tampered.pdf",
        original_content,
    )

    managed_source = pdf_environment["document_storage"].root / document.storage_key

    managed_source.write_bytes(build_pdf(["Changed PDF text"]))

    processed = pdf_environment["extraction_service"].process(document)

    assert processed.status == DocumentStatus.FAILED
    assert processed.error_code == "source_integrity_failed"

    assert pdf_environment["extraction_repository"].get(document.id) is None


def test_pending_pdf_extraction_is_recovered_idempotently(
    tmp_path: Path,
    pdf_environment,
) -> None:
    first = import_pdf(
        tmp_path,
        pdf_environment,
        "first.pdf",
        build_pdf(["First pending PDF"]),
    )

    second = import_pdf(
        tmp_path,
        pdf_environment,
        "second.pdf",
        build_pdf(["Second pending PDF"]),
    )

    processed = pdf_environment["extraction_service"].process_pending()

    assert len(processed) == 2
    assert all(document.status == DocumentStatus.READY for document in processed)

    assert pdf_environment["extraction_repository"].get(first.id) is not None
    assert pdf_environment["extraction_repository"].get(second.id) is not None

    # Ready documents with persisted extraction metadata are not reprocessed.
    assert pdf_environment["extraction_service"].process_pending() == ()


def test_pdf_extraction_migration_adds_page_count(
    pdf_environment,
) -> None:
    database = pdf_environment["database"]

    with database.connection() as connection:
        migration = connection.execute(
            """
            SELECT version, name
            FROM schema_migrations
            WHERE version = 5
            """
        ).fetchone()

        columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(document_extractions)").fetchall()
        }

    assert migration is not None
    assert migration["name"] == "pdf_extractions"
    assert "page_count" in columns


def test_pdf_migration_preserves_existing_text_extraction_metadata(
    tmp_path: Path,
) -> None:
    """An upgrade from schema version 4 must preserve existing extraction rows."""

    migrations_directory = tmp_path / "migrations"
    migrations_directory.mkdir()

    package_migrations = files("kosha_core.persistence.migrations")

    for version in range(1, 5):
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
        original_filename="legacy.txt",
        file_extension=".txt",
        media_type="text/plain",
        size_bytes=4,
        sha256="a" * 64,
        storage_key=f"objects/{document_id.hex[:2]}/{document_id}.blob",
        status=DocumentStatus.READY,
        created_at=timestamp,
        updated_at=timestamp,
        processed_at=timestamp,
    )

    DocumentRepository(database).create(document)

    legacy_content_key = f"extracted/{document_id}.txt"
    legacy_content_hash = hashlib.sha256(b"Legacy text").hexdigest()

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
                extracted_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(document_id),
                "plain_text",
                "1.0",
                "utf-8",
                legacy_content_key,
                legacy_content_hash,
                len("Legacy text"),
                len("Legacy text".split()),
                timestamp,
            ),
        )

    migration_filename = "0005_pdf_extractions.sql"

    (migrations_directory / migration_filename).write_bytes(
        package_migrations.joinpath(migration_filename).read_bytes()
    )

    database.initialize()

    extraction = DocumentExtractionRepository(database).get(document_id)

    assert extraction is not None
    assert extraction.document_id == document_id
    assert extraction.extractor_name == "plain_text"
    assert extraction.content_storage_key == legacy_content_key
    assert extraction.content_sha256 == legacy_content_hash
    assert extraction.character_count == len("Legacy text")
    assert extraction.word_count == len("Legacy text".split())
    assert extraction.page_count is None
