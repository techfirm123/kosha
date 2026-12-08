"""Tests for AI runtime and model discovery endpoints."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from kosha_core.ai.providers.base import (
    AIProviderResponseError,
    AIProviderUnavailableError,
    ModelInfo,
)
from kosha_core.ai.providers.ollama import OllamaProvider
from kosha_core.config import Settings
from kosha_core.main import create_app

UNAVAILABLE_MESSAGE = (
    "Ollama was not detected or is not running. "
    "Install or start Ollama, then retry."
)


def test_runtime_reports_available_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def get_version(self: OllamaProvider) -> str:
        return "0.13.0"

    monkeypatch.setattr(OllamaProvider, "get_version", get_version)

    with TestClient(create_app(Settings())) as client:
        response = client.get("/ai/runtime")

    assert response.status_code == 200
    assert response.json() == {
        "provider": "ollama",
        "state": "available",
        "version": "0.13.0",
        "error": None,
    }


def test_runtime_reports_unavailable_without_blocking_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def get_version(self: OllamaProvider) -> str:
        raise AIProviderUnavailableError("Connection refused.")

    monkeypatch.setattr(OllamaProvider, "get_version", get_version)

    with TestClient(create_app(Settings())) as client:
        response = client.get("/ai/runtime")

    assert response.status_code == 200
    assert response.json() == {
        "provider": "ollama",
        "state": "unavailable",
        "version": None,
        "error": {
            "code": "provider_unavailable",
            "message": UNAVAILABLE_MESSAGE,
        },
    }


def test_runtime_handles_invalid_provider_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def get_version(self: OllamaProvider) -> str:
        raise AIProviderResponseError("Invalid response.")

    monkeypatch.setattr(OllamaProvider, "get_version", get_version)

    with TestClient(create_app(Settings())) as client:
        response = client.get("/ai/runtime")

    assert response.status_code == 200
    assert response.json()["state"] == "unavailable"
    assert response.json()["error"]["code"] == "provider_error"


def test_models_endpoint_returns_installed_models(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def list_models(
        self: OllamaProvider,
    ) -> tuple[ModelInfo, ...]:
        return (
            ModelInfo(
                name="gemma3:4b",
                size_bytes=2_500_000_000,
                digest="model-digest",
                format="gguf",
                family="gemma3",
                parameter_size="4B",
                quantization_level="Q4_K_M",
            ),
        )

    monkeypatch.setattr(OllamaProvider, "list_models", list_models)

    with TestClient(create_app(Settings())) as client:
        response = client.get("/ai/models")

    assert response.status_code == 200

    payload = response.json()

    assert payload["provider"] == "ollama"
    assert payload["error"] is None
    assert len(payload["models"]) == 1
    assert payload["models"][0]["name"] == "gemma3:4b"
    assert payload["models"][0]["size_bytes"] == 2_500_000_000
    assert payload["models"][0]["family"] == "gemma3"


def test_models_endpoint_returns_empty_list_when_no_models_are_installed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def list_models(
        self: OllamaProvider,
    ) -> tuple[ModelInfo, ...]:
        return ()

    monkeypatch.setattr(OllamaProvider, "list_models", list_models)

    with TestClient(create_app(Settings())) as client:
        response = client.get("/ai/models")

    assert response.status_code == 200
    assert response.json() == {
        "provider": "ollama",
        "models": [],
        "error": None,
    }


def test_models_endpoint_reports_unavailable_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def list_models(
        self: OllamaProvider,
    ) -> tuple[ModelInfo, ...]:
        raise AIProviderUnavailableError("Connection refused.")

    monkeypatch.setattr(OllamaProvider, "list_models", list_models)

    with TestClient(create_app(Settings())) as client:
        response = client.get("/ai/models")

    assert response.status_code == 503

    payload = response.json()

    assert payload["provider"] == "ollama"
    assert payload["models"] == []
    assert payload["error"] == {
        "code": "provider_unavailable",
        "message": UNAVAILABLE_MESSAGE,
    }


def test_ai_runtime_requires_desktop_session(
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
        response = client.get("/ai/runtime")

    assert response.status_code == 401
    assert response.json()["error"] == "unauthorized"