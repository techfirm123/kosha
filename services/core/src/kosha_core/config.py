"""Application configuration."""

from __future__ import annotations

import os
from dataclasses import dataclass
from math import isfinite
from pathlib import Path

DEFAULT_OLLAMA_BASE_URL = "http://127.0.0.1:11434"
DEFAULT_OLLAMA_TIMEOUT_SECONDS = 3.0
DEFAULT_OLLAMA_GENERATION_TIMEOUT_SECONDS = 600.0


@dataclass(frozen=True, slots=True)
class Settings:
    """Immutable application configuration."""

    app_name: str = "Kosha Core"
    environment: str = "development"
    session_token: str | None = None
    database_path: Path | None = None
    ollama_base_url: str = DEFAULT_OLLAMA_BASE_URL
    ollama_timeout_seconds: float = DEFAULT_OLLAMA_TIMEOUT_SECONDS
    ollama_generation_timeout_seconds: float = DEFAULT_OLLAMA_GENERATION_TIMEOUT_SECONDS

    @classmethod
    def from_environment(cls) -> Settings:
        """Build configuration from environment variables."""

        database_path_value = os.getenv("KOSHA_DATABASE_PATH")
        database_path = (
            Path(database_path_value).expanduser()
            if database_path_value and database_path_value.strip()
            else None
        )

        timeout_value = os.getenv(
            "KOSHA_OLLAMA_TIMEOUT_SECONDS",
            str(DEFAULT_OLLAMA_TIMEOUT_SECONDS),
        )

        try:
            ollama_timeout_seconds = float(timeout_value)
        except ValueError as error:
            raise ValueError("KOSHA_OLLAMA_TIMEOUT_SECONDS must be a valid number.") from error

        if not isfinite(ollama_timeout_seconds) or ollama_timeout_seconds <= 0:
            raise ValueError("KOSHA_OLLAMA_TIMEOUT_SECONDS must be greater than zero.")

        generation_timeout_value = os.getenv(
            "KOSHA_OLLAMA_GENERATION_TIMEOUT_SECONDS",
            str(DEFAULT_OLLAMA_GENERATION_TIMEOUT_SECONDS),
        )

        try:
            ollama_generation_timeout_seconds = float(generation_timeout_value)
        except ValueError as error:
            raise ValueError(
                "KOSHA_OLLAMA_GENERATION_TIMEOUT_SECONDS must be a valid number."
            ) from error

        if (
            not isfinite(ollama_generation_timeout_seconds)
            or ollama_generation_timeout_seconds <= 0
        ):
            raise ValueError("KOSHA_OLLAMA_GENERATION_TIMEOUT_SECONDS must be greater than zero.")

        return cls(
            app_name=os.getenv("KOSHA_APP_NAME", "Kosha Core"),
            environment=os.getenv("KOSHA_ENVIRONMENT", "development"),
            session_token=os.getenv("KOSHA_SESSION_TOKEN"),
            database_path=database_path,
            ollama_base_url=os.getenv(
                "KOSHA_OLLAMA_BASE_URL",
                DEFAULT_OLLAMA_BASE_URL,
            ).strip(),
            ollama_timeout_seconds=ollama_timeout_seconds,
            ollama_generation_timeout_seconds=(ollama_generation_timeout_seconds),
        )
