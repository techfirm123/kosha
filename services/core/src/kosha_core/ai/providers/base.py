"""Provider-independent AI interfaces and data contracts."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol


class AIProviderError(RuntimeError):
    """Base exception for AI provider failures."""


class AIProviderUnavailableError(AIProviderError):
    """Raised when an AI provider cannot be reached."""


class AIProviderTimeoutError(AIProviderError):
    """Raised when an AI generation request exceeds its timeout."""


class AIProviderResponseError(AIProviderError):
    """Raised when an AI provider returns an invalid response."""


class ChatRole(StrEnum):
    """Provider-independent chat message roles."""

    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


@dataclass(frozen=True, slots=True)
class ChatMessage:
    """A single message supplied to a chat completion request."""

    role: ChatRole
    content: str


@dataclass(frozen=True, slots=True)
class ChatChunk:
    """A provider-independent piece of a streamed assistant response."""

    content: str
    done: bool = False
    model: str | None = None
    done_reason: str | None = None


@dataclass(frozen=True, slots=True)
class ModelInfo:
    """Normalized information about an installed AI model."""

    name: str
    size_bytes: int
    modified_at: str | None = None
    digest: str | None = None
    format: str | None = None
    family: str | None = None
    parameter_size: str | None = None
    quantization_level: str | None = None


class AIProvider(Protocol):
    """Contract implemented by every Kosha inference provider."""

    @property
    def name(self) -> str:
        """Return the stable provider identifier."""

    async def get_version(self) -> str:
        """Return the provider runtime version."""

    async def list_models(self) -> tuple[ModelInfo, ...]:
        """Return locally available models."""

    async def stream_chat(
        self,
        model: str,
        messages: Sequence[ChatMessage],
    ) -> AsyncIterator[ChatChunk]:
        """Stream a chat completion from the selected model."""

    async def aclose(self) -> None:
        """Release provider resources."""
