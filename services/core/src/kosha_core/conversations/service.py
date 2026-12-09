"""Application service for Kosha conversations."""

from __future__ import annotations

from uuid import UUID

from kosha_core.conversations.errors import (
    ConversationMessageNotFoundError,
    ConversationNotFoundError,
    ConversationValidationError,
)
from kosha_core.conversations.models import (
    Conversation,
    ConversationMessage,
    MessageRole,
    MessageStatus,
)
from kosha_core.persistence.repositories.conversations import (
    ConversationRepository,
)

DEFAULT_CONVERSATION_TITLE = "New conversation"
MAX_TITLE_LENGTH = 120
MAX_MESSAGE_LENGTH = 1_048_576

MAX_PROVIDER_LENGTH = 80
MAX_MODEL_LENGTH = 160
MAX_ERROR_CODE_LENGTH = 120


class ConversationService:
    """Enforces conversation and message domain rules."""

    def __init__(self, repository: ConversationRepository) -> None:
        self._repository = repository

    def create(self, title: str | None = None) -> Conversation:
        normalized_title = (
            DEFAULT_CONVERSATION_TITLE if title is None else self._validate_title(title)
        )
        return self._repository.create(normalized_title)

    def list(
        self,
        *,
        include_archived: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[tuple[Conversation, ...], int]:
        if not 1 <= limit <= 100:
            raise ConversationValidationError("Conversation page size must be between 1 and 100.")

        if offset < 0:
            raise ConversationValidationError("Conversation offset cannot be negative.")

        return self._repository.list(
            include_archived=include_archived,
            limit=limit,
            offset=offset,
        )

    def get(self, conversation_id: str) -> Conversation:
        normalized_id = self._validate_id(conversation_id)
        conversation = self._repository.get(normalized_id)

        if conversation is None:
            raise ConversationNotFoundError("Conversation does not exist.")

        return conversation

    def rename(
        self,
        conversation_id: str,
        title: str,
    ) -> Conversation:
        normalized_id = self._validate_id(conversation_id)
        normalized_title = self._validate_title(title)

        conversation = self._repository.rename(
            normalized_id,
            normalized_title,
        )

        if conversation is None:
            raise ConversationNotFoundError("Conversation does not exist.")

        return conversation

    def set_archived(
        self,
        conversation_id: str,
        archived: bool,
    ) -> Conversation:
        normalized_id = self._validate_id(conversation_id)

        conversation = self._repository.set_archived(
            normalized_id,
            archived,
        )

        if conversation is None:
            raise ConversationNotFoundError("Conversation does not exist.")

        return conversation

    def delete(self, conversation_id: str) -> bool:
        normalized_id = self._validate_id(conversation_id)
        return self._repository.delete(normalized_id)

    def list_messages(
        self,
        conversation_id: str,
        *,
        limit: int = 50,
        before_sequence: int | None = None,
    ) -> tuple[ConversationMessage, ...]:
        normalized_id = self._validate_id(conversation_id)

        if not 1 <= limit <= 100:
            raise ConversationValidationError("Message page size must be between 1 and 100.")

        if before_sequence is not None and before_sequence < 1:
            raise ConversationValidationError("Message sequence cursor must be positive.")

        self.get(normalized_id)

        return self._repository.list_messages(
            normalized_id,
            limit=limit,
            before_sequence=before_sequence,
        )

    def append_message(
        self,
        conversation_id: str,
        *,
        role: MessageRole,
        content: str,
        status: MessageStatus | None = None,
        provider: str | None = None,
        model: str | None = None,
        error_code: str | None = None,
    ) -> ConversationMessage:
        normalized_id = self._validate_id(conversation_id)
        normalized_role = self._validate_role(role)

        normalized_status = (
            self._initial_status(normalized_role)
            if status is None
            else self._validate_status(status)
        )

        allow_empty = (
            normalized_role == MessageRole.ASSISTANT and normalized_status == MessageStatus.PENDING
        )
        normalized_content = self._validate_content(
            content,
            allow_empty=allow_empty,
        )

        normalized_error_code = self._validate_optional_metadata(
            error_code,
            MAX_ERROR_CODE_LENGTH,
            "error code",
        )

        if normalized_role in {MessageRole.USER, MessageRole.SYSTEM}:
            if normalized_status != MessageStatus.COMPLETED:
                raise ConversationValidationError(
                    "User and system messages must be completed when created."
                )

        if normalized_role == MessageRole.ASSISTANT:
            if normalized_status not in {
                MessageStatus.PENDING,
                MessageStatus.COMPLETED,
            }:
                raise ConversationValidationError(
                    "Assistant messages must start pending or completed."
                )

        if normalized_status == MessageStatus.FAILED and not normalized_error_code:
            raise ConversationValidationError("Failed messages require an error code.")

        return self._repository.create_message(
            normalized_id,
            role=normalized_role,
            content=normalized_content,
            status=normalized_status,
            provider=self._validate_optional_metadata(
                provider,
                MAX_PROVIDER_LENGTH,
                "provider",
            ),
            model=self._validate_optional_metadata(
                model,
                MAX_MODEL_LENGTH,
                "model",
            ),
            error_code=normalized_error_code,
        )

    def update_message(
        self,
        message_id: str,
        *,
        content: str,
        status: MessageStatus,
        provider: str | None = None,
        model: str | None = None,
        error_code: str | None = None,
    ) -> ConversationMessage:
        normalized_message_id = self._validate_id(message_id)
        normalized_content = self._validate_content(
            content,
            allow_empty=True,
        )
        normalized_status = self._validate_status(status)

        existing = self._repository.get_message(normalized_message_id)

        if existing is None:
            raise ConversationMessageNotFoundError("Conversation message does not exist.")

        if existing.role != MessageRole.ASSISTANT:
            raise ConversationValidationError(
                "Only assistant messages can transition during generation."
            )

        allowed_transitions = {
            MessageStatus.PENDING: {
                MessageStatus.STREAMING,
                MessageStatus.COMPLETED,
                MessageStatus.FAILED,
                MessageStatus.CANCELLED,
            },
            MessageStatus.STREAMING: {
                MessageStatus.STREAMING,
                MessageStatus.COMPLETED,
                MessageStatus.FAILED,
                MessageStatus.CANCELLED,
            },
        }

        if normalized_status not in allowed_transitions.get(
            existing.status,
            set(),
        ):
            raise ConversationValidationError(
                f"Cannot transition message from "
                f"{existing.status.value} to {normalized_status.value}."
            )

        normalized_error_code = self._validate_optional_metadata(
            error_code,
            MAX_ERROR_CODE_LENGTH,
            "error code",
        )

        if normalized_status == MessageStatus.FAILED and not normalized_error_code:
            raise ConversationValidationError("Failed messages require an error code.")

        updated = self._repository.update_message(
            normalized_message_id,
            content=normalized_content,
            status=normalized_status,
            provider=self._validate_optional_metadata(
                provider,
                MAX_PROVIDER_LENGTH,
                "provider",
            ),
            model=self._validate_optional_metadata(
                model,
                MAX_MODEL_LENGTH,
                "model",
            ),
            error_code=normalized_error_code,
        )

        if updated is None:
            raise ConversationMessageNotFoundError("Conversation message does not exist.")

        return updated

    @staticmethod
    def _validate_id(value: str) -> str:
        if not isinstance(value, str):
            raise ConversationValidationError("Identifier must be a UUID.")

        try:
            return str(UUID(value))
        except ValueError as error:
            raise ConversationValidationError("Identifier must be a valid UUID.") from error

    @staticmethod
    def _validate_title(value: str) -> str:
        if not isinstance(value, str):
            raise ConversationValidationError("Conversation title must be a string.")

        normalized = value.strip()

        if not normalized:
            raise ConversationValidationError("Conversation title must not be empty.")

        if len(normalized) > MAX_TITLE_LENGTH:
            raise ConversationValidationError(
                f"Conversation title cannot exceed {MAX_TITLE_LENGTH} characters."
            )

        return normalized

    @staticmethod
    def _validate_content(
        value: str,
        *,
        allow_empty: bool = False,
    ) -> str:
        if not isinstance(value, str):
            raise ConversationValidationError("Message content must be a string.")

        if not allow_empty and not value.strip():
            raise ConversationValidationError("Message content must not be empty.")

        if len(value) > MAX_MESSAGE_LENGTH:
            raise ConversationValidationError("Message content exceeds the maximum allowed size.")

        return value

    @staticmethod
    def _validate_role(value: MessageRole) -> MessageRole:
        try:
            return MessageRole(value)
        except (TypeError, ValueError) as error:
            raise ConversationValidationError("Unsupported conversation message role.") from error

    @staticmethod
    def _validate_status(value: MessageStatus) -> MessageStatus:
        try:
            return MessageStatus(value)
        except (TypeError, ValueError) as error:
            raise ConversationValidationError("Unsupported conversation message status.") from error

    @staticmethod
    def _initial_status(role: MessageRole) -> MessageStatus:
        if role == MessageRole.ASSISTANT:
            return MessageStatus.PENDING

        return MessageStatus.COMPLETED

    @staticmethod
    def _validate_optional_metadata(
        value: str | None,
        max_length: int,
        field_name: str,
    ) -> str | None:
        if value is None:
            return None

        if not isinstance(value, str):
            raise ConversationValidationError(f"Message {field_name} must be a string.")

        normalized = value.strip()

        if not normalized:
            return None

        if len(normalized) > max_length:
            raise ConversationValidationError(
                f"Message {field_name} cannot exceed {max_length} characters."
            )

        return normalized
