"""Tests for shared Developer Intelligence analyzer contracts."""

import pytest
from pydantic import ValidationError

from kosha_core.developer_intelligence.contracts.analysis_result import (
    AnalysisResult,
    AnalysisStatistics,
    AnalysisStatus,
    RelationshipReference,
    RelationshipResolution,
    SymbolReference,
)
from kosha_core.developer_intelligence.contracts.analyzer import (
    AnalyzerDescriptor,
)
from kosha_core.developer_intelligence.contracts.source_location import (
    SourceLocation,
)


def test_accepts_repository_relative_source_location() -> None:
    location = SourceLocation(
        relative_path="src/main/java/example/TransactionService.java",
        start_line=10,
        end_line=14,
        start_column=5,
        end_column=6,
    )

    assert location.relative_path.endswith("TransactionService.java")
    assert location.start_line == 10
    assert location.end_line == 14


@pytest.mark.parametrize(
    "relative_path",
    [
        "/etc/passwd",
        "../outside.java",
        "src/../../outside.java",
        r"C:\work\App.java",
        "C:/work/App.java",
        "src\\App.java",
    ],
)
def test_rejects_unsafe_source_locations(relative_path: str) -> None:
    with pytest.raises(ValidationError):
        SourceLocation(
            relative_path=relative_path,
            start_line=1,
            end_line=1,
        )


def test_rejects_invalid_line_ranges() -> None:
    with pytest.raises(ValidationError):
        SourceLocation(
            relative_path="src/App.java",
            start_line=12,
            end_line=8,
        )


def test_rejects_invalid_byte_ranges() -> None:
    with pytest.raises(ValidationError):
        SourceLocation(
            relative_path="src/App.java",
            start_line=1,
            end_line=1,
            start_byte_offset=20,
            end_byte_offset=10,
        )


def test_accepts_resolved_relationship() -> None:
    relationship = RelationshipReference(
        relationship_id="java-call-001",
        analyzer_id="java",
        source_symbol_id="java.method.controller",
        kind="java.calls",
        target_symbol_id="java.method.service",
        target_name="TransactionService.process",
        resolution=RelationshipResolution.RESOLVED,
    )

    assert relationship.target_symbol_id == "java.method.service"
    assert relationship.resolution == RelationshipResolution.RESOLVED


def test_resolved_relationship_requires_target_symbol() -> None:
    with pytest.raises(ValidationError):
        RelationshipReference(
            relationship_id="java-call-002",
            analyzer_id="java",
            source_symbol_id="java.method.controller",
            kind="java.calls",
            resolution=RelationshipResolution.RESOLVED,
        )


def test_external_relationship_requires_target_name() -> None:
    with pytest.raises(ValidationError):
        RelationshipReference(
            relationship_id="java-call-003",
            analyzer_id="java",
            source_symbol_id="java.method.controller",
            kind="java.calls",
            resolution=RelationshipResolution.EXTERNAL,
        )


def test_accepts_ambiguous_relationship_without_claiming_resolution() -> None:
    relationship = RelationshipReference(
        relationship_id="angular-reference-001",
        analyzer_id="angular",
        source_symbol_id="angular.component.transaction",
        kind="angular.injects",
        target_name="TransactionService",
        resolution=RelationshipResolution.AMBIGUOUS,
    )

    assert relationship.target_symbol_id is None
    assert relationship.resolution == RelationshipResolution.AMBIGUOUS


def test_builds_analyzer_descriptor() -> None:
    descriptor = AnalyzerDescriptor(
        analyzer_id="java",
        version="0.1.0",
        languages=("java",),
        frameworks=("spring_boot",),
        capabilities=("declarations", "method_relationships"),
    )

    assert descriptor.analyzer_id == "java"
    assert "java" in descriptor.languages
    assert "spring_boot" in descriptor.frameworks


def test_builds_analysis_result() -> None:
    location = SourceLocation(
        relative_path="src/TransactionService.java",
        start_line=12,
        end_line=18,
    )

    symbol = SymbolReference(
        symbol_id="java.class.transaction-service",
        analyzer_id="java",
        kind="java.class",
        name="TransactionService",
        qualified_name="example.TransactionService",
        source_location=location,
    )

    result = AnalysisResult(
        project_id="project-001",
        analyzer_id="java",
        analyzer_version="0.1.0",
        status=AnalysisStatus.COMPLETE,
        symbols=(symbol,),
        statistics=AnalysisStatistics(
            files_analyzed=4,
            symbols_discovered=1,
        ),
    )

    assert result.status == AnalysisStatus.COMPLETE
    assert len(result.symbols) == 1
    assert result.symbols[0].name == "TransactionService"
    assert result.statistics.files_analyzed == 4
