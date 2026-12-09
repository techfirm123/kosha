
CREATE TABLE conversations (
    id TEXT PRIMARY KEY NOT NULL
        CHECK (length(id) = 36),

    title TEXT NOT NULL
        CHECK (length(trim(title)) BETWEEN 1 AND 120),

    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    archived_at TEXT
);

CREATE INDEX idx_conversations_updated_at
    ON conversations(updated_at DESC);

CREATE INDEX idx_conversations_archived_updated_at
    ON conversations(archived_at, updated_at DESC);


CREATE TABLE conversation_messages (
    id TEXT PRIMARY KEY NOT NULL
        CHECK (length(id) = 36),

    conversation_id TEXT NOT NULL
        REFERENCES conversations(id)
        ON DELETE CASCADE,

    sequence INTEGER NOT NULL
        CHECK (sequence > 0),

    role TEXT NOT NULL
        CHECK (role IN ('system', 'user', 'assistant', 'tool')),

    content TEXT NOT NULL,

    status TEXT NOT NULL
        CHECK (
            status IN (
                'pending',
                'streaming',
                'completed',
                'failed',
                'cancelled'
            )
        ),

    provider TEXT,
    model TEXT,
    error_code TEXT,

    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    finished_at TEXT,

    UNIQUE(conversation_id, sequence),

    CHECK (
        role NOT IN ('user', 'system')
        OR status = 'completed'
    ),

    CHECK (
        (
            status IN ('completed', 'failed', 'cancelled')
            AND finished_at IS NOT NULL
        )
        OR
        (
            status IN ('pending', 'streaming')
            AND finished_at IS NULL
        )
    ),

    CHECK (
        status != 'failed'
        OR error_code IS NOT NULL
    )
);

CREATE INDEX idx_conversation_messages_sequence
    ON conversation_messages(conversation_id, sequence);

CREATE INDEX idx_conversation_messages_created_at
    ON conversation_messages(conversation_id, created_at);
