"""Ollama provider integration."""

from __future__ import annotations

import ipaddress
import json
from collections.abc import AsyncIterator, Sequence
from math import isfinite
from urllib.parse import urlsplit

import httpx2

from kosha_core.ai.providers.base import (
    AIProviderResponseError,
    AIProviderTimeoutError,
    AIProviderUnavailableError,
    ChatChunk,
    ChatMessage,
    ChatRole,
    ModelInfo,
)


class OllamaProvider:
    """Communicates with a locally running Ollama service."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:11434",
        timeout_seconds: float = 3.0,
        *,
        generation_timeout_seconds: float = 600.0,
        client: httpx2.AsyncClient | None = None,
    ) -> None:
        self._base_url = self._validate_base_url(base_url)

        if not isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("Ollama timeout must be greater than zero.")

        if not isfinite(generation_timeout_seconds) or generation_timeout_seconds <= 0:
            raise ValueError("Ollama generation timeout must be greater than zero.")

        self._timeout_seconds = timeout_seconds
        self._generation_timeout_seconds = generation_timeout_seconds

        self._owns_client = client is None

        self._client = client or httpx2.AsyncClient(
            timeout=timeout_seconds,
            trust_env=False,
            follow_redirects=False,
        )

    @property
    def name(self) -> str:
        """Return the stable provider identifier."""

        return "ollama"

    @staticmethod
    def _validate_base_url(base_url: str) -> str:
        """Allow only plain HTTP loopback endpoints."""

        if not isinstance(base_url, str) or not base_url.strip():
            raise ValueError("Ollama base URL must be configured.")

        candidate = base_url.strip()

        try:
            parsed = urlsplit(candidate)
            hostname = parsed.hostname
            port = parsed.port

        except ValueError as error:
            raise ValueError("Ollama base URL is invalid.") from error

        if parsed.scheme.lower() != "http":
            raise ValueError("Ollama must use a local HTTP endpoint.")

        if (
            hostname is None
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in ("", "/")
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("Ollama base URL is invalid.")

        if port == 0:
            raise ValueError("Ollama base URL port must be greater than zero.")

        if hostname.lower() != "localhost":
            try:
                address = ipaddress.ip_address(hostname)
            except ValueError as error:
                raise ValueError("Ollama endpoint must use a loopback address.") from error

            if not address.is_loopback:
                raise ValueError("Ollama endpoint must use a loopback address.")

        return candidate.rstrip("/")

    async def _get_json(self, path: str) -> dict[str, object]:
        """Make a bounded request and validate the returned JSON object."""

        try:
            response = await self._client.get(f"{self._base_url}{path}")

        except httpx2.RequestError as error:
            raise AIProviderUnavailableError("Ollama is not reachable.") from error

        if not response.is_success:
            raise AIProviderResponseError(f"Ollama returned HTTP {response.status_code}.")

        try:
            payload = response.json()
        except ValueError as error:
            raise AIProviderResponseError("Ollama returned invalid JSON.") from error

        if not isinstance(payload, dict):
            raise AIProviderResponseError("Ollama returned an unexpected response structure.")

        return payload

    async def get_version(self) -> str:
        """Retrieve the installed Ollama runtime version."""

        payload = await self._get_json("/api/version")
        version = payload.get("version")

        if not isinstance(version, str) or not version.strip():
            raise AIProviderResponseError("Ollama returned an invalid version response.")

        return version

    async def list_models(self) -> tuple[ModelInfo, ...]:
        """Discover locally installed Ollama models."""

        payload = await self._get_json("/api/tags")
        raw_models = payload.get("models")

        if not isinstance(raw_models, list):
            raise AIProviderResponseError("Ollama returned an invalid model list.")

        models: list[ModelInfo] = []

        for raw_model in raw_models:
            if not isinstance(raw_model, dict):
                raise AIProviderResponseError("Ollama returned an invalid model entry.")

            name = raw_model.get("name") or raw_model.get("model")

            if not isinstance(name, str) or not name.strip():
                raise AIProviderResponseError("Ollama returned a model without a valid name.")

            size_bytes = raw_model.get("size", 0)

            if isinstance(size_bytes, bool) or not isinstance(size_bytes, int) or size_bytes < 0:
                raise AIProviderResponseError("Ollama returned an invalid model size.")

            details = raw_model.get("details") or {}

            if not isinstance(details, dict):
                raise AIProviderResponseError("Ollama returned invalid model details.")

            models.append(
                ModelInfo(
                    name=name,
                    size_bytes=size_bytes,
                    modified_at=self._optional_string(
                        raw_model,
                        "modified_at",
                    ),
                    digest=self._optional_string(
                        raw_model,
                        "digest",
                    ),
                    format=self._optional_string(
                        details,
                        "format",
                    ),
                    family=self._optional_string(
                        details,
                        "family",
                    ),
                    parameter_size=self._optional_string(
                        details,
                        "parameter_size",
                    ),
                    quantization_level=self._optional_string(
                        details,
                        "quantization_level",
                    ),
                )
            )

        return tuple(models)

    async def stream_chat(
        self,
        model: str,
        messages: Sequence[ChatMessage],
    ) -> AsyncIterator[ChatChunk]:
        """Stream assistant content from Ollama's chat endpoint."""

        if not isinstance(model, str) or not model.strip():
            raise ValueError("A model name must be provided.")

        normalized_model = model.strip()

        if len(normalized_model) > 256:
            raise ValueError("Model name cannot exceed 256 characters.")

        normalized_messages = tuple(messages)

        if not normalized_messages:
            raise ValueError("At least one chat message must be provided.")

        request_messages: list[dict[str, str]] = []

        for message in normalized_messages:
            if not isinstance(message, ChatMessage):
                raise ValueError("All chat messages must use ChatMessage.")

            if not isinstance(message.role, ChatRole):
                raise ValueError("Chat message role is invalid.")

            if not isinstance(message.content, str) or not message.content.strip():
                raise ValueError("Chat message content must not be empty.")

            request_messages.append(
                {
                    "role": message.role.value,
                    "content": message.content,
                }
            )

        payload = {
            "model": normalized_model,
            "messages": request_messages,
            "stream": True,
        }

        timeout = httpx2.Timeout(
            connect=self._timeout_seconds,
            read=self._generation_timeout_seconds,
            write=self._timeout_seconds,
            pool=self._timeout_seconds,
        )

        try:
            async with self._client.stream(
                "POST",
                f"{self._base_url}/api/chat",
                json=payload,
                timeout=timeout,
            ) as response:
                if not response.is_success:
                    await response.aread()

                    raise AIProviderResponseError(
                        f"Ollama chat request returned HTTP {response.status_code}."
                    )

                received_terminal_chunk = False

                async for line in response.aiter_lines():
                    if not line.strip():
                        continue

                    chunk = self._parse_chat_frame(line)

                    yield chunk

                    if chunk.done:
                        received_terminal_chunk = True
                        break

                if not received_terminal_chunk:
                    raise AIProviderResponseError(
                        "Ollama chat stream ended without a final response."
                    )

        except httpx2.TimeoutException as error:
            raise AIProviderTimeoutError(
                "Ollama chat generation exceeded its configured timeout."
            ) from error

        except httpx2.RequestError as error:
            raise AIProviderUnavailableError(
                "Ollama chat generation was interrupted by a connection error."
            ) from error

    @staticmethod
    def _parse_chat_frame(line: str) -> ChatChunk:
        """Convert one Ollama NDJSON frame into a normalized chat chunk."""

        try:
            payload = json.loads(line)
        except json.JSONDecodeError as error:
            raise AIProviderResponseError(
                "Ollama returned an invalid chat stream frame."
            ) from error

        if not isinstance(payload, dict):
            raise AIProviderResponseError("Ollama returned an unexpected chat stream structure.")

        if "error" in payload:
            raise AIProviderResponseError("Ollama reported a chat generation error.")

        message = payload.get("message")

        if not isinstance(message, dict):
            raise AIProviderResponseError("Ollama returned a chat frame without a message.")

        role = message.get("role")

        if role is not None and role != ChatRole.ASSISTANT.value:
            raise AIProviderResponseError("Ollama returned an unexpected chat message role.")

        content = message.get("content")

        if not isinstance(content, str):
            raise AIProviderResponseError("Ollama returned invalid chat message content.")

        done = payload.get("done")

        if not isinstance(done, bool):
            raise AIProviderResponseError("Ollama returned an invalid chat completion state.")

        model = payload.get("model")

        if model is not None and (not isinstance(model, str) or not model.strip()):
            raise AIProviderResponseError("Ollama returned an invalid chat model name.")

        done_reason = payload.get("done_reason")

        if done_reason is not None and not isinstance(done_reason, str):
            raise AIProviderResponseError("Ollama returned an invalid completion reason.")

        return ChatChunk(
            content=content,
            done=done,
            model=model,
            done_reason=done_reason,
        )

    @staticmethod
    def _optional_string(
        source: dict[str, object],
        key: str,
    ) -> str | None:
        """Read an optional string field from a provider response."""

        value = source.get(key)

        if value is None:
            return None

        if not isinstance(value, str):
            raise AIProviderResponseError(f"Ollama returned an invalid {key} field.")

        return value

    async def aclose(self) -> None:
        """Close the HTTP client when this provider owns it."""

        if self._owns_client:
            await self._client.aclose()
