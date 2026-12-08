"""Provider-independent AI interfaces and data contracts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


class AIProviderError(RuntimeError):
    """Base exception for AI provider failures."""


class AIProviderUnavailableError(AIProviderError):
    """Raised when an AI provider cannot be reached."""


class AIProviderResponseError(AIProviderError):
    """Raised when an AI provider returns an invalid response."""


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

    async def aclose(self) -> None:
        """Release provider resources."""