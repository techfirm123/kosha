"""Tests for the application metadata repository."""

from pathlib import Path

import pytest

import kosha_core.persistence.repositories.app_metadata as app_metadata_module
from kosha_core.persistence.database import Database
from kosha_core.persistence.repositories import AppMetadataEntry, AppMetadataRepository


@pytest.fixture
def repository(tmp_path: Path) -> AppMetadataRepository:
    """Provide a repository backed by an isolated SQLite database."""

    database = Database(
        tmp_path / "database" / "kosha.sqlite3",
    )
    database.initialize()

    return AppMetadataRepository(database)


def test_get_returns_none_for_missing_key(
    repository: AppMetadataRepository,
) -> None:
    assert repository.get("application.name") is None


def test_upsert_creates_metadata_entry(
    repository: AppMetadataRepository,
) -> None:
    entry = repository.upsert(
        "application.name",
        "Kosha",
    )

    assert isinstance(entry, AppMetadataEntry)
    assert entry.key == "application.name"
    assert entry.value == "Kosha"
    assert entry.created_at
    assert entry.updated_at
    assert entry.created_at == entry.updated_at


def test_get_returns_previously_created_entry(
    repository: AppMetadataRepository,
) -> None:
    created = repository.upsert(
        "application.version",
        "0.1.0",
    )

    retrieved = repository.get("application.version")

    assert retrieved == created


def test_upsert_updates_existing_entry_and_preserves_created_at(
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
        app_metadata_module,
        "_utc_timestamp",
        lambda: next(timestamps),
    )

    original = repository.upsert(
        "application.name",
        "Kosha",
    )

    updated = repository.upsert(
        "application.name",
        "Kosha Intelligence",
    )

    assert updated.key == original.key
    assert updated.value == "Kosha Intelligence"
    assert updated.created_at == original.created_at
    assert updated.updated_at > original.updated_at


def test_set_if_absent_does_not_overwrite_existing_entry(
    repository: AppMetadataRepository,
) -> None:
    original = repository.set_if_absent(
        "core.first_initialized_at",
        "2026-12-07T10:00:00+00:00",
    )

    subsequent = repository.set_if_absent(
        "core.first_initialized_at",
        "2026-12-08T10:00:00+00:00",
    )

    assert subsequent == original
    assert subsequent.value == "2026-12-07T10:00:00+00:00"


def test_upsert_many_persists_entries_atomically(
    repository: AppMetadataRepository,
) -> None:
    entries = repository.upsert_many(
        {
            "core.last_started_at": "2026-12-07T10:00:00+00:00",
            "core.last_started_version": "0.1.0",
        }
    )

    assert len(entries) == 2
    assert entries[0].key == "core.last_started_at"
    assert entries[0].value == "2026-12-07T10:00:00+00:00"
    assert entries[1].key == "core.last_started_version"
    assert entries[1].value == "0.1.0"
    assert entries[0].updated_at == entries[1].updated_at


def test_upsert_many_returns_empty_list_for_empty_mapping(
    repository: AppMetadataRepository,
) -> None:
    assert repository.upsert_many({}) == []


def test_delete_removes_existing_entry(
    repository: AppMetadataRepository,
) -> None:
    repository.upsert(
        "application.name",
        "Kosha",
    )

    assert repository.delete("application.name") is True
    assert repository.get("application.name") is None


def test_delete_returns_false_for_missing_entry(
    repository: AppMetadataRepository,
) -> None:
    assert repository.delete("missing.key") is False


@pytest.mark.parametrize(
    "key",
    [
        "",
        " ",
        "\t",
        "\n",
        "   \t\n",
    ],
)
def test_get_rejects_empty_key(
    repository: AppMetadataRepository,
    key: str,
) -> None:
    with pytest.raises(ValueError, match="must be non-empty"):
        repository.get(key)


def test_upsert_rejects_empty_key(
    repository: AppMetadataRepository,
) -> None:
    with pytest.raises(ValueError, match="must be non-empty"):
        repository.upsert(" ", "value")


def test_delete_rejects_empty_key(
    repository: AppMetadataRepository,
) -> None:
    with pytest.raises(ValueError, match="must be non-empty"):
        repository.delete("")


def test_upsert_rejects_non_string_value(
    repository: AppMetadataRepository,
) -> None:
    with pytest.raises(TypeError, match="must be a string"):
        repository.upsert("application.name", None)  # type: ignore[arg-type]