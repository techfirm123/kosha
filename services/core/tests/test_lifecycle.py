"""Tests for Core lifecycle metadata initialization."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import kosha_core.lifecycle as lifecycle_module
from kosha_core import __version__
from kosha_core.config import Settings
from kosha_core.lifecycle import record_core_start
from kosha_core.main import create_app
from kosha_core.persistence.database import Database
from kosha_core.persistence.repositories import AppMetadataRepository


@pytest.fixture
def repository(tmp_path: Path) -> AppMetadataRepository:
    """Provide a repository backed by an isolated SQLite database."""

    database = Database(
        tmp_path / "database" / "kosha.sqlite3",
    )
    database.initialize()

    return AppMetadataRepository(database)


def test_record_core_start_persists_lifecycle_metadata(
    repository: AppMetadataRepository,
) -> None:
    record_core_start(repository, "0.1.0")

    first_initialized = repository.get("core.first_initialized_at")
    last_started = repository.get("core.last_started_at")
    last_version = repository.get("core.last_started_version")

    assert first_initialized is not None
    assert last_started is not None
    assert last_version is not None

    assert first_initialized.value
    assert last_started.value
    assert last_version.value == "0.1.0"


def test_record_core_start_preserves_first_initialization_timestamp(
    repository: AppMetadataRepository,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    timestamps = iter(
        [
            "2026-12-07T10:00:00+00:00",
            "2026-12-07T10:01:00+00:00",
        ]
    )

    monkeypatch.setattr(
        lifecycle_module,
        "_utc_timestamp",
        lambda: next(timestamps),
    )

    record_core_start(repository, "0.1.0")
    record_core_start(repository, "0.2.0")

    first_initialized = repository.get("core.first_initialized_at")
    last_started = repository.get("core.last_started_at")
    last_version = repository.get("core.last_started_version")

    assert first_initialized is not None
    assert last_started is not None
    assert last_version is not None

    assert first_initialized.value == "2026-12-07T10:00:00+00:00"
    assert last_started.value == "2026-12-07T10:01:00+00:00"
    assert last_version.value == "0.2.0"


def test_record_core_start_rejects_empty_version(
    repository: AppMetadataRepository,
) -> None:
    with pytest.raises(ValueError, match="non-empty"):
        record_core_start(repository, " ")


def test_fastapi_startup_records_lifecycle_metadata(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "database" / "kosha.sqlite3"

    application = create_app(
        Settings(
            environment="desktop",
            session_token="kosha-test-secret",
            database_path=database_path,
        )
    )

    with TestClient(application) as client:
        database = application.state.database
        assert database is not None

        repository = AppMetadataRepository(database)

        first_initialized = repository.get("core.first_initialized_at")
        last_started = repository.get("core.last_started_at")
        last_version = repository.get("core.last_started_version")

        assert first_initialized is not None
        assert last_started is not None
        assert last_version is not None

        assert first_initialized.value
        assert last_started.value
        assert last_version.value == __version__

        response = client.get(
            "/health/ready",
            headers={"x-kosha-session": "kosha-test-secret"},
        )

        assert response.status_code == 200
        assert response.json()["status"] == "ready"