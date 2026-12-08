"""Tests for the Ollama provider adapter."""

import httpx2
import pytest

from kosha_core.ai.providers.base import (
    AIProviderResponseError,
    AIProviderUnavailableError,
)
from kosha_core.ai.providers.ollama import OllamaProvider


@pytest.mark.anyio
async def test_get_version_returns_ollama_version() -> None:
    """Read the version from the Ollama API."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.method == "GET"
        assert request.url.path == "/api/version"

        return httpx2.Response(
            200,
            json={"version": "0.13.0"},
        )

    transport = httpx2.MockTransport(handler)

    async with httpx2.AsyncClient(transport=transport) as client:
        provider = OllamaProvider(client=client)
        assert await provider.get_version() == "0.13.0"


@pytest.mark.anyio
async def test_list_models_maps_ollama_response() -> None:
    """Normalize the installed-model response."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.method == "GET"
        assert request.url.path == "/api/tags"

        return httpx2.Response(
            200,
            json={
                "models": [
                    {
                        "name": "gemma3:4b",
                        "modified_at": "2026-12-07T10:00:00Z",
                        "size": 2_500_000_000,
                        "digest": "model-digest",
                        "details": {
                            "format": "gguf",
                            "family": "gemma3",
                            "parameter_size": "4B",
                            "quantization_level": "Q4_K_M",
                        },
                    }
                ]
            },
        )

    transport = httpx2.MockTransport(handler)

    async with httpx2.AsyncClient(transport=transport) as client:
        provider = OllamaProvider(client=client)
        models = await provider.list_models()

    assert len(models) == 1

    model = models[0]

    assert model.name == "gemma3:4b"
    assert model.size_bytes == 2_500_000_000
    assert model.digest == "model-digest"
    assert model.format == "gguf"
    assert model.family == "gemma3"
    assert model.parameter_size == "4B"
    assert model.quantization_level == "Q4_K_M"


@pytest.mark.anyio
async def test_list_models_supports_empty_model_list() -> None:
    """An installation without downloaded models is valid."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"models": []})

    transport = httpx2.MockTransport(handler)

    async with httpx2.AsyncClient(transport=transport) as client:
        provider = OllamaProvider(client=client)
        assert await provider.list_models() == ()


@pytest.mark.anyio
async def test_connection_failure_raises_provider_unavailable() -> None:
    """A stopped or unreachable Ollama process is an unavailable provider."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError(
            "Connection refused",
            request=request,
        )

    transport = httpx2.MockTransport(handler)

    async with httpx2.AsyncClient(transport=transport) as client:
        provider = OllamaProvider(client=client)

        with pytest.raises(AIProviderUnavailableError):
            await provider.get_version()


@pytest.mark.anyio
async def test_non_success_response_raises_provider_response_error() -> None:
    """An unsuccessful HTTP response is not treated as a valid runtime."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            500,
            json={"error": "internal error"},
        )

    transport = httpx2.MockTransport(handler)

    async with httpx2.AsyncClient(transport=transport) as client:
        provider = OllamaProvider(client=client)

        with pytest.raises(
            AIProviderResponseError,
            match="HTTP 500",
        ):
            await provider.get_version()


@pytest.mark.anyio
async def test_invalid_model_response_is_rejected() -> None:
    """Malformed model data must not leak into the Core API."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            json={"models": {}},
        )

    transport = httpx2.MockTransport(handler)

    async with httpx2.AsyncClient(transport=transport) as client:
        provider = OllamaProvider(client=client)

        with pytest.raises(
            AIProviderResponseError,
            match="invalid model list",
        ):
            await provider.list_models()


@pytest.mark.parametrize(
    "base_url",
    [
        "https://127.0.0.1:11434",
        "http://example.com:11434",
        "http://192.168.1.20:11434",
        "http://127.0.0.1:11434/api",
        "http://user:password@127.0.0.1:11434",
    ],
)
def test_rejects_non_local_or_invalid_endpoints(base_url: str) -> None:
    """The initial Ollama adapter must stay local-only."""

    with pytest.raises(ValueError):
        OllamaProvider(base_url=base_url)


@pytest.mark.parametrize(
    "base_url",
    [
        "http://127.0.0.1:11434",
        "http://localhost:11434",
        "http://[::1]:11434",
    ],
)
def test_accepts_loopback_endpoints(base_url: str) -> None:
    """Valid local endpoints are accepted."""

    assert OllamaProvider._validate_base_url(base_url) == base_url