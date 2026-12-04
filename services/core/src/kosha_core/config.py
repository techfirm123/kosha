"""Application configuration."""

import os
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Settings:
    """Immutable application configuration."""

    app_name: str
    environment: str
    api_prefix: str

    @classmethod
    def from_environment(cls) -> Settings:
        """Build configuration from environment variables."""
        return cls(
            app_name=os.getenv("KOSHA_APP_NAME", "Kosha Core"),
            environment=os.getenv("KOSHA_ENVIRONMENT", "development"),
            api_prefix="/api/v1",
        )


settings = Settings.from_environment()