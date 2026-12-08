"""Java syntax analyzer implementing Kosha's shared analyzer contract."""

import time
from threading import Event

from kosha_core.developer_intelligence.analyzers.java.parser import (
    JavaParser,
    JavaParseStatus,
)
from kosha_core.developer_intelligence.contracts.analysis_result import (
    AnalysisDiagnostic,
    AnalysisResult,
    AnalysisStatistics,
    AnalysisStatus,
    DiagnosticSeverity,
)
from kosha_core.developer_intelligence.contracts.analyzer import (
    AnalyzerDescriptor,
)
from kosha_core.developer_intelligence.repository.models import (
    FileCategory,
    RepositoryProfile,
    RepositoryProject,
)


class JavaSyntaxAnalyzer:
    """Analyze Java projects for syntax validity and source diagnostics."""

    def __init__(self, parser: JavaParser | None = None) -> None:
        self._parser = parser or JavaParser()

    @property
    def descriptor(self) -> AnalyzerDescriptor:
        """Return the Java analyzer's identity and initial capabilities."""

        return AnalyzerDescriptor(
            analyzer_id="java",
            version="0.1.0",
            languages=("java",),
            frameworks=("spring_boot",),
            capabilities=(
                "java_syntax_parsing",
                "syntax_error_diagnostics",
                "source_location_tracking",
            ),
        )

    def supports(self, project: RepositoryProject) -> bool:
        """Return whether the project contains Java source."""

        return "java" in project.languages

    def analyze(
        self,
        repository: RepositoryProfile,
        project: RepositoryProject,
        cancel_event: Event | None = None,
    ) -> AnalysisResult:
        """Parse Java files belonging to one project and aggregate diagnostics."""

        started_at = time.monotonic()

        if not self.supports(project):
            return AnalysisResult(
                project_id=project.project_id,
                analyzer_id=self.descriptor.analyzer_id,
                analyzer_version=self.descriptor.version,
                status=AnalysisStatus.UNSUPPORTED,
                diagnostics=(
                    AnalysisDiagnostic(
                        code="java.project_unsupported",
                        message="The selected project is not classified as Java.",
                        severity=DiagnosticSeverity.INFO,
                    ),
                ),
            )

        java_files = tuple(
            file
            for file in repository.files
            if file.category == FileCategory.SOURCE
            and file.extension.lower() == ".java"
            and self._belongs_to_project(
                file.relative_path,
                project.root_relative_path,
            )
        )

        if not java_files:
            return AnalysisResult(
                project_id=project.project_id,
                analyzer_id=self.descriptor.analyzer_id,
                analyzer_version=self.descriptor.version,
                status=AnalysisStatus.UNSUPPORTED,
                diagnostics=(
                    AnalysisDiagnostic(
                        code="java.no_source_files",
                        message="No Java source files were found in the selected project.",
                        severity=DiagnosticSeverity.INFO,
                    ),
                ),
            )

        diagnostics: list[AnalysisDiagnostic] = []
        files_analyzed = 0
        parse_errors = 0
        partial = False

        for source_file in java_files:
            if cancel_event is not None and cancel_event.is_set():
                partial = True
                diagnostics.append(
                    AnalysisDiagnostic(
                        code="java.analysis_cancelled",
                        message="Java project analysis was cancelled.",
                        severity=DiagnosticSeverity.WARNING,
                    )
                )
                break

            result = self._parser.parse_file(
                repository_root=repository.root_path,
                relative_path=source_file.relative_path,
                cancel_event=cancel_event,
            )

            diagnostics.extend(result.diagnostics)

            if result.status != JavaParseStatus.FAILED:
                files_analyzed += 1

            if result.status == JavaParseStatus.SYNTAX_ERRORS:
                parse_errors += result.syntax_error_count
                partial = True
            elif result.status in {
                JavaParseStatus.TIMED_OUT,
                JavaParseStatus.CANCELLED,
                JavaParseStatus.FAILED,
            }:
                partial = True

            if result.status == JavaParseStatus.CANCELLED:
                break

        if repository.statistics.scan_cancelled:
            partial = True
            diagnostics.append(
                AnalysisDiagnostic(
                    code="java.repository_scan_incomplete",
                    message=(
                        "Repository intake was cancelled; Java analysis may "
                        "not include every source file."
                    ),
                    severity=DiagnosticSeverity.WARNING,
                )
            )

        return AnalysisResult(
            project_id=project.project_id,
            analyzer_id=self.descriptor.analyzer_id,
            analyzer_version=self.descriptor.version,
            status=AnalysisStatus.PARTIAL if partial else AnalysisStatus.COMPLETE,
            diagnostics=tuple(diagnostics),
            statistics=AnalysisStatistics(
                files_analyzed=files_analyzed,
                symbols_discovered=0,
                relationships_discovered=0,
                parse_errors=parse_errors,
                elapsed_ms=(time.monotonic() - started_at) * 1000,
            ),
        )

    @staticmethod
    def _belongs_to_project(
        relative_path: str,
        project_root: str,
    ) -> bool:
        """Check whether a repository-relative file belongs to this project."""

        if project_root == ".":
            return True

        normalized_root = project_root.strip("/")

        return relative_path == normalized_root or relative_path.startswith(f"{normalized_root}/")
