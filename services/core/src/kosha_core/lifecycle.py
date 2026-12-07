"""Core application lifecycle metadata."""

from datetime import UTC, datetime

from kosha_core.persistence.repositories import AppMetadataRepository

FIRST_INITIALIZED_AT_KEY = "core.first_initialized_at"
LAST_STARTED_AT_KEY = "core.last_started_at"
LAST_STARTED_VERSION_KEY = "core.last_started_version"


def _utc_timestamp() -> str:
    """Return the current UTC timestamp in ISO 8601 format."""

    return datetime.now(UTC).isoformat()


def record_core_start(
    repository: AppMetadataRepository,
    version: str,
) -> None:
    """Persist the Core's first initialization and latest startup details.

    The first initialization timestamp is written only once. The latest
    startup timestamp and version are updated together in one transaction.
    """

    if not isinstance(version, str) or not version.strip():
        raise ValueError("Core version must be a non-empty string.")

    started_at = _utc_timestamp()

    repository.set_if_absent(
        FIRST_INITIALIZED_AT_KEY,
        started_at,
    )

    repository.upsert_many(
        {
            LAST_STARTED_AT_KEY: started_at,
            LAST_STARTED_VERSION_KEY: version,
        }
    )