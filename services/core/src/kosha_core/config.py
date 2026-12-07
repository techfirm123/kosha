"""Application configuration."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class Settings:
    """Immutable application configuration."""

    app_name: str = "Kosha Core"
    environment: str = "development"
    session_token: str | None = None
    database_path: Path | None = None

    @classmethod
    def from_environment(cls) -> Settings:
        """Build configuration from environment variables."""

        database_path_value = os.getenv("KOSHA_DATABASE_PATH")
        database_path = (
            Path(database_path_value).expanduser()
            if database_path_value and database_path_value.strip()
            else None
        )

        return cls(
            app_name=os.getenv("KOSHA_APP_NAME", "Kosha Core"),
            environment=os.getenv("KOSHA_ENVIRONMENT", "development"),
            session_token=os.getenv("KOSHA_SESSION_TOKEN"),
            database_path=database_path,
        )