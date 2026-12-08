"""Provider-independent contract for language and framework analyzers."""

from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

from kosha_core.developer_intelligence.contracts.analysis_result import AnalysisResult
from kosha_core.developer_intelligence.repository.models import (
    RepositoryProfile,
    RepositoryProject,
)


class AnalyzerDescriptor(BaseModel):
    """Describes the languages, frameworks, and capabilities of an analyzer."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    analyzer_id: str = Field(min_length=1, max_length=128)
    version: str = Field(min_length=1, max_length=64)
    languages: tuple[str, ...] = ()
    frameworks: tuple[str, ...] = ()
    capabilities: tuple[str, ...] = ()


class RepositoryAnalyzer(Protocol):
    """Common interface implemented independently by each analyzer."""

    @property
    def descriptor(self) -> AnalyzerDescriptor:
        """Return the analyzer identity and supported capabilities."""
        ...

    def supports(self, project: RepositoryProject) -> bool:
        """Return whether this analyzer can analyze the supplied project."""
        ...

    def analyze(
        self,
        repository: RepositoryProfile,
        project: RepositoryProject,
    ) -> AnalysisResult:
        """Analyze one project and return structured evidence."""
        ...
