"""Tests for the Ollama provider adapter."""

import json

import httpx2
import pytest

from kosha_core.ai.providers.base import (
    AIProviderResponseError,
    AIProviderTimeoutError,
    AIProviderUnavailableError,
    ChatChunk,
    ChatMessage,
    ChatRole,
)
from kosha_core.ai.providers.ollama import OllamaProvider


def streaming_response(*frames: dict[str, object]) -> httpx2.Response:
    """Build an Ollama-style newline-delimited JSON response."""

    content = "".join(json.dumps(frame) + "\n" for frame in frames)

    return httpx2.Response(
        200,
        content=content.encode("utf-8"),
    )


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


@pytest.mark.anyio
async def test_stream_chat_sends_history_and_normalizes_chunks() -> None:
    """Translate Ollama stream frames into provider-neutral chunks."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.method == "POST"
        assert request.url.path == "/api/chat"

        payload = json.loads(request.content)

        assert payload == {
            "model": "qwen3:14b",
            "messages": [
                {
                    "role": "system",
                    "content": "You are Kosha.",
                },
                {
                    "role": "user",
                    "content": "Explain dependency injection.",
                },
            ],
            "stream": True,
        }

        return streaming_response(
            {
                "model": "qwen3:14b",
                "message": {
                    "role": "assistant",
                    "content": "Dependency injection ",
                },
                "done": False,
            },
            {
                "model": "qwen3:14b",
                "message": {
                    "role": "assistant",
                    "content": "supplies dependencies.",
                },
                "done": False,
            },
            {
                "model": "qwen3:14b",
                "message": {
                    "role": "assistant",
                    "content": "",
                },
                "done": True,
                "done_reason": "stop",
            },
        )

    transport = httpx2.MockTransport(handler)

    async with httpx2.AsyncClient(transport=transport) as client:
        provider = OllamaProvider(client=client)

        chunks = [
            chunk
            async for chunk in provider.stream_chat(
                "qwen3:14b",
                (
                    ChatMessage(
                        role=ChatRole.SYSTEM,
                        content="You are Kosha.",
                    ),
                    ChatMessage(
                        role=ChatRole.USER,
                        content="Explain dependency injection.",
                    ),
                ),
            )
        ]

    assert chunks == [
        ChatChunk(
            content="Dependency injection ",
            done=False,
            model="qwen3:14b",
        ),
        ChatChunk(
            content="supplies dependencies.",
            done=False,
            model="qwen3:14b",
        ),
        ChatChunk(
            content="",
            done=True,
            model="qwen3:14b",
            done_reason="stop",
        ),
    ]


@pytest.mark.anyio
async def test_stream_chat_preserves_unicode_content() -> None:
    """Stream Unicode text without changing its content."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        return streaming_response(
            {
                "model": "gemma3:4b",
                "message": {
                    "role": "assistant",
                    "content": "ನಮಸ್ಕಾರ 🌱",
                },
                "done": False,
            },
            {
                "model": "gemma3:4b",
                "message": {
                    "role": "assistant",
                    "content": "",
                },
                "done": True,
            },
        )

    transport = httpx2.MockTransport(handler)

    async with httpx2.AsyncClient(transport=transport) as client:
        provider = OllamaProvider(client=client)

        chunks = [
            chunk
            async for chunk in provider.stream_chat(
                "gemma3:4b",
                (
                    ChatMessage(
                        role=ChatRole.USER,
                        content="Say hello.",
                    ),
                ),
            )
        ]

    assert chunks[0].content == "ನಮಸ್ಕಾರ 🌱"
    assert chunks[-1].done is True


