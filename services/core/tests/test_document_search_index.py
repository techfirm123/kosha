"""Tests for the local FTS5 document search index."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from kosha_core.documents.import_service import DocumentImportService
from kosha_core.documents.search_index import DocumentSearchIndexService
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
from kosha_core.persistence.repositories.document_search_index import (
    DocumentSearchIndexRepository,
)
from kosha_core.persistence.repositories.documents import DocumentRepository


@pytest.fixture
def search_environment(tmp_path: Path):
    """Create isolated database, extraction and indexing services."""

    database = Database(tmp_path / "database" / "kosha.sqlite3")
    database.initialize()

    document_storage = DocumentStorage(tmp_path / "documents")
    text_storage = DocumentTextStorage(tmp_path / "documents")

    document_repository = DocumentRepository(database)
    extraction_repository = DocumentExtractionRepository(database)
    search_repository = DocumentSearchIndexRepository(database)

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

    search_service = DocumentSearchIndexService(
        documents=document_repository,
        extractions=extraction_repository,
        text_reader=extraction_service,
        search_index=search_repository,
    )

    return {
        "database": database,
        "document_storage": document_storage,
        "text_storage": text_storage,
        "document_repository": document_repository,
        "extraction_repository": extraction_repository,
        "search_repository": search_repository,
        "import_service": import_service,
        "extraction_service": extraction_service,
        "search_service": search_service,
    }


def import_and_extract(
    tmp_path: Path,
    environment,
    filename: str,
    content: str,
):
    """Import and extract a text document."""

    source_directory = tmp_path / "sources"
    source_directory.mkdir(parents=True, exist_ok=True)

    source = source_directory / filename
    source.write_text(content, encoding="utf-8")

    imported = environment["import_service"].import_file(source)

    return environment["extraction_service"].process(imported)


def matching_document_ids(
    environment,
    query: str,
) -> list[str]:
    """Return document IDs matching an FTS5 query."""

    with environment["database"].connection() as connection:
        rows = connection.execute(
            """
            SELECT entries.document_id
            FROM document_search_fts
            INNER JOIN document_search_entries AS entries
                ON entries.rowid = document_search_fts.rowid
            WHERE document_search_fts MATCH ?
            ORDER BY entries.document_id
            """,
            (query,),
        ).fetchall()

    return [str(row["document_id"]) for row in rows]


def test_indexes_extracted_text_and_filename(
    tmp_path: Path,
    search_environment,
) -> None:
    document = import_and_extract(
        tmp_path,
        search_environment,
        "helios-architecture.md",
        "The quasar subsystem coordinates local intelligence services.",
    )

    assert document.status.value == "ready"

    indexed = search_environment["search_service"].index_document(
        document.id,
    )

    assert indexed is True

    assert matching_document_ids(search_environment, "quasar") == [str(document.id)]

    # Original filenames are indexed as searchable content too.
    assert matching_document_ids(search_environment, "helios") == [str(document.id)]


def test_indexing_is_idempotent(
    tmp_path: Path,
    search_environment,
) -> None:
    document = import_and_extract(
        tmp_path,
        search_environment,
        "idempotent.txt",
        "The nebula engine supports local research.",
    )

    search_service = search_environment["search_service"]

    assert search_service.index_document(document.id) is True
    assert search_service.index_document(document.id) is False

    assert matching_document_ids(search_environment, "nebula") == [str(document.id)]


def test_reconciliation_indexes_missing_documents_and_skips_unchanged_ones(
    tmp_path: Path,
    search_environment,
) -> None:
    first = import_and_extract(
        tmp_path,
        search_environment,
        "first.txt",
        "The first document discusses astronomy.",
    )

    second = import_and_extract(
        tmp_path,
        search_environment,
        "second.txt",
        "The second document discusses mathematics.",
    )

    search_environment["search_service"].index_document(first.id)

    first_pass = search_environment["search_service"].reconcile()

    assert first_pass.documents_scanned == 2
    assert first_pass.indexed_documents == 1
    assert first_pass.unchanged_documents == 1
    assert first_pass.failed_documents == 0

    second_pass = search_environment["search_service"].reconcile()

    assert second_pass.documents_scanned == 2
    assert second_pass.indexed_documents == 0
    assert second_pass.unchanged_documents == 2
    assert second_pass.failed_documents == 0

    assert matching_document_ids(search_environment, "mathematics") == [str(second.id)]


def test_index_replacement_removes_old_terms(
    tmp_path: Path,
    search_environment,
) -> None:
    document = import_and_extract(
        tmp_path,
        search_environment,
        "replacement.txt",
        "The original document mentions volcanoes.",
    )

    repository = search_environment["search_repository"]

    old_text = "The original document mentions volcanoes."
    new_text = "The revised document discusses glaciers."

    repository.upsert(
        document_id=document.id,
        original_filename=document.original_filename,
        extracted_text=old_text,
        content_sha256=hashlib.sha256(old_text.encode("utf-8")).hexdigest(),
    )

    repository.upsert(
        document_id=document.id,
        original_filename=document.original_filename,
        extracted_text=new_text,
        content_sha256=hashlib.sha256(new_text.encode("utf-8")).hexdigest(),
    )

    assert matching_document_ids(search_environment, "volcanoes") == []
    assert matching_document_ids(search_environment, "glaciers") == [str(document.id)]


def test_contentless_index_does_not_store_original_column_values(
    tmp_path: Path,
    search_environment,
) -> None:
    document = import_and_extract(
        tmp_path,
        search_environment,
        "private-content.txt",
        "A private document containing the word starlight.",
    )

    search_environment["search_service"].index_document(document.id)

    state = search_environment["search_repository"].get_state(document.id)

    assert state is not None

    with search_environment["database"].connection() as connection:
        row = connection.execute(
            """
            SELECT original_filename, extracted_text
            FROM document_search_fts
            WHERE rowid = ?
            """,
            (state.rowid,),
        ).fetchone()

    # Contentless FTS5 retains the search index, not the original field values.
    assert row["original_filename"] is None
    assert row["extracted_text"] is None

    assert matching_document_ids(search_environment, "starlight") == [str(document.id)]


def test_tampered_extracted_text_is_not_indexed(
    tmp_path: Path,
    search_environment,
) -> None:
    document = import_and_extract(
        tmp_path,
        search_environment,
        "tampered.txt",
        "The original extracted content is trustworthy.",
    )

    extraction = search_environment["extraction_repository"].get(
        document.id,
    )

    assert extraction is not None

    extracted_path = search_environment["text_storage"].root / extraction.content_storage_key

    extracted_path.write_text(
        "Modified content with an incorrect checksum.",
        encoding="utf-8",
    )

    with pytest.raises(
        DocumentTextExtractionError,
        match="integrity check",
    ):
        search_environment["search_service"].index_document(
            document.id,
        )

    assert search_environment["search_repository"].get_state(document.id) is None


def test_document_deletion_cascades_to_search_index(
    tmp_path: Path,
    search_environment,
) -> None:
    document = import_and_extract(
        tmp_path,
        search_environment,
        "remove-me.txt",
        "This document contains the word aurora.",
    )

    search_environment["search_service"].index_document(document.id)

    assert matching_document_ids(search_environment, "aurora") == [str(document.id)]

    with search_environment["database"].transaction() as connection:
        connection.execute(
            "DELETE FROM documents WHERE id = ?",
            (str(document.id),),
        )

    assert matching_document_ids(search_environment, "aurora") == []
