"""SQLite repository for conversations and their messages."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from uuid import uuid4

from kosha_core.conversations.errors import (
    ConversationArchivedError,
    ConversationNotFoundError,
    ConversationRepositoryError,
)
from kosha_core.conversations.models import (
    Conversation,
    ConversationMessage,
    MessageRole,
    MessageStatus,
)
from kosha_core.persistence.database import Database, DatabaseError

CONVERSATION_SELECT = """
    SELECT
        c.id,
        c.title,
        c.created_at,
        c.updated_at,
        c.archived_at,
        (
            SELECT COUNT(*)
            FROM conversation_messages AS m
            WHERE m.conversation_id = c.id
        ) AS message_count,
        (
            SELECT MAX(m.created_at)
            FROM conversation_messages AS m
            WHERE m.conversation_id = c.id
        ) AS last_message_at
    FROM conversations AS c
"""


def _utc_timestamp() -> str:
    return datetime.now(UTC).isoformat()


class ConversationRepository:
    """Provides atomic access to conversations and conversation messages."""

    def __init__(self, database: Database) -> None:
        self._database = database

    def create(self, title: str) -> Conversation:
        conversation_id = str(uuid4())
        timestamp = _utc_timestamp()

        try:
            with self._database.transaction() as connection:
                connection.execute(
                    """
                    INSERT INTO conversations (
                        id,
                        title,
                        created_at,
                        updated_at
                    )
                    VALUES (?, ?, ?, ?)
                    """,
                    (
                        conversation_id,
                        title,
                        timestamp,
                        timestamp,
                    ),
                )
        except (DatabaseError, sqlite3.Error) as error:
            raise ConversationRepositoryError("Cannot create conversation.") from error

        conversation = self.get(conversation_id)

        if conversation is None:
            raise ConversationRepositoryError("Created conversation could not be retrieved.")

        return conversation

    def list(
        self,
        *,
        include_archived: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[tuple[Conversation, ...], int]:
        archive_filter = (
            "c.archived_at IS NOT NULL" if include_archived else "c.archived_at IS NULL"
        )

        try:
            with self._database.connection() as connection:
                total = connection.execute(
                    f"""
                    SELECT COUNT(*)
                    FROM conversations AS c
                    WHERE {archive_filter}
                    """
                ).fetchone()[0]

                rows = connection.execute(
                    f"""
                    {CONVERSATION_SELECT}
                    WHERE {archive_filter}
                    ORDER BY c.updated_at DESC, c.id DESC
                    LIMIT ? OFFSET ?
                    """,
                    (limit, offset),
                ).fetchall()

        except (DatabaseError, sqlite3.Error) as error:
            raise ConversationRepositoryError("Cannot list conversations.") from error

        return (
            tuple(self._to_conversation(row) for row in rows),
            int(total),
        )

    def get(self, conversation_id: str) -> Conversation | None:
        try:
            with self._database.connection() as connection:
                row = connection.execute(
                    f"""
                    {CONVERSATION_SELECT}
                    WHERE c.id = ?
                    """,
                    (conversation_id,),
                ).fetchone()

        except (DatabaseError, sqlite3.Error) as error:
            raise ConversationRepositoryError("Cannot retrieve conversation.") from error

        return self._to_conversation(row) if row is not None else None

    def rename(
        self,
        conversation_id: str,
        title: str,
    ) -> Conversation | None:
        timestamp = _utc_timestamp()

        try:
            with self._database.transaction() as connection:
                cursor = connection.execute(
                    """
                    UPDATE conversations
                    SET title = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (title, timestamp, conversation_id),
                )

                if cursor.rowcount == 0:
                    return None

                row = connection.execute(
                    f"""
                    {CONVERSATION_SELECT}
                    WHERE c.id = ?
                    """,
                    (conversation_id,),
                ).fetchone()

        except (DatabaseError, sqlite3.Error) as error:
            raise ConversationRepositoryError("Cannot rename conversation.") from error

        return self._to_conversation(row) if row is not None else None

    def set_archived(
        self,
        conversation_id: str,
        archived: bool,
    ) -> Conversation | None:
        timestamp = _utc_timestamp()
        archived_at = timestamp if archived else None

        try:
            with self._database.transaction() as connection:
                cursor = connection.execute(
                    """
                    UPDATE conversations
                    SET archived_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (archived_at, timestamp, conversation_id),
                )

                if cursor.rowcount == 0:
                    return None

                row = connection.execute(
                    f"""
                    {CONVERSATION_SELECT}
                    WHERE c.id = ?
                    """,
                    (conversation_id,),
                ).fetchone()

        except (DatabaseError, sqlite3.Error) as error:
            raise ConversationRepositoryError(
                "Cannot update conversation archive state."
            ) from error

        return self._to_conversation(row) if row is not None else None

    def delete(self, conversation_id: str) -> bool:
        try:
            with self._database.transaction() as connection:
                cursor = connection.execute(
                    "DELETE FROM conversations WHERE id = ?",
                    (conversation_id,),
                )

                deleted = cursor.rowcount > 0

        except (DatabaseError, sqlite3.Error) as error:
            raise ConversationRepositoryError("Cannot delete conversation.") from error

        return deleted

    def list_messages(
        self,
        conversation_id: str,
        *,
        limit: int = 50,
        before_sequence: int | None = None,
    ) -> tuple[ConversationMessage, ...]:
        if self.get(conversation_id) is None:
            raise ConversationNotFoundError("Conversation does not exist.")

        try:
            with self._database.connection() as connection:
                if before_sequence is None:
                    rows = connection.execute(
                        """
                        SELECT *
                        FROM conversation_messages
                        WHERE conversation_id = ?
                        ORDER BY sequence DESC
                        LIMIT ?
                        """,
                        (conversation_id, limit),
                    ).fetchall()
                else:
                    rows = connection.execute(
                        """
                        SELECT *
                        FROM conversation_messages
                        WHERE conversation_id = ?
                          AND sequence < ?
                        ORDER BY sequence DESC
                        LIMIT ?
                        """,
                        (
                            conversation_id,
                            before_sequence,
                            limit,
                        ),
                    ).fetchall()

        except (DatabaseError, sqlite3.Error) as error:
            raise ConversationRepositoryError("Cannot retrieve conversation messages.") from error

        messages = [self._to_message(row) for row in rows]

        messages.reverse()
        return tuple(messages)

    def get_message(
        self,
        message_id: str,
    ) -> ConversationMessage | None:
        try:
            with self._database.connection() as connection:
                row = connection.execute(
                    """
                    SELECT *
                    FROM conversation_messages
                    WHERE id = ?
                    """,
                    (message_id,),
                ).fetchone()

        except (DatabaseError, sqlite3.Error) as error:
            raise ConversationRepositoryError("Cannot retrieve conversation message.") from error

        return self._to_message(row) if row is not None else None

    def create_message(
        self,
        conversation_id: str,
        *,
        role: MessageRole,
        content: str,
        status: MessageStatus,
        provider: str | None = None,
        model: str | None = None,
        error_code: str | None = None,
    ) -> ConversationMessage:
        message_id = str(uuid4())
        timestamp = _utc_timestamp()
        finished_at = (
            timestamp
            if status
            in {
                MessageStatus.COMPLETED,
                MessageStatus.FAILED,
                MessageStatus.CANCELLED,
            }
            else None
        )

        try:
            with self._database.transaction() as connection:
                conversation = connection.execute(
                    """
                    SELECT archived_at
                    FROM conversations
                    WHERE id = ?
                    """,
                    (conversation_id,),
                ).fetchone()

                if conversation is None:
                    raise ConversationNotFoundError("Conversation does not exist.")

                if conversation["archived_at"] is not None:
                    raise ConversationArchivedError(
                        "Archived conversations cannot receive new messages."
                    )

                sequence = connection.execute(
                    """
                    SELECT COALESCE(MAX(sequence), 0) + 1
                    FROM conversation_messages
                    WHERE conversation_id = ?
                    """,
                    (conversation_id,),
                ).fetchone()[0]

                connection.execute(
                    """
                    INSERT INTO conversation_messages (
                        id,
                        conversation_id,
                        sequence,
                        role,
                        content,
                        status,
                        provider,
                        model,
                        error_code,
                        created_at,
                        updated_at,
                        finished_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        message_id,
                        conversation_id,
                        sequence,
                        role.value,
                        content,
                        status.value,
                        provider,
                        model,
                        error_code,
                        timestamp,
                        timestamp,
                        finished_at,
                    ),
                )

                connection.execute(
                    """
                    UPDATE conversations
                    SET updated_at = ?
                    WHERE id = ?
                    """,
                    (timestamp, conversation_id),
                )

                row = connection.execute(
                    """
                    SELECT *
                    FROM conversation_messages
                    WHERE id = ?
                    """,
                    (message_id,),
                ).fetchone()

        except (DatabaseError, sqlite3.Error) as error:
            raise ConversationRepositoryError("Cannot create conversation message.") from error

        if row is None:
            raise ConversationRepositoryError(
                "Created conversation message could not be retrieved."
            )

        return self._to_message(row)

    def update_message(
        self,
        message_id: str,
        *,
        content: str,
        status: MessageStatus,
        provider: str | None,
        model: str | None,
        error_code: str | None,
    ) -> ConversationMessage | None:
        timestamp = _utc_timestamp()
        finished_at = (
            timestamp
            if status
            in {
                MessageStatus.COMPLETED,
                MessageStatus.FAILED,
                MessageStatus.CANCELLED,
            }
            else None
        )

        try:
            with self._database.transaction() as connection:
                cursor = connection.execute(
                    """
                    UPDATE conversation_messages
                    SET
                        content = ?,
                        status = ?,
                        provider = COALESCE(?, provider),
                        model = COALESCE(?, model),
                        error_code = ?,
                        updated_at = ?,
                        finished_at = ?
                    WHERE id = ?
                    """,
                    (
                        content,
                        status.value,
                        provider,
                        model,
                        error_code,
                        timestamp,
                        finished_at,
                        message_id,
                    ),
                )

                if cursor.rowcount == 0:
                    return None

                row = connection.execute(
                    """
                    SELECT *
                    FROM conversation_messages
                    WHERE id = ?
                    """,
                    (message_id,),
                ).fetchone()

                connection.execute(
                    """
                    UPDATE conversations
                    SET updated_at = ?
                    WHERE id = (
                        SELECT conversation_id
                        FROM conversation_messages
                        WHERE id = ?
                    )
                    """,
                    (timestamp, message_id),
                )

        except (DatabaseError, sqlite3.Error) as error:
            raise ConversationRepositoryError("Cannot update conversation message.") from error

        return self._to_message(row) if row is not None else None

    @staticmethod
    def _to_conversation(row: sqlite3.Row) -> Conversation:
        return Conversation(
            id=row["id"],
            title=row["title"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            archived_at=row["archived_at"],
            message_count=int(row["message_count"]),
            last_message_at=row["last_message_at"],
        )

    @staticmethod
    def _to_message(row: sqlite3.Row) -> ConversationMessage:
        return ConversationMessage(
            id=row["id"],
            conversation_id=row["conversation_id"],
            sequence=int(row["sequence"]),
            role=MessageRole(row["role"]),
            content=row["content"],
            status=MessageStatus(row["status"]),
            provider=row["provider"],
            model=row["model"],
            error_code=row["error_code"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            finished_at=row["finished_at"],
        )