@pytest.mark.anyio
async def test_stream_chat_rejects_invalid_json_frame() -> None:
    """Malformed stream frames are reported as provider response errors."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            content=b'{"message": invalid}\n',
        )

    transport = httpx2.MockTransport(handler)

    async with httpx2.AsyncClient(transport=transport) as client:
        provider = OllamaProvider(client=client)

        with pytest.raises(
            AIProviderResponseError,
            match="invalid chat stream frame",
        ):
            async for _ in provider.stream_chat(
                "gemma3:4b",
                (
                    ChatMessage(
                        role=ChatRole.USER,
                        content="Hello.",
                    ),
                ),
            ):
                pass


@pytest.mark.anyio
async def test_stream_chat_rejects_missing_terminal_frame() -> None:
    """A truncated stream must not be treated as a completed response."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        return streaming_response(
            {
                "model": "gemma3:4b",
                "message": {
                    "role": "assistant",
                    "content": "Partial answer.",
                },
                "done": False,
            },
        )

    transport = httpx2.MockTransport(handler)

    async with httpx2.AsyncClient(transport=transport) as client:
        provider = OllamaProvider(client=client)

        with pytest.raises(
            AIProviderResponseError,
            match="without a final response",
        ):
            async for _ in provider.stream_chat(
                "gemma3:4b",
                (
                    ChatMessage(
                        role=ChatRole.USER,
                        content="Hello.",
                    ),
                ),
            ):
                pass


@pytest.mark.anyio
async def test_stream_chat_maps_provider_error_frame() -> None:
    """An Ollama error frame must not be exposed as assistant content."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            content=b'{"error":"model not found"}\n',
        )

    transport = httpx2.MockTransport(handler)

    async with httpx2.AsyncClient(transport=transport) as client:
        provider = OllamaProvider(client=client)

        with pytest.raises(
            AIProviderResponseError,
            match="generation error",
        ):
            async for _ in provider.stream_chat(
                "missing:model",
                (
                    ChatMessage(
                        role=ChatRole.USER,
                        content="Hello.",
                    ),
                ),
            ):
                pass


@pytest.mark.anyio
async def test_stream_chat_maps_http_error() -> None:
    """An unsuccessful chat HTTP response is rejected."""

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
            async for _ in provider.stream_chat(
                "gemma3:4b",
                (
                    ChatMessage(
                        role=ChatRole.USER,
                        content="Hello.",
                    ),
                ),
            ):
                pass


@pytest.mark.anyio
async def test_stream_chat_maps_connection_failure() -> None:
    """A dropped generation connection maps to provider unavailable."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError(
            "Connection refused",
            request=request,
        )

    transport = httpx2.MockTransport(handler)

    async with httpx2.AsyncClient(transport=transport) as client:
        provider = OllamaProvider(client=client)

        with pytest.raises(AIProviderUnavailableError):
            async for _ in provider.stream_chat(
                "gemma3:4b",
                (
                    ChatMessage(
                        role=ChatRole.USER,
                        content="Hello.",
                    ),
                ),
            ):
                pass


@pytest.mark.anyio
async def test_stream_chat_maps_generation_timeout() -> None:
    """Generation timeouts have their own provider error."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout(
            "Generation timed out.",
            request=request,
        )

    transport = httpx2.MockTransport(handler)

    async with httpx2.AsyncClient(transport=transport) as client:
        provider = OllamaProvider(
            client=client,
            generation_timeout_seconds=30.0,
        )

        with pytest.raises(AIProviderTimeoutError):
            async for _ in provider.stream_chat(
                "gemma3:4b",
                (
                    ChatMessage(
                        role=ChatRole.USER,
                        content="Hello.",
                    ),
                ),
            ):
                pass


@pytest.mark.anyio
async def test_stream_chat_rejects_empty_history() -> None:
    """A chat request must contain at least one message."""

    async with httpx2.AsyncClient() as client:
        provider = OllamaProvider(client=client)

        with pytest.raises(ValueError, match="At least one chat message"):
            async for _ in provider.stream_chat("gemma3:4b", ()):
                pass


@pytest.mark.anyio
async def test_stream_chat_rejects_empty_model_name() -> None:
    """A chat request must identify a model."""

    async with httpx2.AsyncClient() as client:
        provider = OllamaProvider(client=client)

        with pytest.raises(ValueError, match="model name"):
            async for _ in provider.stream_chat(
                " ",
                (
                    ChatMessage(
                        role=ChatRole.USER,
                        content="Hello.",
                    ),
                ),
            ):
                pass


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


@pytest.mark.parametrize(
    "timeout",
    [
        0,
        -1,
        float("inf"),
        float("nan"),
    ],
)
def test_rejects_invalid_generation_timeout(timeout: float) -> None:
    """Generation timeout must be a finite positive value."""

    with pytest.raises(ValueError, match="generation timeout"):
        OllamaProvider(generation_timeout_seconds=timeout)
