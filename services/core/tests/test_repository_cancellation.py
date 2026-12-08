"""Tests for cooperative cancellation of repository intake."""

import asyncio
from pathlib import Path
from threading import Event
from types import SimpleNamespace

from kosha_core.api.routes.developer_intelligence import (
    InspectRepositoryRequest,
    inspect_repository,
)
from kosha_core.developer_intelligence.repository.service import (
    RepositoryIntakeService,
)


def write_java_files(repository: Path, count: int) -> None:
    """Create a deterministic set of Java source files."""

    repository.mkdir(parents=True, exist_ok=True)

    for index in range(count):
        (repository / f"Service{index:02d}.java").write_text(
            f"public class Service{index:02d} {{}}",
            encoding="utf-8",
        )


class CancelAfterChecks(Event):
    """Event that requests cancellation after a deterministic number of checks."""

    def __init__(self, cancel_on_check: int) -> None:
        super().__init__()
        self._cancel_on_check = cancel_on_check
        self._checks = 0

    def is_set(self) -> bool:
        self._checks += 1
        return super().is_set() or self._checks >= self._cancel_on_check


class DisconnectedRequest:
    """Minimal request stand-in that reports a disconnected HTTP client."""

    def __init__(self, service: RepositoryIntakeService) -> None:
        self.app = SimpleNamespace(state=SimpleNamespace(repository_intake=service))

    async def is_disconnected(self) -> bool:
        return True


def test_cancelled_before_scan_returns_empty_partial_inventory(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "cancel-before-start"
    write_java_files(repository, 3)

    cancel_event = Event()
    cancel_event.set()

    profile = RepositoryIntakeService().inspect(
        repository,
        cancel_event=cancel_event,
    )

    assert profile.statistics.scan_cancelled is True
    assert profile.statistics.scan_truncated is False
    assert profile.files == ()
    assert profile.projects == ()
    assert any(diagnostic.code == "scan_cancelled" for diagnostic in profile.diagnostics)


def test_cancellation_stops_directory_traversal_partway(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "cancel-during-scan"
    write_java_files(repository, 10)

    cancel_event = CancelAfterChecks(cancel_on_check=14)

    profile = RepositoryIntakeService().inspect(
        repository,
        cancel_event=cancel_event,
    )

    assert profile.statistics.scan_cancelled is True
    assert profile.statistics.scan_truncated is False
    assert 0 < profile.statistics.files_included < 10
    assert profile.statistics.files_included == len(profile.files)
    assert any(diagnostic.code == "scan_cancelled" for diagnostic in profile.diagnostics)


def test_cancellation_during_classification_is_reported(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "cancel-during-classification"
    write_java_files(repository, 1)

    cancel_event = CancelAfterChecks(cancel_on_check=6)

    profile = RepositoryIntakeService().inspect(
        repository,
        cancel_event=cancel_event,
    )

    assert profile.statistics.scan_cancelled is True
    assert any(diagnostic.code == "scan_cancelled" for diagnostic in profile.diagnostics)


def test_http_disconnect_signals_the_repository_worker(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "http-disconnect"
    write_java_files(repository, 10)

    service = RepositoryIntakeService()
    request = DisconnectedRequest(service)
    payload = InspectRepositoryRequest(repository_path=str(repository))

    profile = asyncio.run(inspect_repository(payload, request))

    assert profile.statistics.scan_cancelled is True
    assert profile.statistics.scan_truncated is False
    assert any(diagnostic.code == "scan_cancelled" for diagnostic in profile.diagnostics)
