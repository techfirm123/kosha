"""Conversation domain errors."""


class ConversationError(RuntimeError):
    """Base exception for conversation operations."""


class ConversationNotFoundError(ConversationError):
    """Raised when a conversation does not exist."""


class ConversationMessageNotFoundError(ConversationError):
    """Raised when a conversation message does not exist."""


class ConversationArchivedError(ConversationError):
    """Raised when attempting to append to an archived conversation."""


class ConversationValidationError(ConversationError, ValueError):
    """Raised when conversation input violates domain rules."""


class ConversationRepositoryError(ConversationError):
    """Raised when conversation persistence fails."""
