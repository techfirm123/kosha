"""Ollama provider integration."""

from __future__ import annotations

import ipaddress
from math import isfinite
from urllib.parse import urlsplit

import httpx2

from kosha_core.ai.providers.base import (
    AIProviderResponseError,
    AIProviderUnavailableError,
    ModelInfo,
)


class OllamaProvider:
    """Communicates with a locally running Ollama service."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:11434",
        timeout_seconds: float = 3.0,
        *,
        client: httpx2.AsyncClient | None = None,
    ) -> None:
        self._base_url = self._validate_base_url(base_url)

        if not isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("Ollama timeout must be greater than zero.")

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
                raise ValueError(
                    "Ollama endpoint must use a loopback address."
                ) from error

            if not address.is_loopback:
                raise ValueError(
                    "Ollama endpoint must use a loopback address."
                )

        return candidate.rstrip("/")

    async def _get_json(self, path: str) -> dict[str, object]:
        """Make a bounded request and validate the returned JSON object."""

        try:
            response = await self._client.get(
                f"{self._base_url}{path}"
            )

        except httpx2.RequestError as error:
            raise AIProviderUnavailableError(
                "Ollama is not reachable."
            ) from error

        if not response.is_success:
            raise AIProviderResponseError(
                f"Ollama returned HTTP {response.status_code}."
            )

        try:
            payload = response.json()
        except ValueError as error:
            raise AIProviderResponseError(
                "Ollama returned invalid JSON."
            ) from error

        if not isinstance(payload, dict):
            raise AIProviderResponseError(
                "Ollama returned an unexpected response structure."
            )

        return payload

    async def get_version(self) -> str:
        """Retrieve the installed Ollama runtime version."""

        payload = await self._get_json("/api/version")
        version = payload.get("version")

        if not isinstance(version, str) or not version.strip():
            raise AIProviderResponseError(
                "Ollama returned an invalid version response."
            )

        return version

    async def list_models(self) -> tuple[ModelInfo, ...]:
        """Discover locally installed Ollama models."""

        payload = await self._get_json("/api/tags")
        raw_models = payload.get("models")

        if not isinstance(raw_models, list):
            raise AIProviderResponseError(
                "Ollama returned an invalid model list."
            )

        models: list[ModelInfo] = []

        for raw_model in raw_models:
            if not isinstance(raw_model, dict):
                raise AIProviderResponseError(
                    "Ollama returned an invalid model entry."
                )

            name = raw_model.get("name") or raw_model.get("model")

            if not isinstance(name, str) or not name.strip():
                raise AIProviderResponseError(
                    "Ollama returned a model without a valid name."
                )

            size_bytes = raw_model.get("size", 0)

            if (
                isinstance(size_bytes, bool)
                or not isinstance(size_bytes, int)
                or size_bytes < 0
            ):
                raise AIProviderResponseError(
                    "Ollama returned an invalid model size."
                )

            details = raw_model.get("details") or {}

            if not isinstance(details, dict):
                raise AIProviderResponseError(
                    "Ollama returned invalid model details."
                )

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
            raise AIProviderResponseError(
                f"Ollama returned an invalid {key} field."
            )

        return value

    async def aclose(self) -> None:
        """Close the HTTP client when this provider owns it."""

        if self._owns_client:
            await self._client.aclose()