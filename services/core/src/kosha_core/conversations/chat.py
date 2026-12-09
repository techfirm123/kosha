"""Application orchestration for persistent AI conversation turns."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass

from kosha_core.ai.providers.base import (
    AIProvider,
    AIProviderError,
    AIProviderResponseError,
    AIProviderTimeoutError,
    AIProviderUnavailableError,
    ChatMessage,
    ChatRole,
)
from kosha_core.conversations.errors import (
    ConversationArchivedError,
    ConversationValidationError,
)
from kosha_core.conversations.models import (
    ConversationMessage,
    MessageRole,
    MessageStatus,
)
from kosha_core.conversations.service import (
    MAX_MESSAGE_LENGTH,
    ConversationService,
)

logger = logging.getLogger("kosha_core.conversations.chat")

MAX_CHAT_INPUT_CHARACTERS = 65_536
MAX_CONTEXT_MESSAGES = 100
MAX_CONTEXT_CHARACTERS = 200_000

PERSISTENCE_CHECKPOINT_CHARACTERS = 2_048
PERSISTENCE_CHECKPOINT_SECONDS = 1.0


@dataclass(frozen=True, slots=True)
class PreparedConversationTurn:
    """A persisted turn and the provider context prepared for generation."""

    conversation_id: str
    model: str
    provider_name: str
    user_message: ConversationMessage
    assistant_message: ConversationMessage
    messages: tuple[ChatMessage, ...]


class ConversationChatService:
    """Coordinates conversation persistence and provider streaming."""

    def __init__(
        self,
        conversations: ConversationService,
        provider: AIProvider,
    ) -> None:
        self._conversations = conversations
        self._provider = provider

    async def prepare_turn(
        self,
        conversation_id: str,
        *,
        content: str,
        model: str,
    ) -> PreparedConversationTurn:
        """Persist a new user turn and prepare its completed-message context."""

        normalized_model = model.strip()

        if not normalized_model:
            raise ConversationValidationError("A model must be selected.")

        if len(normalized_model) > 160:
            raise ConversationValidationError("Model name cannot exceed 160 characters.")

        if not isinstance(content, str) or not content.strip():
            raise ConversationValidationError("Message content must not be empty.")

        if len(content) > MAX_CHAT_INPUT_CHARACTERS:
            raise ConversationValidationError(
                f"Chat input cannot exceed {MAX_CHAT_INPUT_CHARACTERS} characters."
            )

        provider_name = self._provider.name.strip()

        if not provider_name or len(provider_name) > 80:
            raise ConversationValidationError("AI provider identifier is invalid.")

        conversation = await asyncio.to_thread(
            self._conversations.get,
            conversation_id,
        )

        if conversation.archived:
            raise ConversationArchivedError("Archived conversations cannot receive new messages.")

        user_message = await asyncio.to_thread(
            self._conversations.append_message,
            conversation_id,
            role=MessageRole.USER,
            content=content,
        )

        assistant_message = await asyncio.to_thread(
            self._conversations.append_message,
            conversation_id,
            role=MessageRole.ASSISTANT,
            content="",
            status=MessageStatus.PENDING,
            provider=provider_name,
            model=normalized_model,
        )

        history = await asyncio.to_thread(
            self._conversations.list_messages,
            conversation_id,
            limit=MAX_CONTEXT_MESSAGES,
        )

        messages = self._build_context(history)

        return PreparedConversationTurn(
            conversation_id=conversation_id,
            model=normalized_model,
            provider_name=provider_name,
            user_message=user_message,
            assistant_message=assistant_message,
            messages=messages,
        )

    async def stream_turn(
        self,
        turn: PreparedConversationTurn,
    ) -> AsyncIterator[dict[str, object]]:
        """Generate and persist an assistant response as stream events."""

        assistant_id = turn.assistant_message.id
        content_parts: list[str] = []
        content_length = 0
        pending_checkpoint_characters = 0
        last_checkpoint_at = time.monotonic()
        resolved_model = turn.model
        done_reason: str | None = None

        try:
            streaming_message = await asyncio.to_thread(
                self._conversations.update_message,
                assistant_id,
                content="",
                status=MessageStatus.STREAMING,
                provider=turn.provider_name,
                model=resolved_model,
            )

            yield {
                "type": "started",
                "conversation_id": turn.conversation_id,
                "user_message": self._serialize_message(turn.user_message),
                "assistant_message": self._serialize_message(streaming_message),
            }

            terminal_chunk_received = False

            async for chunk in self._provider.stream_chat(
                turn.model,
                turn.messages,
            ):
                if chunk.model and isinstance(chunk.model, str):
                    candidate_model = chunk.model.strip()

                    if candidate_model and len(candidate_model) <= 160:
                        resolved_model = candidate_model

                if chunk.content:
                    if not isinstance(chunk.content, str):
                        raise AIProviderResponseError("Provider returned non-text chat content.")

                    next_length = content_length + len(chunk.content)

                    if next_length > MAX_MESSAGE_LENGTH:
                        raise AIProviderResponseError(
                            "Provider response exceeded the maximum message size."
                        )

                    content_parts.append(chunk.content)
                    content_length = next_length
                    pending_checkpoint_characters += len(chunk.content)

                    yield {
                        "type": "delta",
                        "message_id": assistant_id,
                        "content": chunk.content,
                    }

                    elapsed = time.monotonic() - last_checkpoint_at

                    if (
                        pending_checkpoint_characters >= PERSISTENCE_CHECKPOINT_CHARACTERS
                        or elapsed >= PERSISTENCE_CHECKPOINT_SECONDS
                    ):
                        await asyncio.to_thread(
                            self._conversations.update_message,
                            assistant_id,
                            content="".join(content_parts),
                            status=MessageStatus.STREAMING,
                            provider=turn.provider_name,
                            model=resolved_model,
                        )

                        pending_checkpoint_characters = 0
                        last_checkpoint_at = time.monotonic()

                if chunk.done:
                    terminal_chunk_received = True
                    done_reason = chunk.done_reason
                    break

            if not terminal_chunk_received:
                raise AIProviderResponseError("Provider stream ended without a completion marker.")

            completed_message = await asyncio.to_thread(
                self._conversations.update_message,
                assistant_id,
                content="".join(content_parts),
                status=MessageStatus.COMPLETED,
                provider=turn.provider_name,
                model=resolved_model,
            )

            yield {
                "type": "completed",
                "message": self._serialize_message(completed_message),
                "done_reason": done_reason,
            }

        except asyncio.CancelledError:
            await self._mark_cancelled(
                assistant_id,
                content="".join(content_parts),
                provider=turn.provider_name,
                model=resolved_model,
            )
            raise

        except AIProviderError as error:
            yield await self._failure_event(
                turn,
                error=error,
                content="".join(content_parts),
                model=resolved_model,
            )

        except Exception as error:
            logger.exception(
                "Unexpected conversation generation failure.",
                extra={
                    "conversation_id": turn.conversation_id,
                    "assistant_message_id": assistant_id,
                    "provider": turn.provider_name,
                    "model": resolved_model,
                },
            )

            yield await self._failure_event(
                turn,
                error=error,
                content="".join(content_parts),
                model=resolved_model,
            )

    async def _failure_event(
        self,
        turn: PreparedConversationTurn,
        *,
        error: Exception,
        content: str,
        model: str,
    ) -> dict[str, object]:
        """Persist a failed assistant message and return a safe error event."""

        error_code, public_message = self._public_error(error)
        failed_message: ConversationMessage | None = None

        try:
            failed_message = await asyncio.to_thread(
                self._conversations.update_message,
                turn.assistant_message.id,
                content=content,
                status=MessageStatus.FAILED,
                provider=turn.provider_name,
                model=model,
                error_code=error_code,
            )
        except Exception:
            logger.exception(
                "Unable to persist failed conversation message.",
                extra={
                    "conversation_id": turn.conversation_id,
                    "assistant_message_id": turn.assistant_message.id,
                },
            )

        return {
            "type": "error",
            "message_id": turn.assistant_message.id,
            "error": {
                "code": error_code,
                "message": public_message,
            },
            "message": (
                self._serialize_message(failed_message) if failed_message is not None else None
            ),
        }

    async def _mark_cancelled(
        self,
        message_id: str,
        *,
        content: str,
        provider: str,
        model: str,
    ) -> None:
        """Persist cancellation even when the request task is being cancelled."""

        try:
            await asyncio.shield(
                asyncio.to_thread(
                    self._conversations.update_message,
                    message_id,
                    content=content,
                    status=MessageStatus.CANCELLED,
                    provider=provider,
                    model=model,
                )
            )
        except Exception:
            logger.exception(
                "Unable to persist cancelled conversation message.",
                extra={"assistant_message_id": message_id},
            )

    @staticmethod
    def _public_error(error: Exception) -> tuple[str, str]:
        """Map provider failures to stable, non-sensitive public errors."""

        if isinstance(error, AIProviderTimeoutError):
            return (
                "provider_timeout",
                "The model took too long to respond. Please try again.",
            )

        if isinstance(error, AIProviderUnavailableError):
            return (
                "provider_unavailable",
                "The local AI runtime is unavailable. Check that Ollama is running.",
            )

        if isinstance(error, AIProviderResponseError):
            return (
                "provider_response_error",
                "The local AI runtime returned an invalid response.",
            )

        if isinstance(error, AIProviderError):
            return (
                "provider_error",
                "The AI provider could not complete the response.",
            )

        return (
            "generation_failed",
            "Kosha could not complete this response.",
        )

    @staticmethod
    def _build_context(
        history: tuple[ConversationMessage, ...],
    ) -> tuple[ChatMessage, ...]:
        """Use the most recent completed messages within bounded context limits."""

        selected: list[ChatMessage] = []
        total_characters = 0

        for message in reversed(history):
            if message.status != MessageStatus.COMPLETED:
                continue

            if message.role not in {
                MessageRole.SYSTEM,
                MessageRole.USER,
                MessageRole.ASSISTANT,
                MessageRole.TOOL,
            }:
                continue

            message_length = len(message.content)

            if total_characters + message_length > MAX_CONTEXT_CHARACTERS:
                break

            selected.append(
                ChatMessage(
                    role=ChatRole(message.role.value),
                    content=message.content,
                )
            )
            total_characters += message_length

            if len(selected) >= MAX_CONTEXT_MESSAGES:
                break

        selected.reverse()
        return tuple(selected)

    @staticmethod
    def _serialize_message(
        message: ConversationMessage,
    ) -> dict[str, object]:
        """Convert a persisted message into its public API representation."""

        return {
            "id": message.id,
            "conversation_id": message.conversation_id,
            "sequence": message.sequence,
            "role": message.role.value,
            "content": message.content,
            "status": message.status.value,
            "provider": message.provider,
            "model": message.model,
            "error_code": message.error_code,
            "created_at": message.created_at,
            "updated_at": message.updated_at,
            "finished_at": message.finished_at,
        }
