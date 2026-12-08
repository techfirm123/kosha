"""Application service for read-only repository inspection."""

import hashlib
from pathlib import Path
from threading import Event

from kosha_core.developer_intelligence.repository.classification import (
    ProjectClassifier,
)
from kosha_core.developer_intelligence.repository.models import (
    RepositoryDiagnostic,
    RepositoryProfile,
    ScanOptions,
)
from kosha_core.developer_intelligence.repository.safe_scanner import (
    SafeRepositoryScanner,
)


class RepositoryIntakeService:
    """Coordinate safe scanning and project classification."""

    def __init__(
        self,
        scanner: SafeRepositoryScanner | None = None,
        classifier: ProjectClassifier | None = None,
    ) -> None:
        self._scanner = scanner or SafeRepositoryScanner()
        self._classifier = classifier or ProjectClassifier()

    def inspect(
        self,
        repository_path: str | Path,
        options: ScanOptions | None = None,
        cancel_event: Event | None = None,
    ) -> RepositoryProfile:
        """Inspect a repository without modifying or executing its contents."""

        scan_options = options or ScanOptions()

        root, files, scan_diagnostics, statistics = self._scanner.scan(
            repository_path,
            scan_options,
            cancel_event,
        )

        repository_id = hashlib.sha256(str(root).encode()).hexdigest()[:24]

        projects, classification_diagnostics = self._classifier.classify(
            repository_id=repository_id,
            root_path=root,
            files=files,
            options=scan_options,
            cancel_event=cancel_event,
        )

        diagnostics = list(scan_diagnostics + classification_diagnostics)

        if cancel_event is not None and cancel_event.is_set():
            if not statistics.scan_cancelled:
                statistics = statistics.model_copy(update={"scan_cancelled": True})

            if not any(item.code == "scan_cancelled" for item in diagnostics):
                diagnostics.append(
                    RepositoryDiagnostic(
                        code="scan_cancelled",
                        message="Repository inspection was cancelled.",
                        severity="info",
                    )
                )

        return RepositoryProfile(
            repository_id=repository_id,
            root_path=str(root),
            projects=projects,
            files=files,
            diagnostics=tuple(diagnostics),
            statistics=statistics,
        )
