"""A bounded, standard-library .gitignore pattern matcher."""

from dataclasses import dataclass
from fnmatch import fnmatchcase
from functools import cache, lru_cache
from pathlib import PurePosixPath


@dataclass(frozen=True, slots=True)
class IgnoreRule:
    """One parsed ignore rule relative to its containing .gitignore file."""

    base_parts: tuple[str, ...]
    pattern: str
    pattern_parts: tuple[str, ...]
    negated: bool
    directory_only: bool
    anchored: bool
    has_slash: bool

    def matches(self, path: PurePosixPath, is_directory: bool) -> bool:
        """Return whether this rule matches a repository-relative path."""

        path_parts = path.parts

        if path_parts[: len(self.base_parts)] != self.base_parts:
            return False

        relative_parts = path_parts[len(self.base_parts) :]

        if not relative_parts:
            return False

        if self.directory_only and not is_directory:
            candidate_parts = relative_parts[:-1]
        else:
            candidate_parts = relative_parts

        if not candidate_parts:
            return False

        if not self.anchored and not self.has_slash:
            return any(fnmatchcase(part, self.pattern) for part in candidate_parts)

        prefixes = tuple(candidate_parts[:index] for index in range(1, len(candidate_parts) + 1))

        return any(_glob_matches(self.pattern_parts, prefix) for prefix in prefixes)


@lru_cache(maxsize=4096)
def _glob_matches(pattern_parts: tuple[str, ...], path_parts: tuple[str, ...]) -> bool:
    """Match path segments, with ** matching zero or more segments."""

    @cache
    def match(pattern_index: int, path_index: int) -> bool:
        if pattern_index == len(pattern_parts):
            return path_index == len(path_parts)

        pattern_part = pattern_parts[pattern_index]

        if pattern_part == "**":
            if match(pattern_index + 1, path_index):
                return True

            return path_index < len(path_parts) and match(pattern_index, path_index + 1)

        return (
            path_index < len(path_parts)
            and fnmatchcase(path_parts[path_index], pattern_part)
            and match(pattern_index + 1, path_index + 1)
        )

    return match(0, 0)


def parse_gitignore(contents: str, base_directory: str) -> tuple[IgnoreRule, ...]:
    """Parse supported .gitignore lines from one repository directory."""

    base_parts = () if base_directory == "." else PurePosixPath(base_directory).parts

    rules: list[IgnoreRule] = []

    for raw_line in contents.splitlines():
        line = raw_line.rstrip()

        if not line:
            continue

        if line.startswith(r"\#"):
            line = line[1:]
        elif line.startswith("#"):
            continue

        negated = False

        if line.startswith(r"\!"):
            line = line[1:]
        elif line.startswith("!"):
            negated = True
            line = line[1:]

        if not line:
            continue

        directory_only = line.endswith("/")
        if directory_only:
            line = line.rstrip("/")

        anchored = line.startswith("/")
        if anchored:
            line = line.lstrip("/")

        if not line:
            continue

        rules.append(
            IgnoreRule(
                base_parts=base_parts,
                pattern=line,
                pattern_parts=tuple(line.split("/")),
                negated=negated,
                directory_only=directory_only,
                anchored=anchored,
                has_slash="/" in line,
            )
        )

    return tuple(rules)


def is_ignored(
    path: PurePosixPath,
    is_directory: bool,
    rules: tuple[IgnoreRule, ...],
) -> bool:
    """Apply matching rules in order; the last matching rule takes precedence."""

    ignored = False

    for rule in rules:
        if rule.matches(path, is_directory):
            ignored = not rule.negated

    return ignored
