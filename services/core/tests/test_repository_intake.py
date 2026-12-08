"""Integration tests for safe repository intake and project classification."""

import json
from pathlib import Path
from textwrap import dedent

import pytest
from fastapi.testclient import TestClient

from kosha_core.config import Settings
from kosha_core.developer_intelligence.repository.errors import (
    RepositoryNotDirectoryError,
    RepositoryNotFoundError,
    RepositoryPathError,
)
from kosha_core.developer_intelligence.repository.models import (
    FileCategory,
    ScanOptions,
)
from kosha_core.developer_intelligence.repository.safe_scanner import (
    SafeRepositoryScanner,
)
from kosha_core.developer_intelligence.repository.service import (
    RepositoryIntakeService,
)
from kosha_core.main import create_app


def write_file(root: Path, relative_path: str, contents: str) -> Path:
    """Create a fixture file and return its path."""

    path = root / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(contents, encoding="utf-8")
    return path


def create_mixed_repository(root: Path) -> None:
    """Create a small Maven/Spring Boot and Angular repository."""

    write_file(
        root,
        "backend/pom.xml",
        """
        <project>
            <dependencies>
                <dependency>
                    <groupId>org.springframework.boot</groupId>
                    <artifactId>spring-boot-starter-web</artifactId>
                </dependency>
            </dependencies>
        </project>
        """,
    )

    write_file(
        root,
        "backend/src/main/java/com/example/TransactionController.java",
        """
        package com.example;

        public class TransactionController {
        }
        """,
    )

    write_file(
        root,
        "frontend/angular.json",
        '{"version": 1, "projects": {}}',
    )

    write_file(
        root,
        "frontend/package.json",
        json.dumps(
            {
                "name": "frontend",
                "dependencies": {
                    "@angular/core": "^11.2.0",
                },
            }
        ),
    )

    write_file(
        root,
        "frontend/package-lock.json",
        '{"lockfileVersion": 2}',
    )

    write_file(
        root,
        "frontend/tsconfig.json",
        '{"compilerOptions": {}}',
    )

    write_file(
        root,
        "frontend/src/app/transaction.service.ts",
        """
        export class TransactionService {
        }
        """,
    )

    write_file(
        root,
        "frontend/src/app/app.component.html",
        "<button>Submit</button>",
    )


def test_inspects_mixed_java_and_angular_repository(tmp_path: Path) -> None:
    repository = tmp_path / "legacy-application"
    create_mixed_repository(repository)

    service = RepositoryIntakeService()
    profile = service.inspect(repository)

    assert profile.root_path == str(repository.resolve())
    assert len(profile.projects) == 2

    projects_by_root = {project.root_relative_path: project for project in profile.projects}

    backend = projects_by_root["backend"]
    frontend = projects_by_root["frontend"]

    assert "java" in backend.languages
    assert "spring_boot" in backend.frameworks
    assert "maven" in backend.build_systems
    assert backend.source_file_count == 1

    assert "typescript" in frontend.languages
    assert "angular" in frontend.frameworks
    assert "npm" in frontend.build_systems
    assert frontend.source_file_count == 2

    assert profile.statistics.files_included == len(profile.files)
    assert profile.statistics.scan_truncated is False


def test_classifies_angular_from_package_dependencies(tmp_path: Path) -> None:
    repository = tmp_path / "angular-library"

    write_file(
        repository,
        "package.json",
        json.dumps(
            {
                "name": "legacy-angular-library",
                "peerDependencies": {
                    "@angular/core": "^11.0.0",
                },
            }
        ),
    )

    write_file(
        repository,
        "src/lib/example.service.ts",
        "export class ExampleService {}",
    )

    profile = RepositoryIntakeService().inspect(repository)

    assert len(profile.projects) == 1

    project = profile.projects[0]

    assert project.root_relative_path == "."
    assert "typescript" in project.languages
    assert "angular" in project.frameworks


def test_classifies_gradle_java_project(tmp_path: Path) -> None:
    repository = tmp_path / "gradle-app"

    write_file(
        repository,
        "build.gradle.kts",
        """
        plugins {
            id("org.springframework.boot") version "3.0.0"
        }
        """,
    )

    write_file(
        repository,
        "src/main/java/example/Application.java",
        "package example; public class Application {}",
    )

    profile = RepositoryIntakeService().inspect(repository)

    assert len(profile.projects) == 1

    project = profile.projects[0]

    assert "java" in project.languages
    assert "gradle" in project.build_systems
    assert "spring_boot" in project.frameworks


