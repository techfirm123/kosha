"""Tests for document metadata persistence."""

from datetime import UTC, datetime, timedelta
from pathlib import PurePosixPath
from uuid import uuid4

import pytest
from pydantic import ValidationError

from kosha_core.documents.errors import (
    DocumentAlreadyExistsError,
)
from kosha_core.documents.models import (
    DocumentRecord,
    DocumentStatus,
)
from kosha_core.persistence.database import Database
from kosha_core.persistence.repositories.documents import DocumentRepository


@pytest.fixture
def database(tmp_path) -> Database:
    """Provide an initialized isolated Kosha database."""

    database = Database(tmp_path / "database" / "kosha.sqlite3")
    database.initialize()

    return database


@pytest.fixture
def repository(database: Database) -> DocumentRepository:
    """Provide the document metadata repository."""

    return DocumentRepository(database)


def make_document(
    *,
    filename: str = "architecture.pdf",
    sha256: str | None = None,
    created_at: datetime | None = None,
) -> DocumentRecord:
    """Build a valid document metadata record for tests."""

    document_id = uuid4()
    timestamp = created_at or datetime.now(UTC)

    return DocumentRecord(
        id=document_id,
        original_filename=filename,
        file_extension=PurePosixPath(filename).suffix.lower(),
        media_type="application/pdf",
        size_bytes=4096,
        sha256=sha256 or ("a" * 64),
        storage_key=(f"objects/{document_id.hex[:2]}/{document_id}.blob"),
        status=DocumentStatus.IMPORTED,
        error_code=None,
        created_at=timestamp.isoformat(),
        updated_at=timestamp.isoformat(),
        processed_at=None,
    )


def test_documents_migration_is_applied(database: Database) -> None:
    """The database initializes the document schema as migration 0003."""

    with database.connection() as connection:
        migration = connection.execute(
            """
            SELECT version, name
            FROM schema_migrations
            WHERE version = 3
            """
        ).fetchone()

        table = connection.execute(
            """
            SELECT name
            FROM sqlite_master
            WHERE type = 'table'
              AND name = 'documents'
            """
        ).fetchone()

        columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(documents)").fetchall()
        }

    assert migration is not None
    assert migration["name"] == "documents"
    assert table is not None

    assert {
        "id",
        "original_filename",
        "file_extension",
        "media_type",
        "size_bytes",
        "sha256",
        "storage_key",
        "status",
        "error_code",
        "created_at",
        "updated_at",
        "processed_at",
    }.issubset(columns)


def test_creates_and_retrieves_document(
    repository: DocumentRepository,
) -> None:
    document = make_document()

    created = repository.create(document)
    retrieved = repository.get(document.id)

    assert created == document
    assert retrieved == document


def test_lists_documents_with_pagination(
    repository: DocumentRepository,
) -> None:
    now = datetime.now(UTC)

    oldest = make_document(
        filename="oldest.pdf",
        sha256="1" * 64,
        created_at=now,
    )

    middle = make_document(
        filename="middle.docx",
        sha256="2" * 64,
        created_at=now + timedelta(minutes=1),
    )

    newest = make_document(
        filename="newest.md",
        sha256="3" * 64,
        created_at=now + timedelta(minutes=2),
    )

    repository.create(oldest)
    repository.create(middle)
    repository.create(newest)

    first_page, total = repository.list(limit=2, offset=0)
    second_page, second_total = repository.list(limit=2, offset=2)

    assert total == 3
    assert second_total == 3

    assert [item.id for item in first_page] == [
        newest.id,
        middle.id,
    ]

    assert [item.id for item in second_page] == [
        oldest.id,
    ]


def test_rejects_duplicate_document_content(
    repository: DocumentRepository,
) -> None:
    first = make_document(
        filename="first.pdf",
        sha256="b" * 64,
    )

    second = make_document(
        filename="second.pdf",
        sha256="b" * 64,
    )

    repository.create(first)

    with pytest.raises(DocumentAlreadyExistsError):
        repository.create(second)

    documents, total = repository.list()

    assert total == 1
    assert documents[0].id == first.id


