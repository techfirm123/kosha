"""Classify Java, Spring Boot, TypeScript, and Angular projects."""

import hashlib
import json
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from threading import Event

from kosha_core.developer_intelligence.repository.models import (
    FileCategory,
    RepositoryDiagnostic,
    RepositoryFile,
    RepositoryProject,
    ScanOptions,
)

SPRING_BOOT_MARKERS = (
    "spring-boot-starter",
    "spring-boot-maven-plugin",
    "org.springframework.boot",
)


@dataclass(slots=True)
class ProjectCandidate:
    """Accumulated metadata for one discovered project root."""

    root_relative_path: str
    languages: set[str] = field(default_factory=set)
    frameworks: set[str] = field(default_factory=set)
    build_systems: set[str] = field(default_factory=set)
    manifests: set[str] = field(default_factory=set)


class ProjectClassifier:
    """Discover project boundaries and classify supported technologies."""

    def classify(
        self,
        repository_id: str,
        root_path: Path,
        files: tuple[RepositoryFile, ...],
        options: ScanOptions,
        cancel_event: Event | None = None,
    ) -> tuple[tuple[RepositoryProject, ...], tuple[RepositoryDiagnostic, ...]]:
        """Build project profiles from a repository inventory."""

        candidates: dict[str, ProjectCandidate] = {}
        diagnostics: list[RepositoryDiagnostic] = []

        def cancelled() -> bool:
            return cancel_event is not None and cancel_event.is_set()

        def candidate_for(relative_root: str) -> ProjectCandidate:
            if relative_root not in candidates:
                candidates[relative_root] = ProjectCandidate(relative_root)

            return candidates[relative_root]

        for file in files:
            if cancelled():
                break

            if file.category != FileCategory.MANIFEST:
                continue

            relative_path = file.relative_path
            manifest_name = PurePosixPath(relative_path).name.lower()
            relative_parent = PurePosixPath(relative_path).parent.as_posix()

            if relative_parent == "":
                relative_parent = "."

            candidate = candidate_for(relative_parent)
            candidate.manifests.add(relative_path)

            if manifest_name == "pom.xml":
                candidate.build_systems.add("maven")
                candidate.languages.add("java")

                manifest_text = self._read_manifest(
                    root_path,
                    relative_path,
                    options.max_manifest_bytes,
                )

                if manifest_text is not None and self._contains_spring_boot_marker(manifest_text):
                    candidate.frameworks.add("spring_boot")

            elif manifest_name in {
                "build.gradle",
                "build.gradle.kts",
                "settings.gradle",
                "settings.gradle.kts",
            }:
                candidate.build_systems.add("gradle")

                manifest_text = self._read_manifest(
                    root_path,
                    relative_path,
                    options.max_manifest_bytes,
                )

                if manifest_text is not None and self._contains_spring_boot_marker(manifest_text):
                    candidate.languages.add("java")
                    candidate.frameworks.add("spring_boot")

            elif manifest_name == "angular.json":
                candidate.languages.add("typescript")
                candidate.frameworks.add("angular")

            elif manifest_name == "tsconfig.json" or (
                manifest_name.startswith("tsconfig.") and manifest_name.endswith(".json")
            ):
                candidate.languages.add("typescript")

            elif manifest_name == "package.json":
                candidate.build_systems.add(self._package_manager_for(relative_parent, files))

                manifest_text = self._read_manifest(
                    root_path,
                    relative_path,
                    options.max_manifest_bytes,
                )

                if manifest_text is None:
                    diagnostics.append(
                        RepositoryDiagnostic(
                            code="package_manifest_unavailable",
                            message=(
                                "A package manifest could not be read within "
                                "the configured safety limits."
                            ),
                            relative_path=relative_path,
                        )
                    )
                    continue

                try:
                    package_data = json.loads(manifest_text)
                except json.JSONDecodeError:
                    diagnostics.append(
                        RepositoryDiagnostic(
                            code="package_manifest_invalid",
                            message="A package.json file contains invalid JSON.",
                            relative_path=relative_path,
                        )
                    )
                    continue

                if self._package_uses_angular(package_data):
                    candidate.languages.add("typescript")
                    candidate.frameworks.add("angular")

            elif manifest_name in {
                "package-lock.json",
                "pnpm-lock.yaml",
                "yarn.lock",
                "bun.lock",
                "bun.lockb",
            }:
                candidate.build_systems.add(self._package_manager_from_lockfile(manifest_name))

        source_files = tuple(file for file in files if file.category == FileCategory.SOURCE)

        for source_file in source_files:
            if cancelled():
                break

            if (
                self._nearest_candidate_root(
                    source_file.relative_path,
                    candidates,
                )
                is None
            ):
                candidate_for(".").languages.add(
                    self._language_for_extension(source_file.extension)
                )

        if not candidates and source_files and not cancelled():
            candidate_for(".")

        projects: list[RepositoryProject] = []

        for relative_root, candidate in sorted(candidates.items()):
            if cancelled():
                break

            assigned_files = tuple(
                file
                for file in files
                if self._nearest_candidate_root(
                    file.relative_path,
                    candidates,
                )
                == relative_root
            )

            languages = set(candidate.languages)

            for file in assigned_files:
                if cancelled():
                    break

                if file.category == FileCategory.SOURCE:
                    language = self._language_for_extension(file.extension)
                    if language:
                        languages.add(language)

            if "angular" in candidate.frameworks:
                languages.add("typescript")

            project_id = hashlib.sha256(f"{repository_id}:{relative_root}".encode()).hexdigest()[
                :24
            ]

            manifest_paths = set(candidate.manifests)
            manifest_paths.update(
                file.relative_path
                for file in assigned_files
                if file.category == FileCategory.MANIFEST
            )

            source_file_count = sum(file.category == FileCategory.SOURCE for file in assigned_files)

            projects.append(
                RepositoryProject(
                    project_id=project_id,
                    root_relative_path=relative_root,
                    languages=tuple(sorted(language for language in languages if language)),
                    frameworks=tuple(sorted(candidate.frameworks)),
                    build_systems=tuple(sorted(candidate.build_systems)),
                    manifests=tuple(sorted(manifest_paths)),
                    source_file_count=source_file_count,
                )
            )

        return tuple(projects), tuple(diagnostics)

    @staticmethod
    def _language_for_extension(extension: str) -> str | None:
        """Map a source extension to its language family."""

        if extension == ".java":
            return "java"

        if extension in {".ts", ".tsx"}:
            return "typescript"

        if extension in {".js", ".jsx"}:
            return "javascript"

        return None

    @staticmethod
    def _nearest_candidate_root(
        relative_path: str,
        candidates: dict[str, ProjectCandidate],
    ) -> str | None:
        """Return the deepest candidate root containing a file."""

        path_parts = PurePosixPath(relative_path).parts
        matching_roots: list[str] = []

        for root in candidates:
            if root == ".":
                matching_roots.append(root)
                continue

            root_parts = PurePosixPath(root).parts
            if path_parts[: len(root_parts)] == root_parts:
                matching_roots.append(root)

        if not matching_roots:
            return None

        return max(
            matching_roots,
            key=lambda item: len(PurePosixPath(item).parts),
        )

    @staticmethod
    def _contains_spring_boot_marker(contents: str) -> bool:
        """Detect common Spring Boot build markers without executing the file."""

        lowered = contents.lower()
        return any(marker in lowered for marker in SPRING_BOOT_MARKERS)

    @staticmethod
    def _package_uses_angular(package_data: object) -> bool:
        """Check package dependency declarations for @angular/core."""

        if not isinstance(package_data, dict):
            return False

        dependency_sections = (
            "dependencies",
            "devDependencies",
            "peerDependencies",
            "optionalDependencies",
        )

        for section in dependency_sections:
            dependencies = package_data.get(section)

            if isinstance(dependencies, dict) and "@angular/core" in dependencies:
                return True

        return False

    @staticmethod
    def _package_manager_for(
        project_root: str,
        files: tuple[RepositoryFile, ...],
    ) -> str:
        """Determine a Node package manager from lockfiles or package metadata."""

        root_prefix = "" if project_root == "." else f"{project_root}/"

        names = {
            file.relative_path[len(root_prefix) :]
            for file in files
            if file.relative_path.startswith(root_prefix)
            and "/" not in file.relative_path[len(root_prefix) :]
        }

        if "pnpm-lock.yaml" in names:
            return "pnpm"

        if "yarn.lock" in names:
            return "yarn"

        if "bun.lock" in names or "bun.lockb" in names:
            return "bun"

        return "npm"

    @staticmethod
    def _package_manager_from_lockfile(filename: str) -> str:
        """Map a Node lockfile name to its package manager."""

        if filename == "pnpm-lock.yaml":
            return "pnpm"

        if filename == "yarn.lock":
            return "yarn"

        if filename in {"bun.lock", "bun.lockb"}:
            return "bun"

        return "npm"

    @staticmethod
    def _read_manifest(
        root_path: Path,
        relative_path: str,
        max_bytes: int,
    ) -> str | None:
        """Read a bounded manifest without following symlink path components."""

        relative_parts = PurePosixPath(relative_path).parts
        if not relative_parts:
            return None

        directory_flag = getattr(os, "O_DIRECTORY", 0)
        no_follow_flag = getattr(os, "O_NOFOLLOW", 0)

        root_descriptor: int | None = None
        current_descriptor: int | None = None
        file_descriptor: int | None = None

        try:
            root_descriptor = os.open(
                root_path.anchor,
                os.O_RDONLY | directory_flag,
            )
            current_descriptor = root_descriptor

            for part in root_path.parts:
                if part == root_path.anchor:
                    continue

                next_descriptor = os.open(
                    part,
                    os.O_RDONLY | directory_flag | no_follow_flag,
                    dir_fd=current_descriptor,
                )

                if current_descriptor != root_descriptor:
                    os.close(current_descriptor)

                current_descriptor = next_descriptor

            for part in relative_parts[:-1]:
                next_descriptor = os.open(
                    part,
                    os.O_RDONLY | directory_flag | no_follow_flag,
                    dir_fd=current_descriptor,
                )

                if current_descriptor != root_descriptor:
                    os.close(current_descriptor)

                current_descriptor = next_descriptor

            file_descriptor = os.open(
                relative_parts[-1],
                os.O_RDONLY | no_follow_flag,
                dir_fd=current_descriptor,
            )

            file_stat = os.fstat(file_descriptor)

            if not stat.S_ISREG(file_stat.st_mode) or file_stat.st_size > max_bytes:
                return None

            chunks: list[bytes] = []
            remaining = max_bytes + 1

            while remaining > 0:
                chunk = os.read(file_descriptor, min(remaining, 65_536))
                if not chunk:
                    break

                chunks.append(chunk)
                remaining -= len(chunk)

            contents = b"".join(chunks)
            if len(contents) > max_bytes:
                return None

            return contents.decode("utf-8")

        except OSError, UnicodeDecodeError, TypeError, NotImplementedError:
            return None

        finally:
            if file_descriptor is not None:
                os.close(file_descriptor)

            if current_descriptor is not None and current_descriptor != root_descriptor:
                os.close(current_descriptor)

            if root_descriptor is not None:
                os.close(root_descriptor)
