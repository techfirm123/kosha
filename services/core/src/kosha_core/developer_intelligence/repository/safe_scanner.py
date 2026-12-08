"""Read-only, bounded repository discovery using no-follow file descriptors."""

import os
import stat
import time
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from threading import Event

from kosha_core.developer_intelligence.repository.errors import (
    RepositoryAccessError,
    RepositoryNotDirectoryError,
    RepositoryNotFoundError,
    RepositoryPathError,
)
from kosha_core.developer_intelligence.repository.ignore import (
    IgnoreRule,
    is_ignored,
    parse_gitignore,
)
from kosha_core.developer_intelligence.repository.models import (
    FileCategory,
    RepositoryDiagnostic,
    RepositoryFile,
    ScanOptions,
    ScanStatistics,
)

DEFAULT_EXCLUDED_DIRECTORY_NAMES = frozenset(
    {
        ".git",
        "node_modules",
        "target",
        "build",
        "dist",
        "out",
        ".gradle",
        "coverage",
        ".venv",
        "__pycache__",
    }
)

SOURCE_EXTENSIONS = frozenset(
    {
        ".java",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".html",
        ".css",
        ".scss",
    }
)

CONFIGURATION_EXTENSIONS = frozenset(
    {
        ".properties",
        ".yml",
        ".yaml",
    }
)

MANIFEST_FILENAMES = frozenset(
    {
        "pom.xml",
        "build.gradle",
        "build.gradle.kts",
        "settings.gradle",
        "settings.gradle.kts",
        "package.json",
        "angular.json",
        "package-lock.json",
        "pnpm-lock.yaml",
        "yarn.lock",
        "bun.lock",
        "bun.lockb",
    }
)


