"""Conversation lifecycle, message retrieval and chat streaming endpoints."""

import json
from collections.abc import AsyncIterator

from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from kosha_core.ai.providers.base import AIProvider
from kosha_core.conversations.chat import (
    MAX_CHAT_INPUT_CHARACTERS,
    ConversationChatService,
)
from kosha_core.conversations.errors import (
    ConversationArchivedError,
    ConversationNotFoundError,
    ConversationValidationError,
)
from kosha_core.conversations.models import (
    Conversation,
    MessageRole,
    MessageStatus,
)
from kosha_core.conversations.service import ConversationService
from kosha_core.persistence.repositories.conversations import (
    ConversationRepository,
)

router = APIRouter(
    prefix="/conversations",
    tags=["Conversations"],
)


class CreateConversationRequest(BaseModel):
    """Request body for creating a conversation."""

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, max_length=120)

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str | None) -> str | None:
        if value is None:
            return None

        normalized = value.strip()

        if not normalized:
            raise ValueError("Conversation title must not be empty.")

        return normalized


class RenameConversationRequest(BaseModel):
    """Request body for renaming a conversation."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=120)

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str) -> str:
        normalized = value.strip()

        if not normalized:
            raise ValueError("Conversation title must not be empty.")

        return normalized


class SendConversationMessageRequest(BaseModel):
    """Request body for a user message and streamed assistant response."""

    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=1, max_length=MAX_CHAT_INPUT_CHARACTERS)
    model: str = Field(min_length=1, max_length=160)

    @field_validator("content")
    @classmethod
    def validate_content(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Message content must not be empty.")

        return value

    @field_validator("model")
    @classmethod
    def validate_model(cls, value: str) -> str:
        normalized = value.strip()

        if not normalized:
            raise ValueError("A model must be selected.")

        return normalized


class ConversationResponse(BaseModel):
    """Public conversation representation."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    title: str
    created_at: str
    updated_at: str
    archived_at: str | None
    archived: bool
    message_count: int
    last_message_at: str | None


class ConversationListResponse(BaseModel):
    """Paginated conversation list."""

    items: list[ConversationResponse]
    total: int
    limit: int
    offset: int


