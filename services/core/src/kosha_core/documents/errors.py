"""Domain errors for document management."""


class DocumentError(RuntimeError):
    """Base error for document operations."""


class DocumentAlreadyExistsError(DocumentError):
    """Raised when identical document content already exists."""


class DocumentNotFoundError(DocumentError):
    """Raised when a requested document does not exist."""


class DocumentRepositoryError(DocumentError):
    """Raised when document metadata cannot be persisted or retrieved."""


class DocumentStorageError(DocumentError):
    """Raised when managed document storage cannot be accessed safely."""


class DocumentSourceError(DocumentStorageError):
    """Raised when a selected source file cannot be imported safely."""


class UnsupportedDocumentTypeError(DocumentSourceError):
    """Raised when a source file has an unsupported document extension."""


class DocumentTooLargeError(DocumentSourceError):
    """Raised when a source file exceeds the configured import limit."""


class DocumentImportError(DocumentError):
    """Raised when an import fails and its stored copy cannot be cleaned up."""
