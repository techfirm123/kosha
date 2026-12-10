"""Tests for the document import application service."""

from __future__ import annotations

from pathlib import Path

import pytest

from kosha_core.documents.errors import DocumentAlreadyExistsError
from kosha_core.documents.import_service import DocumentImportService
from kosha_core.documents.models import DocumentStatus
from kosha_core.documents.storage import DocumentStorage
from kosha_core.persistence.database import Database
from kosha_core.persistence.repositories.documents import DocumentRepository


@pytest.fixture
def database(tmp_path: Path) -> Database:
    """Create an isolated database with the current application migrations."""

    instance = Database(tmp_path / "database" / "kosha.sqlite3")
    instance.initialize()
    return instance


@pytest.fixture
def storage(tmp_path: Path) -> DocumentStorage:
    """Create an isolated managed document storage directory."""

    return DocumentStorage(tmp_path / "managed-documents")


@pytest.fixture
def repository(database: Database) -> DocumentRepository:
    return DocumentRepository(database)


@pytest.fixture
def import_service(
    repository: DocumentRepository,
    storage: DocumentStorage,
) -> DocumentImportService:
    return DocumentImportService(repository, storage)


def document_count(database: Database) -> int:
    with database.connection() as connection:
        row = connection.execute("SELECT COUNT(*) AS document_count FROM documents").fetchone()

    return int(row["document_count"])


def stored_objects(storage: DocumentStorage) -> list[Path]:
    return sorted((storage.root / "objects").rglob("*.blob"))


def test_import_file_persists_metadata_and_managed_content(
    tmp_path: Path,
    database: Database,
    storage: DocumentStorage,
    import_service: DocumentImportService,
) -> None:
    content = "Kosha local document import test.\n"
    source = tmp_path / "notes.txt"
    source.write_text(content, encoding="utf-8")

    record = import_service.import_file(source)

    managed_file = storage.root / record.storage_key

    assert record.original_filename == "notes.txt"
    assert record.file_extension == ".txt"
    assert record.media_type == "text/plain"
    assert record.size_bytes == len(content.encode("utf-8"))
    assert len(record.sha256) == 64
    assert record.status == DocumentStatus.IMPORTED
    assert record.error_code is None
    assert record.processed_at is None

    assert managed_file.read_text(encoding="utf-8") == content
    assert document_count(database) == 1
    assert len(stored_objects(storage)) == 1


def test_import_rejects_duplicate_content_and_removes_extra_copy(
    tmp_path: Path,
    database: Database,
    storage: DocumentStorage,
    import_service: DocumentImportService,
) -> None:
    content = b"Same document content"
    first_source = tmp_path / "first.txt"
    second_source = tmp_path / "renamed-copy.txt"

    first_source.write_bytes(content)
    second_source.write_bytes(content)

    first_record = import_service.import_file(first_source)

    with pytest.raises(DocumentAlreadyExistsError):
        import_service.import_file(second_source)

    assert document_count(database) == 1
    assert len(stored_objects(storage)) == 1
    assert (storage.root / first_record.storage_key).read_bytes() == content


def test_import_allows_different_content_with_same_filename(
    tmp_path: Path,
    database: Database,
    storage: DocumentStorage,
    import_service: DocumentImportService,
) -> None:
    first_directory = tmp_path / "first"
    second_directory = tmp_path / "second"
    first_directory.mkdir()
    second_directory.mkdir()

    first_source = first_directory / "notes.txt"
    second_source = second_directory / "notes.txt"

    first_source.write_text("First content", encoding="utf-8")
    second_source.write_text("Second content", encoding="utf-8")

    first_record = import_service.import_file(first_source)
    second_record = import_service.import_file(second_source)

    assert first_record.original_filename == second_record.original_filename
    assert first_record.sha256 != second_record.sha256
    assert first_record.id != second_record.id
    assert document_count(database) == 2
    assert len(stored_objects(storage)) == 2


def test_import_removes_managed_file_when_metadata_creation_fails(
    tmp_path: Path,
    database: Database,
    storage: DocumentStorage,
    repository: DocumentRepository,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "notes.txt"
    source.write_text("Content whose metadata will fail", encoding="utf-8")

    def fail_create(_record: object) -> None:
        raise RuntimeError("Simulated metadata persistence failure.")

    monkeypatch.setattr(repository, "create", fail_create)

    service = DocumentImportService(repository, storage)

    with pytest.raises(RuntimeError, match="Simulated metadata persistence failure"):
        service.import_file(source)

    assert document_count(database) == 0
    assert stored_objects(storage) == []


def test_import_removes_managed_file_when_duplicate_lookup_fails(
    tmp_path: Path,
    database: Database,
    storage: DocumentStorage,
    repository: DocumentRepository,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "notes.txt"
    source.write_text("Content whose lookup will fail", encoding="utf-8")

    def fail_lookup(_sha256: str) -> None:
        raise RuntimeError("Simulated duplicate lookup failure.")

    monkeypatch.setattr(repository, "find_by_sha256", fail_lookup)

    service = DocumentImportService(repository, storage)

    with pytest.raises(RuntimeError, match="Simulated duplicate lookup failure"):
        service.import_file(source)

    assert document_count(database) == 0
    assert stored_objects(storage) == []


def test_import_does_not_change_original_source_file(
    tmp_path: Path,
    import_service: DocumentImportService,
) -> None:
    content = b"Original user-owned source content"
    source = tmp_path / "original.txt"
    source.write_bytes(content)

    import_service.import_file(source)

    assert source.read_bytes() == content
