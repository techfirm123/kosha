"""HTTP integration tests for persistent conversation chat streaming."""

import json
from collections.abc import AsyncIterator, Iterator, Sequence
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from kosha_core.ai.providers.base import (
    AIProviderResponseError,
    AIProviderTimeoutError,
    AIProviderUnavailableError,
    ChatChunk,
    ChatMessage,
)
from kosha_core.config import Settings
from kosha_core.main import create_app


class FakeAIProvider:
    """Deterministic provider for Core chat orchestration tests."""

    name = "test-provider"

    def __init__(self) -> None:
        self.requests: list[tuple[str, tuple[ChatMessage, ...]]] = []
        self.failure: Exception | None = None
        self.fail_before_output = False
        self.omit_terminal = False

    async def stream_chat(
        self,
        model: str,
        messages: Sequence[ChatMessage],
    ) -> AsyncIterator[ChatChunk]:
        self.requests.append((model, tuple(messages)))

        if self.failure is not None and self.fail_before_output:
            raise self.failure

        yield ChatChunk(
            content="Hello ",
            model=model,
        )

        if self.failure is not None:
            raise self.failure

        yield ChatChunk(
            content="from Kosha.",
            model=model,
        )

        if not self.omit_terminal:
            yield ChatChunk(
                content="",
                done=True,
                model=model,
                done_reason="stop",
            )


@pytest.fixture
def client_and_provider(
    tmp_path: Path,
) -> Iterator[tuple[TestClient, FakeAIProvider]]:
    """Create an isolated Core database and replace its provider with a fake."""

    application = create_app(
        Settings(
            database_path=tmp_path / "database" / "kosha.sqlite3",
        )
    )

    provider = FakeAIProvider()

    with TestClient(application) as client:
        application.state.ai_provider = provider
        yield client, provider


def _events(response) -> list[dict[str, object]]:
    """Decode a complete NDJSON response into its event objects."""

    return [json.loads(line) for line in response.text.splitlines() if line.strip()]


def _create_conversation(client: TestClient) -> str:
    response = client.post("/conversations")

    assert response.status_code == 201

    return str(response.json()["id"])


def _send_message(
    client: TestClient,
    conversation_id: str,
    *,
    content: str = "Explain dependency injection.",
    model: str = "qwen3.5:9b",
):
    return client.post(
        f"/conversations/{conversation_id}/messages/stream",
        json={
            "content": content,
            "model": model,
        },
    )


def test_stream_turn_persists_user_and_assistant_messages(
    client_and_provider: tuple[TestClient, FakeAIProvider],
) -> None:
    """A successful stream persists both messages and emits ordered events."""

    client, provider = client_and_provider
    conversation_id = _create_conversation(client)

    response = _send_message(client, conversation_id)

    assert response.status_code == 200
    assert "application/x-ndjson" in response.headers["content-type"]

    events = _events(response)

    assert [event["type"] for event in events] == [
        "started",
        "delta",
        "delta",
        "completed",
    ]

    started = events[0]

    assert started["conversation_id"] == conversation_id
    assert started["user_message"]["role"] == "user"
    assert started["user_message"]["content"] == "Explain dependency injection."
    assert started["user_message"]["status"] == "completed"
    assert started["assistant_message"]["role"] == "assistant"
    assert started["assistant_message"]["status"] == "streaming"

    assert events[1]["content"] == "Hello "
    assert events[2]["content"] == "from Kosha."

    completed = events[3]

    assert completed["done_reason"] == "stop"
    assert completed["message"]["role"] == "assistant"
    assert completed["message"]["content"] == "Hello from Kosha."
    assert completed["message"]["status"] == "completed"
    assert completed["message"]["provider"] == "test-provider"
    assert completed["message"]["model"] == "qwen3.5:9b"

    assert len(provider.requests) == 1

    requested_model, requested_messages = provider.requests[0]

    assert requested_model == "qwen3.5:9b"
    assert requested_messages == (
        ChatMessage(
            role="user",
            content="Explain dependency injection.",
        ),
    )

    persisted = client.get(
        f"/conversations/{conversation_id}/messages",
    )

    assert persisted.status_code == 200

    messages = persisted.json()["items"]

    assert len(messages) == 2
    assert messages[0]["role"] == "user"
    assert messages[0]["status"] == "completed"
    assert messages[1]["role"] == "assistant"
    assert messages[1]["status"] == "completed"
    assert messages[1]["content"] == "Hello from Kosha."


def test_follow_up_turn_uses_completed_conversation_history(
    client_and_provider: tuple[TestClient, FakeAIProvider],
) -> None:
    """A subsequent turn includes the previous completed exchange."""

    client, provider = client_and_provider
    conversation_id = _create_conversation(client)

    first = _send_message(
        client,
        conversation_id,
        content="What is dependency injection?",
    )

    assert first.status_code == 200
    assert _events(first)[-1]["type"] == "completed"

    second = _send_message(
        client,
        conversation_id,
        content="Give me a Java example.",
    )

    assert second.status_code == 200
    assert _events(second)[-1]["type"] == "completed"

    assert len(provider.requests) == 2

    _, second_context = provider.requests[1]

    assert [(message.role.value, message.content) for message in second_context] == [
        ("user", "What is dependency injection?"),
        ("assistant", "Hello from Kosha."),
        ("user", "Give me a Java example."),
    ]