def test_updates_document_processing_lifecycle(
    repository: DocumentRepository,
) -> None:
    document = make_document()
    repository.create(document)

    processing = repository.update_status(
        document.id,
        DocumentStatus.PROCESSING,
    )

    assert processing is not None
    assert processing.status == DocumentStatus.PROCESSING
    assert processing.processed_at is None

    ready = repository.update_status(
        document.id,
        DocumentStatus.READY,
    )

    assert ready is not None
    assert ready.status == DocumentStatus.READY
    assert ready.processed_at is not None
    assert ready.error_code is None


def test_failed_document_requires_error_code(
    repository: DocumentRepository,
) -> None:
    document = make_document()
    repository.create(document)

    with pytest.raises(ValueError, match="require an error code"):
        repository.update_status(
            document.id,
            DocumentStatus.FAILED,
        )

    failed = repository.update_status(
        document.id,
        DocumentStatus.FAILED,
        error_code="extraction_failed",
    )

    assert failed is not None
    assert failed.status == DocumentStatus.FAILED
    assert failed.error_code == "extraction_failed"
    assert failed.processed_at is not None


def test_returns_none_for_unknown_document(
    repository: DocumentRepository,
) -> None:
    assert repository.get(uuid4()) is None

    assert (
        repository.update_status(
            uuid4(),
            DocumentStatus.PROCESSING,
        )
        is None
    )


@pytest.mark.parametrize(
    "filename",
    [
        "",
        " ",
        ".",
        "..",
        "../secret.pdf",
        "/tmp/document.pdf",
        r"..\secret.pdf",
        r"C:\Users\Private\document.pdf",
    ],
)
def test_rejects_invalid_original_filenames(
    filename: str,
) -> None:
    with pytest.raises(ValidationError):
        make_document(filename=filename)


def test_rejects_invalid_storage_key() -> None:
    document_id = uuid4()

    with pytest.raises(ValidationError):
        DocumentRecord(
            id=document_id,
            original_filename="document.pdf",
            file_extension=".pdf",
            media_type="application/pdf",
            size_bytes=100,
            sha256="c" * 64,
            storage_key="../../document.blob",
            status=DocumentStatus.IMPORTED,
            created_at=datetime.now(UTC).isoformat(),
            updated_at=datetime.now(UTC).isoformat(),
        )


def test_rejects_storage_key_for_another_document() -> None:
    document_id = uuid4()
    other_id = uuid4()
    timestamp = datetime.now(UTC).isoformat()

    with pytest.raises(ValidationError):
        DocumentRecord(
            id=document_id,
            original_filename="document.pdf",
            file_extension=".pdf",
            media_type="application/pdf",
            size_bytes=100,
            sha256="d" * 64,
            storage_key=f"objects/{other_id.hex[:2]}/{other_id}.blob",
            status=DocumentStatus.IMPORTED,
            created_at=timestamp,
            updated_at=timestamp,
        )


@pytest.mark.parametrize(
    "limit,offset",
    [
        (0, 0),
        (201, 0),
        (50, -1),
    ],
)
def test_rejects_invalid_pagination(
    repository: DocumentRepository,
    limit: int,
    offset: int,
) -> None:
    with pytest.raises(ValueError):
        repository.list(limit=limit, offset=offset)


def test_processing_failure_cannot_be_created_without_timestamp() -> None:
    document_id = uuid4()
    timestamp = datetime.now(UTC).isoformat()

    with pytest.raises(ValidationError):
        DocumentRecord(
            id=document_id,
            original_filename="document.pdf",
            file_extension=".pdf",
            media_type="application/pdf",
            size_bytes=100,
            sha256="e" * 64,
            storage_key=f"objects/{document_id.hex[:2]}/{document_id}.blob",
            status=DocumentStatus.FAILED,
            error_code="extraction_failed",
            created_at=timestamp,
            updated_at=timestamp,
            processed_at=None,
        )