class ConversationMessageResponse(BaseModel):
    """Public conversation message representation."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    conversation_id: str
    sequence: int
    role: MessageRole
    content: str
    status: MessageStatus
    provider: str | None
    model: str | None
    error_code: str | None
    created_at: str
    updated_at: str
    finished_at: str | None


class ConversationMessageListResponse(BaseModel):
    """Paginated messages, ordered from oldest to newest."""

    items: list[ConversationMessageResponse]
    next_before_sequence: int | None


def _get_service(request: Request) -> ConversationService:
    database = request.app.state.database

    if database is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "database_unavailable",
                "message": "Persistent conversation storage is not configured.",
            },
        )

    return ConversationService(ConversationRepository(database))


def _get_provider(request: Request) -> AIProvider:
    provider = getattr(request.app.state, "ai_provider", None)

    if provider is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "ai_provider_unavailable",
                "message": "The AI provider is not initialized.",
            },
        )

    return provider


def _raise_conversation_not_found(error: ConversationNotFoundError) -> None:
    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail={
            "code": "conversation_not_found",
            "message": str(error),
        },
    ) from error


def _raise_conversation_archived(error: ConversationArchivedError) -> None:
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={
            "code": "conversation_archived",
            "message": str(error),
        },
    ) from error


def _raise_validation_error(error: ConversationValidationError) -> None:
    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail={
            "code": "conversation_validation_error",
            "message": str(error),
        },
    ) from error


def _encode_stream_event(event: dict[str, object]) -> str:
    """Encode one NDJSON event without escaping Unicode characters."""

    return (
        json.dumps(
            event,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        + "\n"
    )


async def _encode_stream(
    events: AsyncIterator[dict[str, object]],
) -> AsyncIterator[str]:
    async for event in events:
        yield _encode_stream_event(event)


@router.get(
    "",
    response_model=ConversationListResponse,
)
def list_conversations(
    request: Request,
    include_archived: bool = False,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> ConversationListResponse:
    """List conversations, excluding archived entries by default."""

    service = _get_service(request)

    try:
        items, total = service.list(
            include_archived=include_archived,
            limit=limit,
            offset=offset,
        )
    except ConversationValidationError as error:
        _raise_validation_error(error)

    return ConversationListResponse(
        items=list(items),
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post(
    "",
    response_model=ConversationResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_conversation(
    request: Request,
    payload: CreateConversationRequest | None = None,
) -> Conversation:
    """Create a new conversation, optionally with a supplied title."""

    service = _get_service(request)

    try:
        title = payload.title if payload is not None else None
        return service.create(title)
    except ConversationValidationError as error:
        _raise_validation_error(error)


@router.post(
    "/{conversation_id}/messages/stream",
    response_model=None,
)
async def stream_conversation_message(
    conversation_id: str,
    payload: SendConversationMessageRequest,
    request: Request,
) -> StreamingResponse:
    """Persist a user message and stream the assistant response as NDJSON."""

    conversations = _get_service(request)
    provider = _get_provider(request)
    chat_service = ConversationChatService(conversations, provider)

    try:
        turn = await chat_service.prepare_turn(
            conversation_id,
            content=payload.content,
            model=payload.model,
        )
    except ConversationNotFoundError as error:
        _raise_conversation_not_found(error)
    except ConversationArchivedError as error:
        _raise_conversation_archived(error)
    except ConversationValidationError as error:
        _raise_validation_error(error)

    return StreamingResponse(
        _encode_stream(chat_service.stream_turn(turn)),
        media_type="application/x-ndjson",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get(
    "/{conversation_id}",
    response_model=ConversationResponse,
)
def get_conversation(
    conversation_id: str,
    request: Request,
) -> Conversation:
    """Retrieve conversation metadata."""

    service = _get_service(request)

    try:
        return service.get(conversation_id)
    except ConversationNotFoundError as error:
        _raise_conversation_not_found(error)
    except ConversationValidationError as error:
        _raise_validation_error(error)


@router.patch(
    "/{conversation_id}/title",
    response_model=ConversationResponse,
)
def rename_conversation(
    conversation_id: str,
    payload: RenameConversationRequest,
    request: Request,
) -> Conversation:
    """Rename a conversation."""

    service = _get_service(request)

    try:
        return service.rename(
            conversation_id,
            payload.title,
        )
    except ConversationNotFoundError as error:
        _raise_conversation_not_found(error)
    except ConversationValidationError as error:
        _raise_validation_error(error)


@router.post(
    "/{conversation_id}/archive",
    response_model=ConversationResponse,
)
def archive_conversation(
    conversation_id: str,
    request: Request,
) -> Conversation:
    """Archive a conversation without deleting its messages."""

    service = _get_service(request)

    try:
        return service.set_archived(conversation_id, True)
    except ConversationNotFoundError as error:
        _raise_conversation_not_found(error)
    except ConversationValidationError as error:
        _raise_validation_error(error)


@router.post(
    "/{conversation_id}/restore",
    response_model=ConversationResponse,
)
def restore_conversation(
    conversation_id: str,
    request: Request,
) -> Conversation:
    """Restore an archived conversation."""

    service = _get_service(request)

    try:
        return service.set_archived(conversation_id, False)
    except ConversationNotFoundError as error:
        _raise_conversation_not_found(error)
    except ConversationValidationError as error:
        _raise_validation_error(error)


@router.delete(
    "/{conversation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
def delete_conversation(
    conversation_id: str,
    request: Request,
) -> Response:
    """Permanently delete a conversation and its messages."""

    service = _get_service(request)

    try:
        deleted = service.delete(conversation_id)
    except ConversationValidationError as error:
        _raise_validation_error(error)

    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "conversation_not_found",
                "message": "Conversation does not exist.",
            },
        )

    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/{conversation_id}/messages",
    response_model=ConversationMessageListResponse,
)
def list_conversation_messages(
    conversation_id: str,
    request: Request,
    limit: int = Query(default=50, ge=1, le=100),
    before_sequence: int | None = Query(default=None, ge=1),
) -> ConversationMessageListResponse:
    """Retrieve a page of messages in chronological display order."""

    service = _get_service(request)

    try:
        items = service.list_messages(
            conversation_id,
            limit=limit,
            before_sequence=before_sequence,
        )
    except ConversationNotFoundError as error:
        _raise_conversation_not_found(error)
    except ConversationValidationError as error:
        _raise_validation_error(error)

    next_before_sequence = items[0].sequence if len(items) == limit else None

    return ConversationMessageListResponse(
        items=list(items),
        next_before_sequence=next_before_sequence,
    )