@pytest.mark.parametrize(
    ("failure", "expected_error_code"),
    [
        (
            AIProviderUnavailableError("Connection refused"),
            "provider_unavailable",
        ),
        (
            AIProviderTimeoutError("Generation timed out"),
            "provider_timeout",
        ),
        (
            AIProviderResponseError("Malformed response"),
            "provider_response_error",
        ),
        (
            RuntimeError("Internal provider detail"),
            "generation_failed",
        ),
    ],
)
def test_provider_failures_are_normalized_and_persisted(
    client_and_provider: tuple[TestClient, FakeAIProvider],
    failure: Exception,
    expected_error_code: str,
) -> None:
    """Provider failures produce safe error events and failed message records."""

    client, provider = client_and_provider
    conversation_id = _create_conversation(client)

    provider.failure = failure

    response = _send_message(client, conversation_id)

    assert response.status_code == 200

    events = _events(response)

    assert [event["type"] for event in events] == [
        "started",
        "delta",
        "error",
    ]

    error_event = events[-1]

    assert error_event["error"]["code"] == expected_error_code
    assert error_event["error"]["message"]
    assert "Internal provider detail" not in response.text

    failed_message = error_event["message"]

    assert failed_message["status"] == "failed"
    assert failed_message["error_code"] == expected_error_code
    assert failed_message["content"] == "Hello "
    assert failed_message["provider"] == "test-provider"
    assert failed_message["model"] == "qwen3.5:9b"

    persisted = client.get(
        f"/conversations/{conversation_id}/messages",
    )

    assert persisted.status_code == 200

    messages = persisted.json()["items"]

    assert len(messages) == 2
    assert messages[0]["role"] == "user"
    assert messages[1]["role"] == "assistant"
    assert messages[1]["status"] == "failed"
    assert messages[1]["error_code"] == expected_error_code
    assert messages[1]["content"] == "Hello "


def test_provider_failure_before_first_chunk_is_persisted(
    client_and_provider: tuple[TestClient, FakeAIProvider],
) -> None:
    """A provider failure before generation still closes the assistant message."""

    client, provider = client_and_provider
    conversation_id = _create_conversation(client)

    provider.failure = AIProviderUnavailableError("Connection refused")
    provider.fail_before_output = True

    response = _send_message(client, conversation_id)

    assert response.status_code == 200

    events = _events(response)

    assert [event["type"] for event in events] == [
        "started",
        "error",
    ]

    failed_message = events[-1]["message"]

    assert failed_message["status"] == "failed"
    assert failed_message["content"] == ""
    assert failed_message["error_code"] == "provider_unavailable"


def test_stream_without_terminal_marker_is_failed(
    client_and_provider: tuple[TestClient, FakeAIProvider],
) -> None:
    """A provider stream without a completion marker is not marked completed."""

    client, provider = client_and_provider
    conversation_id = _create_conversation(client)

    provider.omit_terminal = True

    response = _send_message(client, conversation_id)

    assert response.status_code == 200

    events = _events(response)

    assert events[-1]["type"] == "error"
    assert events[-1]["error"]["code"] == "provider_response_error"

    failed_message = events[-1]["message"]

    assert failed_message["status"] == "failed"
    assert failed_message["content"] == "Hello from Kosha."


def test_archived_conversation_rejects_new_chat_turn(
    client_and_provider: tuple[TestClient, FakeAIProvider],
) -> None:
    """Archived conversations cannot receive new user messages."""

    client, provider = client_and_provider
    conversation_id = _create_conversation(client)

    archived = client.post(
        f"/conversations/{conversation_id}/archive",
    )

    assert archived.status_code == 200

    response = _send_message(client, conversation_id)

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "conversation_archived"
    assert provider.requests == []

    messages = client.get(
        f"/conversations/{conversation_id}/messages",
    ).json()["items"]

    assert messages == []


def test_unknown_conversation_rejects_new_chat_turn(
    client_and_provider: tuple[TestClient, FakeAIProvider],
) -> None:
    """A missing conversation returns an HTTP 404 before streaming begins."""

    client, provider = client_and_provider

    response = _send_message(
        client,
        "00000000-0000-0000-0000-000000000000",
    )

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "conversation_not_found"
    assert provider.requests == []


@pytest.mark.parametrize(
    "payload",
    [
        {
            "content": "   ",
            "model": "qwen3.5:9b",
        },
        {
            "content": "Hello.",
            "model": "   ",
        },
        {
            "content": "Hello.",
        },
        {
            "content": "Hello.",
            "model": "qwen3.5:9b",
            "unexpected": True,
        },
    ],
)
def test_invalid_chat_request_is_rejected(
    client_and_provider: tuple[TestClient, FakeAIProvider],
    payload: dict[str, object],
) -> None:
    """Invalid, incomplete, or unknown request fields are rejected."""

    client, provider = client_and_provider
    conversation_id = _create_conversation(client)

    response = client.post(
        f"/conversations/{conversation_id}/messages/stream",
        json=payload,
    )

    assert response.status_code == 422
    assert provider.requests == []

    messages = client.get(
        f"/conversations/{conversation_id}/messages",
    ).json()["items"]

    assert messages == []


def test_model_name_is_trimmed_before_provider_invocation(
    client_and_provider: tuple[TestClient, FakeAIProvider],
) -> None:
    """Whitespace around a selected model name is normalized."""

    client, provider = client_and_provider
    conversation_id = _create_conversation(client)

    response = _send_message(
        client,
        conversation_id,
        model="  qwen3.5:9b  ",
    )

    assert response.status_code == 200
    assert provider.requests[0][0] == "qwen3.5:9b"
