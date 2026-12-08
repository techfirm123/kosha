"""Integration tests for Tree-sitter Java parsing and syntax diagnostics."""

from pathlib import Path
from threading import Event

import pytest

from kosha_core.developer_intelligence.analyzers.java.analyzer import (
    JavaSyntaxAnalyzer,
)
from kosha_core.developer_intelligence.analyzers.java.parser import (
    JavaParser,
    JavaParseStatus,
)
from kosha_core.developer_intelligence.contracts.analysis_result import (
    AnalysisStatus,
)
from kosha_core.developer_intelligence.repository.service import (
    RepositoryIntakeService,
)

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "java"


def create_large_java_source() -> bytes:
    """Build valid Java source large enough to exercise parser progress."""

    declarations = b"    int value;\n" * 80_000
    return b"class LargeCancellationFixture {\n" + declarations + b"}\n"


class CancelOnSecondCheck(Event):
    """Remain clear for the pre-parse check, then cancel from progress callback."""

    def __init__(self) -> None:
        super().__init__()
        self.check_count = 0

    def is_set(self) -> bool:
        self.check_count += 1
        return self.check_count >= 2


class DeterministicClock:
    """Return controlled times for testing an active parser deadline."""

    def __init__(self) -> None:
        self._values = iter((100.0, 100.0, 102.0))
        self._last_value = 102.0

    def __call__(self) -> float:
        try:
            self._last_value = next(self._values)
        except StopIteration:
            pass

        return self._last_value


def test_parses_valid_java_fixture() -> None:
    parser = JavaParser()
    fixture = FIXTURE_ROOT / "valid" / "ValidJavaFixture.java"

    result = parser.parse_file(
        repository_root=FIXTURE_ROOT,
        relative_path="valid/ValidJavaFixture.java",
    )

    assert result.status == JavaParseStatus.CLEAN
    assert result.tree is not None
    assert result.tree.root_node.type == "program"
    assert result.tree.root_node.has_error is False
    assert result.diagnostics == ()
    assert result.syntax_error_count == 0
    assert result.elapsed_ms >= 0
    assert fixture.is_file()


def test_reports_real_java_syntax_errors() -> None:
    parser = JavaParser()

    result = parser.parse_file(
        repository_root=FIXTURE_ROOT,
        relative_path="invalid/SyntaxErrorFixture.java",
    )

    assert result.status == JavaParseStatus.SYNTAX_ERRORS
    assert result.tree is not None
    assert result.tree.root_node.has_error is True
    assert result.syntax_error_count > 0
    assert result.diagnostics

    for diagnostic in result.diagnostics:
        assert diagnostic.code in {
            "java.syntax_error",
            "java.missing_token",
            "java.diagnostics_truncated",
        }

        if diagnostic.source_location is not None:
            assert diagnostic.source_location.relative_path == "invalid/SyntaxErrorFixture.java"
            assert diagnostic.source_location.start_line >= 1
            assert diagnostic.source_location.end_line >= (diagnostic.source_location.start_line)


def test_preserves_unicode_source_offsets_and_columns() -> None:
    parser = JavaParser()
    relative_path = "unicode/UnicodeSyntaxErrorFixture.java"
    fixture = FIXTURE_ROOT / relative_path
    source = fixture.read_bytes()

    result = parser.parse_source(
        source=source,
        relative_path=relative_path,
    )

    assert result.status == JavaParseStatus.SYNTAX_ERRORS

    located_diagnostics = [
        diagnostic
        for diagnostic in result.diagnostics
        if diagnostic.source_location is not None
        and diagnostic.source_location.start_byte_offset is not None
    ]

    assert located_diagnostics

    for diagnostic in located_diagnostics:
        location = diagnostic.source_location

        assert location is not None
        assert 0 <= location.start_byte_offset <= len(source)
        assert 0 <= location.end_byte_offset <= len(source)
        assert location.end_byte_offset >= location.start_byte_offset

        line_start = (
            source.rfind(
                b"\n",
                0,
                location.start_byte_offset,
            )
            + 1
        )

        prefix = source[line_start : location.start_byte_offset].decode("utf-8")

        assert location.start_column == len(prefix) + 1


def test_rejects_invalid_utf8_source() -> None:
    parser = JavaParser()
    relative_path = "invalid/InvalidEncoding.java"

    result = parser.parse_source(
        source=b"class Invalid { \xff }",
        relative_path=relative_path,
    )

    assert result.status == JavaParseStatus.FAILED
    assert result.tree is None
    assert result.diagnostics[0].code == "java.invalid_encoding"
    assert result.diagnostics[0].source_location is not None
    assert result.diagnostics[0].source_location.relative_path == relative_path