class SafeRepositoryScanner:
    """Discover relevant files without following repository symlinks."""

    def scan(
        self,
        repository_path: str | Path,
        options: ScanOptions | None = None,
        cancel_event: Event | None = None,
    ) -> tuple[
        Path,
        tuple[RepositoryFile, ...],
        tuple[RepositoryDiagnostic, ...],
        ScanStatistics,
    ]:
        """Scan an explicitly selected repository using bounded metadata access."""

        scan_options = options or ScanOptions()
        root = self._resolve_root(repository_path)
        root_descriptor = self._open_root(root)

        started_at = time.monotonic()
        files: list[RepositoryFile] = []
        diagnostics: list[RepositoryDiagnostic] = []

        entries_seen = 0
        directories_seen = 0
        files_seen = 0
        files_skipped = 0
        bytes_seen = 0
        scan_truncated = False
        scan_cancelled = False

        def add_diagnostic(
            code: str,
            message: str,
            relative_path: str | None = None,
            severity: str = "warning",
        ) -> None:
            if len(diagnostics) < 500:
                diagnostics.append(
                    RepositoryDiagnostic(
                        code=code,
                        message=message,
                        severity=severity,
                        relative_path=relative_path,
                    )
                )

        def check_cancellation() -> bool:
            nonlocal scan_cancelled

            if cancel_event is None or not cancel_event.is_set():
                return False

            if not scan_cancelled:
                scan_cancelled = True
                add_diagnostic(
                    "scan_cancelled",
                    "Repository inspection was cancelled.",
                    severity="info",
                )

            return True

        directory_stack: list[tuple[PurePosixPath, int, tuple[IgnoreRule, ...]]] = [
            (PurePosixPath("."), 0, ())
        ]

        try:
            while directory_stack and not scan_truncated and not scan_cancelled:
                if check_cancellation():
                    break

                relative_directory, depth, inherited_rules = directory_stack.pop()

                try:
                    directory_descriptor = self._open_directory(
                        root_descriptor,
                        relative_directory,
                    )
                except PermissionError as error:
                    if relative_directory == PurePosixPath("."):
                        raise RepositoryAccessError(
                            "The selected repository directory cannot be read."
                        ) from error

                    add_diagnostic(
                        "directory_access_denied",
                        "A directory could not be opened because access was denied.",
                        relative_directory.as_posix(),
                    )
                    continue
                except OSError as error:
                    if relative_directory == PurePosixPath("."):
                        raise RepositoryAccessError(
                            "The selected repository directory could not be opened."
                        ) from error

                    add_diagnostic(
                        "directory_unavailable",
                        "A directory could not be opened safely.",
                        relative_directory.as_posix(),
                    )
                    continue

                child_directories: list[tuple[PurePosixPath, int, tuple[IgnoreRule, ...]]] = []

                try:
                    directories_seen += 1

                    current_rules = inherited_rules + self._load_gitignore(
                        directory_descriptor=directory_descriptor,
                        relative_directory=relative_directory,
                        max_bytes=scan_options.max_ignore_file_bytes,
                        add_diagnostic=add_diagnostic,
                    )

                    remaining_entries = scan_options.max_entries - entries_seen
                    entry_names: list[str] = []
                    more_entries_available = False

                    try:
                        with os.scandir(directory_descriptor) as iterator:
                            for entry in iterator:
                                if check_cancellation():
                                    break

                                if len(entry_names) >= remaining_entries:
                                    more_entries_available = True
                                    break

                                entry_names.append(entry.name)

                    except OSError:
                        add_diagnostic(
                            "directory_listing_failed",
                            "A directory listing could not be read.",
                            (
                                None
                                if relative_directory == PurePosixPath(".")
                                else relative_directory.as_posix()
                            ),
                        )
                        continue

                    if scan_cancelled:
                        break

                    for entry_name in sorted(entry_names, key=str.casefold):
                        if check_cancellation():
                            break

                        if entries_seen >= scan_options.max_entries:
                            scan_truncated = True
                            add_diagnostic(
                                "scan_entry_limit_reached",
                                "Repository inspection stopped after reaching "
                                "the directory-entry limit.",
                            )
                            break

                        entries_seen += 1

                        relative_path = (
                            PurePosixPath(entry_name)
                            if relative_directory == PurePosixPath(".")
                            else relative_directory / entry_name
                        )
                        relative_path_string = relative_path.as_posix()

                        try:
                            entry_stat = os.stat(
                                entry_name,
                                dir_fd=directory_descriptor,
                                follow_symlinks=False,
                            )

                            if stat.S_ISLNK(entry_stat.st_mode):
                                files_skipped += 1
                                add_diagnostic(
                                    "symlink_skipped",
                                    "Symbolic links are not followed during repository inspection.",
                                    relative_path_string,
                                    severity="info",
                                )
                                continue

                            if stat.S_ISDIR(entry_stat.st_mode):
                                if entry_name in DEFAULT_EXCLUDED_DIRECTORY_NAMES:
                                    files_skipped += 1
                                    continue

                                if relative_path.parts[:2] == (
                                    ".angular",
                                    "cache",
                                ):
                                    files_skipped += 1
                                    continue

                                if depth + 1 > scan_options.max_depth:
                                    files_skipped += 1
                                    add_diagnostic(
                                        "scan_depth_limit_reached",
                                        "A directory was skipped because the maximum "
                                        "scan depth was reached.",
                                        relative_path_string,
                                    )
                                    continue

                                child_directories.append(
                                    (
                                        relative_path,
                                        depth + 1,
                                        current_rules,
                                    )
                                )
                                continue

                            if not stat.S_ISREG(entry_stat.st_mode):
                                files_skipped += 1
                                continue

                            if files_seen >= scan_options.max_files:
                                scan_truncated = True
                                add_diagnostic(
                                    "scan_file_limit_reached",
                                    "Repository inspection stopped after reaching the file limit.",
                                )
                                break

                            files_seen += 1

                            if self._is_sensitive_filename(entry_name):
                                files_skipped += 1
                                add_diagnostic(
                                    "sensitive_file_skipped",
                                    "A file matching a sensitive-file pattern was "
                                    "excluded from the inventory.",
                                    relative_path_string,
                                    severity="info",
                                )
                                continue

                            if is_ignored(relative_path, False, current_rules):
                                files_skipped += 1
                                continue

                            category = self._file_category(entry_name)
                            if category is None:
                                files_skipped += 1
                                continue

                            file_size = entry_stat.st_size

                            if file_size > scan_options.max_file_size_bytes:
                                files_skipped += 1
                                add_diagnostic(
                                    "file_size_limit_exceeded",
                                    "A relevant file was skipped because it "
                                    "exceeds the per-file size limit.",
                                    relative_path_string,
                                )
                                continue

                            if file_size > (scan_options.max_total_bytes - bytes_seen):
                                scan_truncated = True
                                add_diagnostic(
                                    "scan_byte_limit_reached",
                                    "Repository inspection stopped after reaching "
                                    "the total byte limit.",
                                )
                                break

                            bytes_seen += file_size

                            files.append(
                                RepositoryFile(
                                    relative_path=relative_path_string,
                                    size_bytes=file_size,
                                    extension=Path(entry_name).suffix.lower(),
                                    category=category,
                                )
                            )

                        except FileNotFoundError:
                            files_skipped += 1
                            add_diagnostic(
                                "entry_disappeared",
                                "A repository entry disappeared during inspection.",
                                relative_path_string,
                                severity="info",
                            )

                        except PermissionError:
                            files_skipped += 1
                            add_diagnostic(
                                "entry_access_denied",
                                "A repository entry could not be inspected "
                                "because access was denied.",
                                relative_path_string,
                            )

                        except OSError:
                            files_skipped += 1
                            add_diagnostic(
                                "entry_inspection_failed",
                                "A repository entry could not be inspected safely.",
                                relative_path_string,
                            )

                    if more_entries_available and not scan_truncated and not scan_cancelled:
                        scan_truncated = True
                        add_diagnostic(
                            "scan_entry_limit_reached",
                            "Repository inspection stopped after reaching "
                            "the directory-entry limit.",
                        )

                finally:
                    os.close(directory_descriptor)

                directory_stack.extend(reversed(child_directories))

        finally:
            os.close(root_descriptor)

        elapsed_ms = (time.monotonic() - started_at) * 1000

        statistics = ScanStatistics(
            entries_seen=entries_seen,
            directories_seen=directories_seen,
            files_seen=files_seen,
            files_included=len(files),
            files_skipped=files_skipped,
            bytes_seen=bytes_seen,
            scan_truncated=scan_truncated,
            scan_cancelled=scan_cancelled,
            elapsed_ms=elapsed_ms,
        )

        ordered_files = tuple(sorted(files, key=lambda item: item.relative_path))

        return root, ordered_files, tuple(diagnostics), statistics

    @staticmethod
    def _resolve_root(repository_path: str | Path) -> Path:
        """Resolve and validate an explicitly supplied absolute directory."""

        raw_path = str(repository_path).strip()
        if not raw_path:
            raise RepositoryPathError("A repository path is required.")

        requested_path = Path(raw_path).expanduser()

        if not requested_path.is_absolute():
            raise RepositoryPathError("The repository path must be absolute.")

        try:
            root = requested_path.resolve(strict=True)
        except FileNotFoundError as error:
            raise RepositoryNotFoundError(
                "The selected repository directory does not exist."
            ) from error
        except (OSError, RuntimeError) as error:
            raise RepositoryNotFoundError(
                "The selected repository directory could not be resolved."
            ) from error

        if not root.exists():
            raise RepositoryNotFoundError("The selected repository directory does not exist.")

        if not root.is_dir():
            raise RepositoryNotDirectoryError("The selected repository path is not a directory.")

        return root

    @staticmethod
    def _open_root(root: Path) -> int:
        """Open the canonical repository root without following path symlinks."""

        directory_flag = getattr(os, "O_DIRECTORY", 0)
        no_follow_flag = getattr(os, "O_NOFOLLOW", 0)
        flags = os.O_RDONLY | directory_flag | no_follow_flag

        try:
            current_descriptor = os.open(
                root.anchor,
                os.O_RDONLY | directory_flag,
            )
        except OSError as error:
            raise RepositoryAccessError("The filesystem root could not be opened.") from error

        try:
            for part in root.parts:
                if part == root.anchor:
                    continue

                next_descriptor = os.open(
                    part,
                    flags,
                    dir_fd=current_descriptor,
                )
                os.close(current_descriptor)
                current_descriptor = next_descriptor

            return current_descriptor

        except PermissionError as error:
            os.close(current_descriptor)
            raise RepositoryAccessError(
                "The selected repository directory cannot be opened."
            ) from error
        except OSError as error:
            os.close(current_descriptor)
            raise RepositoryAccessError(
                "The selected repository directory could not be opened safely."
            ) from error

    @staticmethod
    def _open_directory(
        root_descriptor: int,
        relative_directory: PurePosixPath,
    ) -> int:
        """Open a directory from the root, rejecting symlinks in every segment."""

        directory_flag = getattr(os, "O_DIRECTORY", 0)
        no_follow_flag = getattr(os, "O_NOFOLLOW", 0)

        current_descriptor = os.dup(root_descriptor)

        try:
            for part in relative_directory.parts:
                next_descriptor = os.open(
                    part,
                    os.O_RDONLY | directory_flag | no_follow_flag,
                    dir_fd=current_descriptor,
                )

                os.close(current_descriptor)
                current_descriptor = next_descriptor

            return current_descriptor

        except Exception:
            os.close(current_descriptor)
            raise

    @staticmethod
    def _load_gitignore(
        directory_descriptor: int,
        relative_directory: PurePosixPath,
        max_bytes: int,
        add_diagnostic: Callable[..., None],
    ) -> tuple[IgnoreRule, ...]:
        """Read one .gitignore file through the already opened directory."""

        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)

        try:
            file_descriptor = os.open(
                ".gitignore",
                flags,
                dir_fd=directory_descriptor,
            )
        except FileNotFoundError:
            return ()
        except OSError:
            add_diagnostic(
                "gitignore_unreadable",
                "A .gitignore file could not be read and its rules were not applied.",
                (
                    ".gitignore"
                    if relative_directory == PurePosixPath(".")
                    else (relative_directory / ".gitignore").as_posix()
                ),
            )
            return ()

        try:
            file_stat = os.fstat(file_descriptor)

            if not stat.S_ISREG(file_stat.st_mode):
                return ()

            if file_stat.st_size > max_bytes:
                add_diagnostic(
                    "gitignore_size_limit_exceeded",
                    "A .gitignore file was ignored because it exceeds the configured size limit.",
                )
                return ()

            chunks: list[bytes] = []
            remaining = max_bytes + 1

            while remaining > 0:
                chunk = os.read(file_descriptor, min(remaining, 8192))
                if not chunk:
                    break

                chunks.append(chunk)
                remaining -= len(chunk)

            contents = b"".join(chunks)

            if len(contents) > max_bytes:
                add_diagnostic(
                    "gitignore_size_limit_exceeded",
                    "A .gitignore file was ignored because it exceeds the configured size limit.",
                )
                return ()

            text = contents.decode("utf-8", errors="replace")
            base_directory = (
                "." if relative_directory == PurePosixPath(".") else relative_directory.as_posix()
            )

            return parse_gitignore(text, base_directory)

        except OSError:
            add_diagnostic(
                "gitignore_read_failed",
                "A .gitignore file could not be read.",
            )
            return ()

        finally:
            os.close(file_descriptor)

    @staticmethod
    def _is_sensitive_filename(filename: str) -> bool:
        """Identify common secret and credential file names."""

        lowered = filename.lower()

        exact_names = {
            "id_rsa",
            "id_ed25519",
            "credentials.json",
            "service-account.json",
        }

        sensitive_extensions = {
            ".pem",
            ".key",
            ".p12",
            ".pfx",
        }

        return (
            lowered == ".env"
            or lowered.startswith(".env.")
            or lowered in exact_names
            or Path(lowered).suffix in sensitive_extensions
        )

    @staticmethod
    def _file_category(filename: str) -> FileCategory | None:
        """Identify source files, manifests, and selected configuration."""

        lowered = filename.lower()

        if lowered in MANIFEST_FILENAMES:
            return FileCategory.MANIFEST

        if lowered.startswith("tsconfig.") and lowered.endswith(".json"):
            return FileCategory.MANIFEST

        extension = Path(lowered).suffix

        if extension in SOURCE_EXTENSIONS:
            return FileCategory.SOURCE

        if extension in CONFIGURATION_EXTENSIONS:
            return FileCategory.CONFIGURATION

        return None
