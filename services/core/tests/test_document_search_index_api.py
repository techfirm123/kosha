"""Integration tests for document search indexing during import and startup."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient

from kosha_core.config import Settings
from kosha_core.documents.extraction_models import DocumentExtractionRecord
from kosha_core.documents.models import DocumentRecord, DocumentStatus
from kosha_core.documents.text_extraction import DocumentTextStorage
from kosha_core.main import create_app
from kosha_core.persistence.database import Database
from kosha_core.persistence.repositories.document_extractions import (
    DocumentExtractionRepository,
)
from kosha_core.persistence.repositories.documents import DocumentRepository


def matching_document_ids(database: Database, query: str) -> list[str]:
    with database.connection() as connection:
        rows = connection.execute(
            """
            SELECT entries.document_id
            FROM document_search_fts
            INNER JOIN document_search_entries AS entries
                ON entries.rowid = document_search_fts.rowid
            WHERE document_search_fts MATCH ?
            """,
            (query,),
        ).fetchall()

    return [str(row["document_id"]) for row in rows]


def test_new_text_upload_is_indexed_before_import_response(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "database" / "kosha.sqlite3"

    application = create_app(Settings(database_path=database_path))

    content = b"Kosha introduces local indexing for the celestial knowledge collection."

    with TestClient(application) as client:
        response = client.post(
            "/documents",
            params={"filename": "celestial-notes.txt"},
            content=content,
            headers={"content-type": "application/octet-stream"},
        )

        assert response.status_code == 201
        document = response.json()

        assert document["status"] == "ready"
        assert matching_document_ids(
            application.state.database,
            "celestial",
        ) == [document["id"]]


def test_startup_reconciliation_indexes_existing_extractions(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "database" / "kosha.sqlite3"

    database = Database(database_path)
    database.initialize()

    document_id = uuid4()
    timestamp = datetime.now(UTC).isoformat()

    content = "An existing document contains the special term archipelago."

    storage_root = database_path.parent.parent / "documents"
    text_storage = DocumentTextStorage(storage_root)

    content_storage_key = text_storage.store(
        document_id,
        content,
    )

    document = DocumentRecord(
        id=document_id,
        original_filename="legacy-knowledge.txt",
        file_extension=".txt",
        media_type="text/plain",
        size_bytes=1,
        sha256="a" * 64,
        storage_key=(f"objects/{document_id.hex[:2]}/{document_id}.blob"),
        status=DocumentStatus.IMPORTED,
        error_code=None,
        created_at=timestamp,
        updated_at=timestamp,
        processed_at=None,
    )

    DocumentRepository(database).create(document)

    extraction = DocumentExtractionRecord(
        document_id=document_id,
        extractor_name="plain_text",
        extractor_version="1.0",
        encoding="utf-8",
        content_storage_key=content_storage_key,
        content_sha256=hashlib.sha256(content.encode("utf-8")).hexdigest(),
        character_count=len(content),
        word_count=len(content.split()),
        extracted_at=timestamp,
    )

    DocumentExtractionRepository(database).complete(extraction)

    application = create_app(Settings(database_path=database_path))

    with TestClient(application):
        assert matching_document_ids(
            application.state.database,
            "archipelago",
        ) == [str(document_id)]