def test_cancellation_before_parsing_is_reported() -> None:
    parser = JavaParser()
    cancel_event = Event()
    cancel_event.set()

    result = parser.parse_source(
        source=b"class Cancelled {}",
        relative_path="Cancelled.java",
        cancel_event=cancel_event,
    )

    assert result.status == JavaParseStatus.CANCELLED
    assert result.tree is None
    assert result.diagnostics[0].code == "java.parse_cancelled"
    assert result.progress_callback_calls == 0


def test_active_cancellation_stops_tree_sitter_parsing() -> None:
    parser = JavaParser(
        timeout_seconds=10.0,
        max_file_bytes=3_000_000,
    )
    cancel_event = CancelOnSecondCheck()
    source = create_large_java_source()

    result = parser.parse_source(
        source=source,
        relative_path="LargeCancellationFixture.java",
        cancel_event=cancel_event,
    )

    assert result.status == JavaParseStatus.CANCELLED
    assert result.tree is None
    assert result.diagnostics[0].code == "java.parse_cancelled"
    assert result.progress_callback_calls >= 1
    assert cancel_event.check_count >= 2


def test_parser_timeout_is_enforced_during_parsing() -> None:
    clock = DeterministicClock()
    parser = JavaParser(
        timeout_seconds=1.0,
        max_file_bytes=3_000_000,
        clock=clock,
    )

    result = parser.parse_source(
        source=create_large_java_source(),
        relative_path="TimedOut.java",
    )

    assert result.status == JavaParseStatus.TIMED_OUT
    assert result.tree is None
    assert result.diagnostics[0].code == "java.parse_timeout"
    assert result.progress_callback_calls >= 1


def test_rejects_source_file_over_size_limit() -> None:
    parser = JavaParser(max_file_bytes=16)

    result = parser.parse_file(
        repository_root=FIXTURE_ROOT,
        relative_path="valid/ValidJavaFixture.java",
    )

    assert result.status == JavaParseStatus.FAILED
    assert result.tree is None
    assert result.diagnostics[0].code == "java.file_size_limit_exceeded"


def test_rejects_source_bytes_over_size_limit() -> None:
    parser = JavaParser(max_file_bytes=16)

    result = parser.parse_source(
        source=b"class LargerThanLimit {}",
        relative_path="LargerThanLimit.java",
    )

    assert result.status == JavaParseStatus.FAILED
    assert result.diagnostics[0].code == "java.file_size_limit_exceeded"


def test_rejects_path_traversal() -> None:
    parser = JavaParser()

    with pytest.raises(ValueError, match="must not escape"):
        parser.parse_file(
            repository_root=FIXTURE_ROOT,
            relative_path="../outside/Outside.java",
        )


def test_rejects_non_java_file_path() -> None:
    parser = JavaParser()

    with pytest.raises(ValueError, match=r"\.java extension"):
        parser.parse_file(
            repository_root=FIXTURE_ROOT,
            relative_path="pom.xml",
        )


def test_analyzes_real_maven_java_project() -> None:
    repository_root = FIXTURE_ROOT / "maven-project"

    repository = RepositoryIntakeService().inspect(repository_root)

    assert len(repository.projects) == 1
    project = repository.projects[0]

    assert "java" in project.languages
    assert "maven" in project.build_systems

    result = JavaSyntaxAnalyzer().analyze(
        repository=repository,
        project=project,
    )

    assert result.analyzer_id == "java"
    assert result.status == AnalysisStatus.PARTIAL
    assert result.statistics.files_analyzed == 2
    assert result.statistics.parse_errors > 0
    assert any(
        diagnostic.code
        in {
            "java.syntax_error",
            "java.missing_token",
        }
        for diagnostic in result.diagnostics
    )


def test_java_analyzer_rejects_angular_only_project() -> None:
    repository_root = FIXTURE_ROOT / "maven-project"
    repository = RepositoryIntakeService().inspect(repository_root)

    angular_project = repository.projects[0].model_copy(
        update={
            "languages": ("typescript",),
            "frameworks": ("angular",),
        }
    )

    result = JavaSyntaxAnalyzer().analyze(
        repository=repository,
        project=angular_project,
    )

    assert result.status == AnalysisStatus.UNSUPPORTED
    assert result.statistics.files_analyzed == 0
