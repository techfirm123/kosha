"""Tree-sitter-backed Java syntax parser."""

import os
import stat
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePosixPath, PureWindowsPath
from threading import Event

import tree_sitter_java
from tree_sitter import Language, Parser, Tree

from kosha_core.developer_intelligence.contracts.analysis_result import (
    AnalysisDiagnostic,
    DiagnosticSeverity,
)
from kosha_core.developer_intelligence.contracts.source_location import (
    SourceLocation,
)

JAVA_LANGUAGE = Language(tree_sitter_java.language())
SOURCE_CHUNK_BYTES = 64 * 1024


class JavaParseStatus(StrEnum):
    """Outcome of parsing one Java source file."""

    CLEAN = "clean"
    SYNTAX_ERRORS = "syntax_errors"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class JavaParseResult:
    """Result of parsing one Java source file."""

    status: JavaParseStatus
    tree: Tree | None
    diagnostics: tuple[AnalysisDiagnostic, ...]
    syntax_error_count: int
    elapsed_ms: float
    progress_callback_calls: int = 0


class JavaSourceReadError(Exception):
    """Safe Java source file access failed."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class JavaParser:
    """Parse Java source using Tree-sitter with bounded resources."""

    def __init__(
        self,
        timeout_seconds: float = 2.0,
        max_file_bytes: int = 2_000_000,
        max_diagnostics: int = 100,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be greater than zero.")

        if max_file_bytes <= 0:
            raise ValueError("max_file_bytes must be greater than zero.")

        if max_diagnostics <= 0:
            raise ValueError("max_diagnostics must be greater than zero.")

        self._timeout_seconds = timeout_seconds
        self._max_file_bytes = max_file_bytes
        self._max_diagnostics = max_diagnostics
        self._clock = clock or time.monotonic

    def parse_file(
        self,
        repository_root: str | Path,
        relative_path: str,
        cancel_event: Event | None = None,
    ) -> JavaParseResult:
        """Safely read and parse one repository-relative Java source file."""

        started_at = self._clock()

        try:
            source = self._read_source_file(
                repository_root,
                relative_path,
                self._max_file_bytes,
            )
        except JavaSourceReadError as error:
            return self._failure_result(
                relative_path=relative_path,
                code=error.code,
                message=str(error),
                started_at=started_at,
            )

        if cancel_event is not None and cancel_event.is_set():
            return self._interrupted_result(
                relative_path,
                JavaParseStatus.CANCELLED,
                "Java source parsing was cancelled.",
                started_at,
            )

        return self.parse_source(
            source=source,
            relative_path=relative_path,
            cancel_event=cancel_event,
            started_at=started_at,
        )

    def parse_source(
        self,
        source: bytes,
        relative_path: str,
        cancel_event: Event | None = None,
        started_at: float | None = None,
    ) -> JavaParseResult:
        """Parse UTF-8 Java source bytes and preserve syntax diagnostics."""

        self._validate_relative_path(relative_path)

        parse_started_at = self._clock() if started_at is None else started_at
        deadline = parse_started_at + self._timeout_seconds

        if len(source) > self._max_file_bytes:
            return self._failure_result(
                relative_path,
                "java.file_size_limit_exceeded",
                "The Java source file exceeds the configured size limit.",
                parse_started_at,
            )

        if cancel_event is not None and cancel_event.is_set():
            return self._interrupted_result(
                relative_path,
                JavaParseStatus.CANCELLED,
                "Java source parsing was cancelled before parsing started.",
                parse_started_at,
            )

        if self._clock() >= deadline:
            return self._interrupted_result(
                relative_path,
                JavaParseStatus.TIMED_OUT,
                "Java source parsing exceeded its time budget before parsing started.",
                parse_started_at,
            )

        try:
            source.decode("utf-8")
        except UnicodeDecodeError as error:
            location = self._invalid_encoding_location(
                source,
                relative_path,
                error,
            )

            diagnostic = AnalysisDiagnostic(
                code="java.invalid_encoding",
                message="The Java source file is not valid UTF-8.",
                severity=DiagnosticSeverity.ERROR,
                source_location=location,
                details={
                    "encoding": "utf-8",
                    "invalid_start_byte": error.start,
                    "invalid_end_byte": error.end,
                },
            )

            return JavaParseResult(
                status=JavaParseStatus.FAILED,
                tree=None,
                diagnostics=(diagnostic,),
                syntax_error_count=0,
                elapsed_ms=(self._clock() - parse_started_at) * 1000,
            )

        interrupted_status: JavaParseStatus | None = None
        progress_callback_calls = 0

        def read_source(byte_offset: int, _position: object) -> bytes:
            """Return a bounded source chunk starting at the requested byte."""

            if byte_offset >= len(source):
                return b""

            return source[byte_offset : byte_offset + SOURCE_CHUNK_BYTES]

        def progress_callback(
            _byte_offset: int,
            _has_error: bool,
        ) -> bool:
            """Stop Tree-sitter when cancellation or the deadline is reached."""

            nonlocal interrupted_status
            nonlocal progress_callback_calls

            progress_callback_calls += 1

            if cancel_event is not None and cancel_event.is_set():
                interrupted_status = JavaParseStatus.CANCELLED
                return True

            if self._clock() >= deadline:
                interrupted_status = JavaParseStatus.TIMED_OUT
                return True

            return False

        try:
            parser = Parser(JAVA_LANGUAGE)

            # Tree-sitter only honours progress_callback when source is a
            # callable that supplies byte chunks. Passing bytes directly
            # silently disables the callback.
            tree = parser.parse(
                read_source,
                progress_callback=progress_callback,
            )

        except Exception as error:
            if interrupted_status is not None:
                return self._interrupted_result(
                    relative_path,
                    interrupted_status,
                    self._interruption_message(interrupted_status),
                    parse_started_at,
                    progress_callback_calls,
                )

            diagnostic = AnalysisDiagnostic(
                code="java.parser_failure",
                message="The Java parser could not process this source file.",
                severity=DiagnosticSeverity.ERROR,
                details={"error_type": type(error).__name__},
            )

            return JavaParseResult(
                status=JavaParseStatus.FAILED,
                tree=None,
                diagnostics=(diagnostic,),
                syntax_error_count=0,
                elapsed_ms=(self._clock() - parse_started_at) * 1000,
                progress_callback_calls=progress_callback_calls,
            )

        if interrupted_status is not None:
            return self._interrupted_result(
                relative_path,
                interrupted_status,
                self._interruption_message(interrupted_status),
                parse_started_at,
                progress_callback_calls,
            )

        if tree is None:
            diagnostic = AnalysisDiagnostic(
                code="java.parser_no_tree",
                message="The Java parser did not return a syntax tree.",
                severity=DiagnosticSeverity.ERROR,
            )

            return JavaParseResult(
                status=JavaParseStatus.FAILED,
                tree=None,
                diagnostics=(diagnostic,),
                syntax_error_count=0,
                elapsed_ms=(self._clock() - parse_started_at) * 1000,
                progress_callback_calls=progress_callback_calls,
            )

        diagnostics, error_count, diagnostics_truncated = self._collect_syntax_diagnostics(
            tree=tree,
            source=source,
            relative_path=relative_path,
            cancel_event=cancel_event,
            deadline=deadline,
        )

        if cancel_event is not None and cancel_event.is_set():
            return self._interrupted_result(
                relative_path,
                JavaParseStatus.CANCELLED,
                "Java syntax analysis was cancelled.",
                parse_started_at,
                progress_callback_calls,
            )

        if self._clock() >= deadline:
            return self._interrupted_result(
                relative_path,
                JavaParseStatus.TIMED_OUT,
                "Java syntax analysis exceeded its time budget.",
                parse_started_at,
                progress_callback_calls,
            )

        if diagnostics_truncated:
            diagnostics.append(
                AnalysisDiagnostic(
                    code="java.diagnostics_truncated",
                    message=("The maximum number of syntax diagnostics for this file was reached."),
                    severity=DiagnosticSeverity.WARNING,
                )
            )

        status = (
            JavaParseStatus.SYNTAX_ERRORS if tree.root_node.has_error else JavaParseStatus.CLEAN
        )

        return JavaParseResult(
            status=status,
            tree=tree,
            diagnostics=tuple(diagnostics),
            syntax_error_count=error_count,
            elapsed_ms=(self._clock() - parse_started_at) * 1000,
            progress_callback_calls=progress_callback_calls,
        )

    def _collect_syntax_diagnostics(
        self,
        tree: Tree,
        source: bytes,
        relative_path: str,
        cancel_event: Event | None,
        deadline: float,
    ) -> tuple[list[AnalysisDiagnostic], int, bool]:
        """Walk the syntax tree and identify ERROR and MISSING nodes."""

        diagnostics: list[AnalysisDiagnostic] = []
        syntax_error_count = 0
        diagnostics_truncated = False
        stack = [tree.root_node]

        while stack:
            if cancel_event is not None and cancel_event.is_set():
                break

            if self._clock() >= deadline:
                break

            node = stack.pop()

            if node.is_error or node.is_missing:
                if len(diagnostics) >= self._max_diagnostics:
                    diagnostics_truncated = True
                    break

                location = self._node_location(
                    node,
                    source,
                    relative_path,
                )

                if node.is_missing:
                    code = "java.missing_token"
                    message = f"Expected Java syntax token '{node.type}'."
                else:
                    code = "java.syntax_error"
                    message = "Unrecognized or malformed Java syntax."

                diagnostics.append(
                    AnalysisDiagnostic(
                        code=code,
                        message=message,
                        severity=DiagnosticSeverity.ERROR,
                        source_location=location,
                        details={
                            "node_type": node.type,
                            "missing": node.is_missing,
                        },
                    )
                )
                syntax_error_count += 1

            stack.extend(reversed(node.children))

        return diagnostics, syntax_error_count, diagnostics_truncated

    @staticmethod
    def _node_location(
        node,
        source: bytes,
        relative_path: str,
    ) -> SourceLocation:
        """Convert Tree-sitter byte points to Kosha's one-based coordinates."""

        start_row, start_byte_column = node.start_point
        end_row, end_byte_column = node.end_point

        start_column = JavaParser._unicode_column(
            source,
            node.start_byte,
            start_byte_column,
        )
        end_column = JavaParser._unicode_column(
            source,
            node.end_byte,
            end_byte_column,
        )

        return SourceLocation(
            relative_path=relative_path,
            start_line=start_row + 1,
            end_line=end_row + 1,
            start_column=start_column,
            end_column=end_column,
            start_byte_offset=node.start_byte,
            end_byte_offset=node.end_byte,
        )

    @staticmethod
    def _unicode_column(
        source: bytes,
        byte_offset: int,
        byte_column: int,
    ) -> int:
        """Convert a UTF-8 byte column to a one-based Unicode character column."""

        line_start = byte_offset - byte_column
        prefix = source[line_start:byte_offset]
        return len(prefix.decode("utf-8")) + 1

    @staticmethod
    def _invalid_encoding_location(
        source: bytes,
        relative_path: str,
        error: UnicodeDecodeError,
    ) -> SourceLocation:
        """Create a byte-accurate location for invalid UTF-8."""

        start = error.start
        end = error.end
        start_line = source[:start].count(b"\n") + 1
        end_line = source[:end].count(b"\n") + 1

        return SourceLocation(
            relative_path=relative_path,
            start_line=start_line,
            end_line=end_line,
            start_byte_offset=start,
            end_byte_offset=end,
        )

    @staticmethod
    def _interruption_message(status: JavaParseStatus) -> str:
        """Return the user-safe message for an interrupted parse."""

        if status == JavaParseStatus.CANCELLED:
            return "Java source parsing was cancelled."

        return "Java source parsing exceeded its time budget."

    def _failure_result(
        self,
        relative_path: str,
        code: str,
        message: str,
        started_at: float,
    ) -> JavaParseResult:
        """Create a safe, non-sensitive file access failure result."""

        diagnostic = AnalysisDiagnostic(
            code=code,
            message=message,
            severity=DiagnosticSeverity.ERROR,
            details={"relative_path": relative_path},
        )

        return JavaParseResult(
            status=JavaParseStatus.FAILED,
            tree=None,
            diagnostics=(diagnostic,),
            syntax_error_count=0,
            elapsed_ms=(self._clock() - started_at) * 1000,
        )

    def _interrupted_result(
        self,
        relative_path: str,
        status: JavaParseStatus,
        message: str,
        started_at: float,
        progress_callback_calls: int = 0,
    ) -> JavaParseResult:
        """Create a timeout or cancellation result."""

        code = (
            "java.parse_cancelled" if status == JavaParseStatus.CANCELLED else "java.parse_timeout"
        )

        diagnostic = AnalysisDiagnostic(
            code=code,
            message=message,
            severity=DiagnosticSeverity.WARNING,
            details={"relative_path": relative_path},
        )

        return JavaParseResult(
            status=status,
            tree=None,
            diagnostics=(diagnostic,),
            syntax_error_count=0,
            elapsed_ms=(self._clock() - started_at) * 1000,
            progress_callback_calls=progress_callback_calls,
        )

    @staticmethod
    def _validate_relative_path(relative_path: str) -> tuple[str, ...]:
        """Reject absolute or traversing source paths."""

        if not relative_path or "\\" in relative_path:
            raise ValueError("Java source paths must be repository-relative.")

        posix_path = PurePosixPath(relative_path)
        windows_path = PureWindowsPath(relative_path)

        if (
            posix_path.is_absolute()
            or windows_path.is_absolute()
            or windows_path.drive
            or any(part in {"", ".", ".."} for part in relative_path.split("/"))
        ):
            raise ValueError("Java source paths must not escape the repository.")

        if posix_path.suffix.lower() != ".java":
            raise ValueError("The selected source file must have a .java extension.")

        return posix_path.parts

    @classmethod
    def _read_source_file(
        cls,
        repository_root: str | Path,
        relative_path: str,
        max_file_bytes: int,
    ) -> bytes:
        """Read a bounded source file without following symlink path components."""

        relative_parts = cls._validate_relative_path(relative_path)
        root = Path(repository_root).expanduser()

        try:
            root = root.resolve(strict=True)
        except (OSError, RuntimeError) as error:
            raise JavaSourceReadError(
                "java.repository_unavailable",
                "The selected repository directory is unavailable.",
            ) from error

        if not root.is_dir():
            raise JavaSourceReadError(
                "java.repository_not_directory",
                "The selected repository root is not a directory.",
            )

        directory_flag = getattr(os, "O_DIRECTORY", 0)
        no_follow_flag = getattr(os, "O_NOFOLLOW", 0)

        root_descriptor: int | None = None
        current_descriptor: int | None = None
        file_descriptor: int | None = None

        try:
            root_descriptor = os.open(
                root.anchor,
                os.O_RDONLY | directory_flag,
            )
            current_descriptor = root_descriptor

            for part in root.parts:
                if part == root.anchor:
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

            if not stat.S_ISREG(file_stat.st_mode):
                raise JavaSourceReadError(
                    "java.source_not_regular_file",
                    "The selected Java source is not a regular file.",
                )

            if file_stat.st_size > max_file_bytes:
                raise JavaSourceReadError(
                    "java.file_size_limit_exceeded",
                    "The Java source file exceeds the configured size limit.",
                )

            chunks: list[bytes] = []
            remaining = max_file_bytes + 1

            while remaining > 0:
                chunk = os.read(file_descriptor, min(remaining, 65_536))
                if not chunk:
                    break

                chunks.append(chunk)
                remaining -= len(chunk)

            source = b"".join(chunks)

            if len(source) > max_file_bytes:
                raise JavaSourceReadError(
                    "java.file_size_limit_exceeded",
                    "The Java source file exceeds the configured size limit.",
                )

            return source

        except JavaSourceReadError:
            raise
        except FileNotFoundError as error:
            raise JavaSourceReadError(
                "java.source_file_not_found",
                "The selected Java source file could not be found.",
            ) from error
        except PermissionError as error:
            raise JavaSourceReadError(
                "java.source_access_denied",
                "The selected Java source file cannot be read.",
            ) from error
        except OSError as error:
            raise JavaSourceReadError(
                "java.source_unavailable",
                "The selected Java source file could not be opened safely.",
            ) from error

        finally:
            if file_descriptor is not None:
                os.close(file_descriptor)

            if current_descriptor is not None and current_descriptor != root_descriptor:
                os.close(current_descriptor)

            if root_descriptor is not None:
                os.close(root_descriptor)
