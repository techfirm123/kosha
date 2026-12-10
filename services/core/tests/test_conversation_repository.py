"""Integration tests for conversation SQLite persistence."""

from pathlib import Path

import pytest

from kosha_core.conversations.errors import (
    ConversationArchivedError,
    ConversationValidationError,
)
from kosha_core.conversations.models import MessageRole, MessageStatus
from kosha_core.conversations.service import ConversationService
from kosha_core.persistence.database import Database
from kosha_core.persistence.repositories.conversations import (
    ConversationRepository,
)


@pytest.fixture
def database(tmp_path: Path) -> Database:
    database = Database(tmp_path / "database" / "kosha.sqlite3")
    database.initialize()
    return database


@pytest.fixture
def service(database: Database) -> ConversationService:
    return ConversationService(ConversationRepository(database))


def test_conversation_migration_is_applied(database: Database) -> None:
    with database.connection() as connection:
        rows = connection.execute(
            """
            SELECT version, name
            FROM schema_migrations
            ORDER BY version
            """
        ).fetchall()

        tables = {
            row["name"]
            for row in connection.execute(
                """
                SELECT name
                FROM sqlite_master
                WHERE type = 'table'
                """
            ).fetchall()
        }

    assert any(row["version"] == 2 for row in rows)
    assert any(
    row["version"] == 2 and row["name"] == "conversations"
    for row in rows
)
    assert "conversations" in tables
    assert "conversation_messages" in tables


def test_create_conversation_and_list(
    service: ConversationService,
) -> None:
    created = service.create()

    assert created.id
    assert created.title == "New conversation"
    assert created.archived is False
    assert created.message_count == 0
    assert created.last_message_at is None

    items, total = service.list()

    assert total == 1
    assert items == (created,)


def test_create_conversation_trims_title(
    service: ConversationService,
) -> None:
    created = service.create("  Architecture discussion  ")

    assert created.title == "Architecture discussion"


def test_conversation_lifecycle(
    service: ConversationService,
) -> None:
    created = service.create("Initial title")

    renamed = service.rename(
        created.id,
        "Updated title",
    )

    assert renamed.title == "Updated title"

    archived = service.set_archived(created.id, True)

    assert archived.archived is True
    assert archived.archived_at is not None
    assert service.list()[1] == 0

    archived_items, archived_total = service.list(
        include_archived=True,
    )

    assert archived_total == 1
    assert archived_items[0].id == created.id

    restored = service.set_archived(created.id, False)

    assert restored.archived is False
    assert restored.archived_at is None
    assert service.list()[1] == 1


def test_message_creation_and_state_transitions(
    service: ConversationService,
) -> None:
    conversation = service.create()

    user_message = service.append_message(
        conversation.id,
        role=MessageRole.USER,
        content="Explain dependency injection.",
    )

    assistant_message = service.append_message(
        conversation.id,
        role=MessageRole.ASSISTANT,
        content="",
        provider="ollama",
        model="qwen3:14b",
    )

    assert user_message.sequence == 1
    assert user_message.status == MessageStatus.COMPLETED

    assert assistant_message.sequence == 2
    assert assistant_message.status == MessageStatus.PENDING
    assert assistant_message.finished_at is None

    streaming = service.update_message(
        assistant_message.id,
        content="",
        status=MessageStatus.STREAMING,
    )

    assert streaming.status == MessageStatus.STREAMING
    assert streaming.finished_at is None

    streaming = service.update_message(
        assistant_message.id,
        content="Dependency injection is ",
        status=MessageStatus.STREAMING,
    )

    assert streaming.content == "Dependency injection is "

    completed = service.update_message(
        assistant_message.id,
        content="Dependency injection is a technique for supplying dependencies.",
        status=MessageStatus.COMPLETED,
    )

    assert completed.status == MessageStatus.COMPLETED
    assert completed.finished_at is not None
    assert completed.provider == "ollama"
    assert completed.model == "qwen3:14b"

    updated_conversation = service.get(conversation.id)

    assert updated_conversation.message_count == 2
    assert updated_conversation.last_message_at is not None


def test_message_sequence_and_pagination(
    service: ConversationService,
) -> None:
    conversation = service.create()

    for index in range(3):
        service.append_message(
            conversation.id,
            role=MessageRole.USER,
            content=f"Message {index + 1}",
        )

    latest_page = service.list_messages(
        conversation.id,
        limit=2,
    )

    assert [message.sequence for message in latest_page] == [2, 3]

    earlier_page = service.list_messages(
        conversation.id,
        limit=2,
        before_sequence=2,
    )

    assert [message.sequence for message in earlier_page] == [1]


def test_archived_conversation_rejects_new_messages(
    service: ConversationService,
) -> None:
    conversation = service.create()
    service.set_archived(conversation.id, True)

    with pytest.raises(ConversationArchivedError):
        service.append_message(
            conversation.id,
            role=MessageRole.USER,
            content="This should be rejected.",
        )


def test_delete_cascades_to_messages(
    service: ConversationService,
    database: Database,
) -> None:
    conversation = service.create()

    service.append_message(
        conversation.id,
        role=MessageRole.USER,
        content="Delete this conversation.",
    )

    assert service.delete(conversation.id) is True
    assert service.delete(conversation.id) is False

    with database.connection() as connection:
        count = connection.execute(
            """
            SELECT COUNT(*)
            FROM conversation_messages
            WHERE conversation_id = ?
            """,
            (conversation.id,),
        ).fetchone()[0]

    assert count == 0


def test_terminal_message_cannot_return_to_streaming(
    service: ConversationService,
) -> None:
    conversation = service.create()

    message = service.append_message(
        conversation.id,
        role=MessageRole.ASSISTANT,
        content="Complete answer.",
        status=MessageStatus.COMPLETED,
    )

    with pytest.raises(ConversationValidationError, match="Cannot transition"):
        service.update_message(
            message.id,
            content="Changed answer.",
            status=MessageStatus.STREAMING,
        )


def test_failed_message_requires_error_code(
    service: ConversationService,
) -> None:
    conversation = service.create()

    message = service.append_message(
        conversation.id,
        role=MessageRole.ASSISTANT,
        content="",
    )

    with pytest.raises(
        ConversationValidationError,
        match="error code",
    ):
        service.update_message(
            message.id,
            content="",
            status=MessageStatus.FAILED,
            error_code="   ",
        )


def test_invalid_conversation_title_is_rejected(
    service: ConversationService,
) -> None:
    with pytest.raises(ConversationValidationError):
        service.create("   ")

    with pytest.raises(ConversationValidationError):
        service.create("x" * 121)


def test_invalid_identifier_is_rejected(
    service: ConversationService,
) -> None:
    with pytest.raises(ConversationValidationError):
        service.get("not-a-uuid")
