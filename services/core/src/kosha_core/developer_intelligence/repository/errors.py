"""Domain errors raised during safe repository intake."""


class RepositoryIntakeError(Exception):
    """Base class for repository intake failures."""


class RepositoryPathError(RepositoryIntakeError):
    """The supplied repository path is invalid."""


class RepositoryNotFoundError(RepositoryIntakeError):
    """The selected repository directory does not exist."""


class RepositoryNotDirectoryError(RepositoryIntakeError):
    """The selected path exists but is not a directory."""


class RepositoryAccessError(RepositoryIntakeError):
    """The selected repository cannot be read."""
