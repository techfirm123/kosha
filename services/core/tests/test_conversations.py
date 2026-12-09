"""HTTP integration tests for conversation endpoints."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from kosha_core.config import Settings
from kosha_core.main import create_app


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    application = create_app(
        Settings(
            database_path=tmp_path / "database" / "kosha.sqlite3",
        )
    )

    with TestClient(application) as test_client:
        yield test_client


def test_create_conversation_and_list(
    client: TestClient,
) -> None:
    response = client.post("/conversations")

    assert response.status_code == 201

    created = response.json()

    assert created["title"] == "New conversation"
    assert created["archived"] is False
    assert created["message_count"] == 0
    assert created["id"]

    listed = client.get("/conversations")

    assert listed.status_code == 200
    assert listed.json()["total"] == 1
    assert listed.json()["items"][0]["id"] == created["id"]


def test_create_conversation_with_title(
    client: TestClient,
) -> None:
    response = client.post(
        "/conversations",
        json={"title": "  Research workspace  "},
    )

    assert response.status_code == 201
    assert response.json()["title"] == "Research workspace"


def test_create_rejects_empty_title(
    client: TestClient,
) -> None:
    response = client.post(
        "/conversations",
        json={"title": "   "},
    )

    assert response.status_code == 422


def test_create_rejects_unknown_fields(
    client: TestClient,
) -> None:
    response = client.post(
        "/conversations",
        json={
            "title": "Valid title",
            "unexpected": True,
        },
    )

    assert response.status_code == 422


def test_rename_archive_restore_and_retrieve(
    client: TestClient,
) -> None:
    created = client.post("/conversations").json()
    conversation_id = created["id"]

    renamed = client.patch(
        f"/conversations/{conversation_id}/title",
        json={"title": "Updated workspace"},
    )

    assert renamed.status_code == 200
    assert renamed.json()["title"] == "Updated workspace"

    archived = client.post(
        f"/conversations/{conversation_id}/archive",
    )

    assert archived.status_code == 200
    assert archived.json()["archived"] is True

    default_list = client.get("/conversations")

    assert default_list.json()["total"] == 0

    archived_list = client.get(
        "/conversations",
        params={"include_archived": True},
    )

    assert archived_list.json()["total"] == 1

    restored = client.post(
        f"/conversations/{conversation_id}/restore",
    )

    assert restored.status_code == 200
    assert restored.json()["archived"] is False

    retrieved = client.get(
        f"/conversations/{conversation_id}",
    )

    assert retrieved.status_code == 200
    assert retrieved.json()["title"] == "Updated workspace"


def test_messages_endpoint_returns_empty_list_for_new_conversation(
    client: TestClient,
) -> None:
    created = client.post("/conversations").json()

    response = client.get(
        f"/conversations/{created['id']}/messages",
    )

    assert response.status_code == 200
    assert response.json() == {
        "items": [],
        "next_before_sequence": None,
    }


def test_delete_conversation(
    client: TestClient,
) -> None:
    created = client.post("/conversations").json()
    conversation_id = created["id"]

    deleted = client.delete(
        f"/conversations/{conversation_id}",
    )

    assert deleted.status_code == 204

    retrieved = client.get(
        f"/conversations/{conversation_id}",
    )

    assert retrieved.status_code == 404


def test_unknown_conversation_returns_not_found(
    client: TestClient,
) -> None:
    response = client.get(
        "/conversations/00000000-0000-0000-0000-000000000000",
    )

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "conversation_not_found"


def test_invalid_conversation_id_returns_validation_error(
    client: TestClient,
) -> None:
    response = client.get("/conversations/invalid-id")

    assert response.status_code == 422


def test_list_pagination(
    client: TestClient,
) -> None:
    for index in range(3):
        response = client.post(
            "/conversations",
            json={"title": f"Conversation {index + 1}"},
        )
        assert response.status_code == 201

    response = client.get(
        "/conversations",
        params={"limit": 2, "offset": 1},
    )

    assert response.status_code == 200
    assert response.json()["total"] == 3
    assert len(response.json()["items"]) == 2
    assert response.json()["limit"] == 2
    assert response.json()["offset"] == 1


def test_conversations_require_persistent_database() -> None:
    with TestClient(create_app(Settings())) as client:
        response = client.get("/conversations")

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "database_unavailable"


def test_conversations_require_desktop_session(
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
        unauthorized = client.get("/conversations")

        authorized = client.get(
            "/conversations",
            headers={"x-kosha-session": "kosha-test-secret"},
        )

    assert unauthorized.status_code == 401
    assert authorized.status_code == 200
