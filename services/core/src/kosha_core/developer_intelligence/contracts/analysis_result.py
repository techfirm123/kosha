"""Typed analysis results shared by independent language analyzers."""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator

from kosha_core.developer_intelligence.contracts.source_location import SourceLocation


class AnalysisStatus(StrEnum):
    """Overall result status for one analyzer invocation."""

    COMPLETE = "complete"
    PARTIAL = "partial"
    UNSUPPORTED = "unsupported"
    FAILED = "failed"


class DiagnosticSeverity(StrEnum):
    """Severity of an analyzer diagnostic."""

    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


class RelationshipResolution(StrEnum):
    """How confidently a relationship target was resolved."""

    RESOLVED = "resolved"
    EXTERNAL = "external"
    AMBIGUOUS = "ambiguous"
    UNRESOLVED = "unresolved"
    NOT_APPLICABLE = "not_applicable"


class AnalysisStatistics(BaseModel):
    """Basic deterministic statistics produced by an analyzer."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    files_analyzed: int = Field(default=0, ge=0)
    symbols_discovered: int = Field(default=0, ge=0)
    relationships_discovered: int = Field(default=0, ge=0)
    parse_errors: int = Field(default=0, ge=0)
    elapsed_ms: float = Field(default=0.0, ge=0)


class SymbolReference(BaseModel):
    """A language-specific symbol with a common identity and source location."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol_id: str = Field(min_length=1, max_length=512)
    analyzer_id: str = Field(min_length=1, max_length=128)
    kind: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=512)
    qualified_name: str | None = Field(default=None, max_length=2048)
    source_location: SourceLocation
    attributes: dict[str, object] = Field(default_factory=dict)


class RelationshipReference(BaseModel):
    """A source-level relationship between two symbols or an external target."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    relationship_id: str = Field(min_length=1, max_length=512)
    analyzer_id: str = Field(min_length=1, max_length=128)
    source_symbol_id: str = Field(min_length=1, max_length=512)
    kind: str = Field(min_length=1, max_length=128)
    target_symbol_id: str | None = Field(default=None, max_length=512)
    target_name: str | None = Field(default=None, max_length=2048)
    resolution: RelationshipResolution
    evidence_locations: tuple[SourceLocation, ...] = ()
    attributes: dict[str, object] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_target(self) -> RelationshipReference:
        """Require a concrete target for resolved and external relationships."""

        if self.resolution == RelationshipResolution.RESOLVED and self.target_symbol_id is None:
            raise ValueError("Resolved relationships require target_symbol_id.")

        if self.resolution == RelationshipResolution.EXTERNAL and self.target_name is None:
            raise ValueError("External relationships require target_name.")

        return self


class AnalysisDiagnostic(BaseModel):
    """A parser or semantic-analysis diagnostic."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    code: str = Field(min_length=1, max_length=128)
    message: str = Field(min_length=1, max_length=2048)
    severity: DiagnosticSeverity = DiagnosticSeverity.WARNING
    source_location: SourceLocation | None = None
    details: dict[str, object] = Field(default_factory=dict)


class AnalysisResult(BaseModel):
    """One analyzer's result for one repository project."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    project_id: str = Field(min_length=1, max_length=128)
    analyzer_id: str = Field(min_length=1, max_length=128)
    analyzer_version: str = Field(min_length=1, max_length=64)
    status: AnalysisStatus
    symbols: tuple[SymbolReference, ...] = ()
    relationships: tuple[RelationshipReference, ...] = ()
    diagnostics: tuple[AnalysisDiagnostic, ...] = ()
    statistics: AnalysisStatistics = Field(default_factory=AnalysisStatistics)
