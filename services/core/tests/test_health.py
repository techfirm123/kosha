"""Tests for Kosha Core health endpoints."""


def test_liveness_endpoint(client):
    response = client.get("/health/live")

    assert response.status_code == 200
    assert response.json() == {
        "status": "alive",
        "service": "kosha-core",
    }


def test_readiness_endpoint(client):
    response = client.get("/health/ready")

    assert response.status_code == 200

    payload = response.json()

    assert payload["status"] == "ready"
    assert payload["service"] == "kosha-core"
    assert "timestamp" in payload


def test_api_documentation_is_available_in_development(client):
    response = client.get("/openapi.json")

    assert response.status_code == 200
    assert response.json()["info"]["title"] == "Kosha Core"