def test_discovers_unmanifested_source_repository(tmp_path: Path) -> None:
    repository = tmp_path / "source-only"

    write_file(
        repository,
        "src/main/java/example/Service.java",
        "package example; public class Service {}",
    )

    profile = RepositoryIntakeService().inspect(repository)

    assert len(profile.projects) == 1
    assert profile.projects[0].root_relative_path == "."
    assert "java" in profile.projects[0].languages


def test_excludes_default_generated_and_dependency_directories(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "application"

    write_file(
        repository,
        "src/main/java/example/App.java",
        "package example; public class App {}",
    )

    write_file(
        repository,
        "node_modules/example/index.ts",
        "export const ignored = true;",
    )

    write_file(
        repository,
        "target/generated-sources/Generated.java",
        "class Generated {}",
    )

    write_file(
        repository,
        ".git/config",
        "[core]\n",
    )

    profile = RepositoryIntakeService().inspect(repository)

    paths = {file.relative_path for file in profile.files}

    assert "src/main/java/example/App.java" in paths
    assert not any("node_modules" in path for path in paths)
    assert not any("target" in path for path in paths)
    assert not any(path.startswith(".git/") for path in paths)


def test_applies_gitignore_patterns_and_negations(tmp_path: Path) -> None:
    repository = tmp_path / "ignore-test"

    write_file(
        repository,
        ".gitignore",
        dedent(
            """
            *.ignored.ts
            !keep.ignored.ts
            """
        ).lstrip(),
    )

    write_file(
        repository,
        "blocked.ignored.ts",
        "export const blocked = true;",
    )

    write_file(
        repository,
        "keep.ignored.ts",
        "export const kept = true;",
    )

    profile = RepositoryIntakeService().inspect(repository)

    paths = {file.relative_path for file in profile.files}

    assert "blocked.ignored.ts" not in paths
    assert "keep.ignored.ts" in paths
    assert ".gitignore" not in paths


def test_skips_sensitive_files(tmp_path: Path) -> None:
    repository = tmp_path / "secret-test"

    write_file(
        repository,
        "src/App.java",
        "class App {}",
    )

    write_file(
        repository,
        ".env",
        "API_SECRET=do-not-read",
    )

    write_file(
        repository,
        "secrets/private.pem",
        "private-key-content",
    )

    profile = RepositoryIntakeService().inspect(repository)

    paths = {file.relative_path for file in profile.files}

    assert "src/App.java" in paths
    assert ".env" not in paths
    assert "secrets/private.pem" not in paths

    diagnostic_codes = {diagnostic.code for diagnostic in profile.diagnostics}

    assert "sensitive_file_skipped" in diagnostic_codes


def test_skips_directory_and_file_symlinks(tmp_path: Path) -> None:
    repository = tmp_path / "symlink-test"
    external = tmp_path / "outside"

    write_file(
        repository,
        "src/App.java",
        "class App {}",
    )

    write_file(
        external,
        "Outside.java",
        "class Outside {}",
    )

    directory_link = repository / "external-directory"
    file_link = repository / "external-file.java"

    try:
        directory_link.symlink_to(external, target_is_directory=True)
        file_link.symlink_to(external / "Outside.java")
    except OSError:
        pytest.skip("The current environment does not allow symbolic links.")

    profile = RepositoryIntakeService().inspect(repository)

    paths = {file.relative_path for file in profile.files}

    assert "src/App.java" in paths
    assert "external-file.java" not in paths
    assert not any(path.startswith("external-directory/") for path in paths)

    symlink_diagnostics = [
        diagnostic for diagnostic in profile.diagnostics if diagnostic.code == "symlink_skipped"
    ]

    assert len(symlink_diagnostics) == 2


def test_scan_file_limit_produces_partial_inventory(tmp_path: Path) -> None:
    repository = tmp_path / "file-limit"

    write_file(repository, "A.java", "class A {}")
    write_file(repository, "B.java", "class B {}")
    write_file(repository, "C.java", "class C {}")

    profile = RepositoryIntakeService().inspect(
        repository,
        ScanOptions(max_files=1),
    )

    assert profile.statistics.scan_truncated is True
    assert profile.statistics.files_seen == 1
    assert profile.statistics.files_included == 1
    assert len(profile.files) == 1
    assert any(diagnostic.code == "scan_file_limit_reached" for diagnostic in profile.diagnostics)


def test_scan_depth_limit_skips_deeper_directories(tmp_path: Path) -> None:
    repository = tmp_path / "depth-limit"

    write_file(repository, "root.java", "class Root {}")
    write_file(repository, "one/two/deep.java", "class Deep {}")

    profile = RepositoryIntakeService().inspect(
        repository,
        ScanOptions(max_depth=1),
    )

    paths = {file.relative_path for file in profile.files}

    assert "root.java" in paths
    assert "one/two/deep.java" not in paths
    assert any(diagnostic.code == "scan_depth_limit_reached" for diagnostic in profile.diagnostics)


def test_skips_relevant_file_that_exceeds_file_size_limit(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "large-file"

    write_file(
        repository,
        "src/Large.java",
        'class Large { String value = "This file is too large"; }',
    )

    profile = RepositoryIntakeService().inspect(
        repository,
        ScanOptions(max_file_size_bytes=8),
    )

    assert profile.files == ()
    assert any(diagnostic.code == "file_size_limit_exceeded" for diagnostic in profile.diagnostics)


def test_does_not_modify_repository_files(tmp_path: Path) -> None:
    repository = tmp_path / "read-only-check"

    source = write_file(
        repository,
        "src/App.java",
        'class App { String value = "unchanged"; }',
    )

    original_contents = source.read_bytes()

    RepositoryIntakeService().inspect(repository)

    assert source.read_bytes() == original_contents


def test_rejects_relative_repository_path() -> None:
    with pytest.raises(RepositoryPathError):
        SafeRepositoryScanner().scan("relative/path")


def test_rejects_missing_repository_path(tmp_path: Path) -> None:
    missing_path = tmp_path / "does-not-exist"

    with pytest.raises(RepositoryNotFoundError):
        SafeRepositoryScanner().scan(missing_path)


def test_rejects_file_as_repository_path(tmp_path: Path) -> None:
    file_path = write_file(
        tmp_path,
        "not-a-directory.txt",
        "not a directory",
    )

    with pytest.raises(RepositoryNotDirectoryError):
        SafeRepositoryScanner().scan(file_path)


def test_inventory_contains_typed_file_categories(tmp_path: Path) -> None:
    repository = tmp_path / "categories"

    write_file(repository, "pom.xml", "<project />")
    write_file(repository, "src/App.java", "class App {}")
    write_file(repository, "src/application.properties", "app.name=Kosha")

    profile = RepositoryIntakeService().inspect(repository)

    files_by_path = {file.relative_path: file for file in profile.files}

    assert files_by_path["pom.xml"].category == FileCategory.MANIFEST
    assert files_by_path["src/App.java"].category == FileCategory.SOURCE
    assert files_by_path["src/application.properties"].category == FileCategory.CONFIGURATION


def test_inspection_endpoint_returns_repository_profile(tmp_path: Path) -> None:
    repository = tmp_path / "api-repository"

    write_file(
        repository,
        "pom.xml",
        "<project />",
    )

    write_file(
        repository,
        "src/main/java/example/App.java",
        "package example; public class App {}",
    )

    application = create_app(Settings())

    with TestClient(application) as client:
        response = client.post(
            "/developer-intelligence/repositories/inspect",
            json={"repository_path": str(repository)},
        )

    assert response.status_code == 200

    payload = response.json()

    assert payload["root_path"] == str(repository.resolve())
    assert len(payload["projects"]) == 1
    assert "java" in payload["projects"][0]["languages"]
    assert any(
        file["relative_path"] == "src/main/java/example/App.java" for file in payload["files"]
    )


def test_inspection_endpoint_returns_404_for_missing_repository(
    tmp_path: Path,
) -> None:
    application = create_app(Settings())

    with TestClient(application) as client:
        response = client.post(
            "/developer-intelligence/repositories/inspect",
            json={"repository_path": str(tmp_path / "missing")},
        )

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "repository_not_found"


def test_inspection_endpoint_rejects_relative_path() -> None:
    application = create_app(Settings())

    with TestClient(application) as client:
        response = client.post(
            "/developer-intelligence/repositories/inspect",
            json={"repository_path": "relative/path"},
        )

    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "invalid_repository_path"


def test_inspection_endpoint_requires_desktop_session(
    tmp_path: Path,
) -> None:
    application = create_app(
        Settings(
            environment="desktop",
            session_token="kosha-test-secret",
            database_path=tmp_path / "database" / "kosha.sqlite3",
        )
    )

    with TestClient(application) as client:
        response = client.post(
            "/developer-intelligence/repositories/inspect",
            json={"repository_path": str(tmp_path)},
        )

    assert response.status_code == 401
    assert response.json()["error"] == "unauthorized"
