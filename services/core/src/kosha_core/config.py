"""Application configuration."""

import os
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Settings:
    """Immutable application configuration."""

    app_name: str = "Kosha Core"
    environment: str = "development"
    session_token: str | None = None

    @classmethod
    def from_environment(cls) -> Settings:
        """Build configuration from environment variables."""
        return cls(
            app_name=os.getenv("KOSHA_APP_NAME", "Kosha Core"),
            environment=os.getenv("KOSHA_ENVIRONMENT", "development"),
            session_token=os.getenv("KOSHA_SESSION_TOKEN"),
        )