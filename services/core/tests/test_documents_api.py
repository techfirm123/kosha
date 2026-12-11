"""HTTP integration tests for document import and library endpoints."""

from collections.abc import Iterator
from pathlib import Path
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from kosha_core.config import Settings
from kosha_core.main import create_app


@pytest.fixture
def application(tmp_path: Path):
    """Create an application with isolated database and document storage."""

    return create_app(
        Settings(
            database_path=tmp_path / "database" / "kosha.sqlite3",
        )
    )


@pytest.fixture
def client(application) -> Iterator[TestClient]:
    with TestClient(application) as test_client:
        yield test_client


def upload(
    client: TestClient,
    filename: str,
    content: bytes,
):
    return client.post(
        "/documents",
        params={"filename": filename},
        content=content,
        headers={"content-type": "application/octet-stream"},
    )


def managed_objects(application) -> list[Path]:
    storage_root = application.state.document_storage.root
    objects_directory = storage_root / "objects"

    if not objects_directory.exists():
        return []

    return sorted(objects_directory.rglob("*.blob"))


def test_list_documents_returns_empty_library(
    client: TestClient,
) -> None:
    response = client.get("/documents")

    assert response.status_code == 200
    assert response.json() == {
        "items": [],
        "total": 0,
        "limit": 50,
        "offset": 0,
    }


def test_import_document_persists_metadata_content_and_extraction(
    application,
    client: TestClient,
) -> None:
    content = b"Kosha document API integration test."

    response = upload(
        client,
        "integration-notes.txt",
        content,
    )

    assert response.status_code == 201

    document = response.json()

    assert document["id"]
    assert document["original_filename"] == "integration-notes.txt"
    assert document["file_extension"] == ".txt"
    assert document["media_type"] == "text/plain"
    assert document["size_bytes"] == len(content)
    assert len(document["sha256"]) == 64
    assert document["status"] == "ready"
    assert document["error_code"] is None
    assert document["processed_at"] is not None

    managed_file = application.state.document_storage.root / document["storage_key"]

    assert managed_file.read_bytes() == content
    assert len(managed_objects(application)) == 1

    document_id = UUID(document["id"])

    extraction, extracted_text = application.state.document_text_extraction_service.get_text(
        document_id
    )

    assert extraction.document_id == document_id
    assert extraction.extractor_name == "plain_text"
    assert extracted_text == content.decode("utf-8")


def test_list_documents_returns_processed_text_document(
    client: TestClient,
) -> None:
    imported = upload(
        client,
        "notes.md",
        b"# Kosha notes",
    )

    assert imported.status_code == 201

    response = client.get("/documents")

    assert response.status_code == 200

    payload = response.json()

    assert payload["total"] == 1
    assert len(payload["items"]) == 1
    assert payload["items"][0]["id"] == imported.json()["id"]
    assert payload["items"][0]["original_filename"] == "notes.md"
    assert payload["items"][0]["status"] == "ready"


def test_list_documents_supports_pagination(
    client: TestClient,
) -> None:
    for index in range(3):
        response = upload(
            client,
            f"notes-{index}.txt",
            f"Document content {index}".encode(),
        )

        assert response.status_code == 201

    first_page = client.get(
        "/documents",
        params={"limit": 2, "offset": 0},
    )

    second_page = client.get(
        "/documents",
        params={"limit": 2, "offset": 2},
    )

    assert first_page.status_code == 200
    assert second_page.status_code == 200

    first_payload = first_page.json()
    second_payload = second_page.json()

    assert first_payload["total"] == 3
    assert second_payload["total"] == 3
    assert len(first_payload["items"]) == 2
    assert len(second_payload["items"]) == 1

    first_ids = {item["id"] for item in first_payload["items"]}
    second_ids = {item["id"] for item in second_payload["items"]}

    assert first_ids.isdisjoint(second_ids)


def test_import_rejects_duplicate_content(
    application,
    client: TestClient,
) -> None:
    content = b"Identical content from two sources."

    first = upload(
        client,
        "first.txt",
        content,
    )

    duplicate = upload(
        client,
        "second.txt",
        content,
    )

    assert first.status_code == 201
    assert first.json()["status"] == "ready"

    assert duplicate.status_code == 409
    assert duplicate.json()["detail"]["code"] == "document_already_exists"

    listed = client.get("/documents")

    assert listed.json()["total"] == 1
    assert len(managed_objects(application)) == 1


def test_import_rejects_unsupported_document_type(
    application,
    client: TestClient,
) -> None:
    response = upload(
        client,
        "program.exe",
        b"Not an approved document.",
    )

    assert response.status_code == 415
    assert response.json()["detail"]["code"] == "unsupported_document_type"
    assert len(managed_objects(application)) == 0


def test_import_rejects_empty_document(
    application,
    client: TestClient,
) -> None:
    response = upload(
        client,
        "empty.txt",
        b"",
    )

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "invalid_document_source"
    assert len(managed_objects(application)) == 0


def test_import_rejects_path_like_filename(
    client: TestClient,
) -> None:
    response = upload(
        client,
        "../outside.txt",
        b"Should never be imported.",
    )

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "invalid_document_filename"


def test_import_rejects_multipart_upload(
    client: TestClient,
) -> None:
    response = client.post(
        "/documents",
        params={"filename": "notes.txt"},
        files={"file": ("notes.txt", b"Document content", "text/plain")},
    )

    assert response.status_code == 415
    assert response.json()["detail"]["code"] == "unsupported_upload_encoding"


def test_import_rejects_oversized_upload(
    application,
    client: TestClient,
) -> None:
    application.state.document_storage.max_document_size_bytes = 4

    response = upload(
        client,
        "large.txt",
        b"12345",
    )

    assert response.status_code == 413
    assert response.json()["detail"]["code"] == "document_too_large"
    assert len(managed_objects(application)) == 0


def test_document_endpoints_require_persistent_database() -> None:
    with TestClient(create_app(Settings())) as client:
        listed = client.get("/documents")

        imported = client.post(
            "/documents",
            params={"filename": "notes.txt"},
            content=b"Document content",
            headers={"content-type": "application/octet-stream"},
        )

    assert listed.status_code == 503
    assert listed.json()["detail"]["code"] == "database_unavailable"

    assert imported.status_code == 503
    assert imported.json()["detail"]["code"] == "database_unavailable"


def test_document_endpoints_require_desktop_session(
    tmp_path: Path,
) -> None:
    application = create_app(
        Settings(
            environment="desktop",
            session_token="kosha-test-secret",
            database_path=tmp_path / "database" / "kosha.sqlite3",
        )
    )

    with TestClient(application) as client:
        unauthorized_list = client.get("/documents")

        unauthorized_import = client.post(
            "/documents",
            params={"filename": "notes.txt"},
            content=b"Document content",
            headers={"content-type": "application/octet-stream"},
        )

        authorized_list = client.get(
            "/documents",
            headers={"x-kosha-session": "kosha-test-secret"},
        )

        authorized_import = client.post(
            "/documents",
            params={"filename": "notes.txt"},
            content=b"Document content",
            headers={
                "content-type": "application/octet-stream",
                "x-kosha-session": "kosha-test-secret",
            },
        )

    assert unauthorized_list.status_code == 401
    assert unauthorized_import.status_code == 401

    assert authorized_list.status_code == 200
    assert authorized_import.status_code == 201
    assert authorized_import.json()["status"] == "ready"
