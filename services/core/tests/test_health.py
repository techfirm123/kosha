"""Tests for Kosha Core health and session authentication."""

from fastapi.testclient import TestClient

from kosha_core.config import Settings
from kosha_core.main import create_app


def create_test_client(
    environment: str = "development",
    session_token: str | None = None,
) -> TestClient:
    """Create a client using explicitly controlled settings."""

    config = Settings(
        environment=environment,
        session_token=session_token,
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


def test_desktop_session_rejects_missing_token():
    with create_test_client(
        environment="desktop",
        session_token="kosha-test-secret",
    ) as client:
        response = client.get("/health/ready")

    assert response.status_code == 401
    assert response.json()["error"] == "unauthorized"


def test_desktop_session_accepts_valid_token():
    with create_test_client(
        environment="desktop",
        session_token="kosha-test-secret",
    ) as client:
        response = client.get(
            "/health/ready",
            headers={"x-kosha-session": "kosha-test-secret"},
        )

    assert response.status_code == 200
    assert response.json()["status"] == "ready"


def test_desktop_session_requires_configured_token():
    with create_test_client(
        environment="desktop",
        session_token=None,
    ) as client:
        response = client.get("/health/ready")

    assert response.status_code == 503
    assert response.json()["error"] == "session_not_configured"