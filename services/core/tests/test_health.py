"""Tests for Kosha Core health and session authentication."""

from pathlib import Path

from fastapi.testclient import TestClient

from kosha_core.config import Settings
from kosha_core.main import create_app


def create_test_client(
    environment: str = "development",
    session_token: str | None = None,
    database_path: Path | None = None,
) -> TestClient:
    """Create a client using explicitly controlled settings."""

    config = Settings(
        environment=environment,
        session_token=session_token,
        database_path=database_path,
    )

    return TestClient(create_app(config))


def test_liveness_endpoint():
    with create_test_client() as client:
        response = client.get("/health/live")

    assert response.status_code == 200
    assert response.json() == {
        "status": "alive",
        "service": "kosha-core",
    }


def test_readiness_endpoint():
    with create_test_client() as client:
        response = client.get("/health/ready")

    assert response.status_code == 200

    payload = response.json()

    assert payload["status"] == "ready"
    assert payload["service"] == "kosha-core"
    assert "timestamp" in payload


def test_api_documentation_is_available_in_development():
    with create_test_client() as client:
        response = client.get("/openapi.json")

    assert response.status_code == 200
    assert response.json()["info"]["title"] == "Kosha Core"


def test_desktop_session_rejects_missing_token(tmp_path: Path):
    database_path = tmp_path / "database" / "kosha.sqlite3"

    with create_test_client(
        environment="desktop",
        session_token="kosha-test-secret",
        database_path=database_path,
    ) as client:
        response = client.get("/health/ready")

    assert response.status_code == 401
    assert response.json()["error"] == "unauthorized"


def test_desktop_session_accepts_valid_token(tmp_path: Path):
    database_path = tmp_path / "database" / "kosha.sqlite3"

    with create_test_client(
        environment="desktop",
        session_token="kosha-test-secret",
        database_path=database_path,
    ) as client:
        response = client.get(
            "/health/ready",
            headers={"x-kosha-session": "kosha-test-secret"},
        )

    assert response.status_code == 200
    assert response.json()["status"] == "ready"


def test_desktop_session_requires_configured_token(tmp_path: Path):
    database_path = tmp_path / "database" / "kosha.sqlite3"

    with create_test_client(
        environment="desktop",
        session_token=None,
        database_path=database_path,
    ) as client:
        response = client.get("/health/ready")

    assert response.status_code == 503
    assert response.json()["error"] == "session_not_configured"


def test_readiness_returns_503_when_database_becomes_unavailable(
    tmp_path: Path,
):
    database_path = tmp_path / "database" / "kosha.sqlite3"

    with create_test_client(
        environment="desktop",
        session_token="kosha-test-secret",
        database_path=database_path,
    ) as client:
        # Simulate the database becoming unavailable after successful startup.
        database_path.unlink()

        response = client.get(
            "/health/ready",
            headers={"x-kosha-session": "kosha-test-secret"},
        )

    assert response.status_code == 503
    assert response.json()["status"] == "not_ready"
    assert response.json()["service"] == "kosha-core"
    assert response.json()["error"] == "database_unavailable"
    assert "timestamp" in response.json()
    assert str(database_path) not in response.text