CREATE TABLE documents (
    id TEXT PRIMARY KEY NOT NULL
        CHECK (length(id) = 36),

    original_filename TEXT NOT NULL
        CHECK (
            length(trim(original_filename)) BETWEEN 1 AND 255
            AND instr(original_filename, '/') = 0
            AND instr(original_filename, '\') = 0
        ),

    file_extension TEXT NOT NULL DEFAULT ''
        CHECK (length(file_extension) <= 16),

    media_type TEXT
        CHECK (
            media_type IS NULL
            OR length(media_type) BETWEEN 1 AND 255
        ),

    size_bytes INTEGER NOT NULL
        CHECK (size_bytes > 0),

    sha256 TEXT NOT NULL UNIQUE
        CHECK (
            length(sha256) = 64
            AND sha256 NOT GLOB '*[^0-9a-f]*'
        ),

    storage_key TEXT NOT NULL UNIQUE
        CHECK (
            length(storage_key) BETWEEN 1 AND 256
            AND storage_key NOT LIKE '/%'
            AND instr(storage_key, '\') = 0
        ),

    status TEXT NOT NULL DEFAULT 'imported'
        CHECK (
            status IN (
                'imported',
                'processing',
                'ready',
                'failed'
            )
        ),

    error_code TEXT
        CHECK (
            error_code IS NULL
            OR length(error_code) BETWEEN 1 AND 128
        ),

    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    processed_at TEXT,

    CHECK (
        (
            status = 'failed'
            AND error_code IS NOT NULL
        )
        OR
        (
            status != 'failed'
            AND error_code IS NULL
        )
    ),

    CHECK (
        (
            status IN ('ready', 'failed')
            AND processed_at IS NOT NULL
        )
        OR
        (
            status IN ('imported', 'processing')
            AND processed_at IS NULL
        )
    )
);

CREATE INDEX idx_documents_updated_at
    ON documents(updated_at DESC);

CREATE INDEX idx_documents_status_updated_at
    ON documents(status, updated_at DESC);

CREATE INDEX idx_documents_created_at
    ON documents(created_at DESC);