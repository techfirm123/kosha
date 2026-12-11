CREATE TABLE document_extractions (
    document_id TEXT PRIMARY KEY NOT NULL
        CHECK (length(document_id) = 36),

    extractor_name TEXT NOT NULL
        CHECK (
            extractor_name IN (
                'plain_text',
                'markdown'
            )
        ),

    extractor_version TEXT NOT NULL
        CHECK (length(trim(extractor_version)) BETWEEN 1 AND 32),

    encoding TEXT NOT NULL
        CHECK (encoding = 'utf-8'),

    content_storage_key TEXT NOT NULL UNIQUE
        CHECK (
            length(content_storage_key) BETWEEN 1 AND 128
            AND content_storage_key NOT LIKE '/%'
            AND instr(content_storage_key, '\') = 0
        ),

    content_sha256 TEXT NOT NULL
        CHECK (
            length(content_sha256) = 64
            AND content_sha256 NOT GLOB '*[^0-9a-f]*'
        ),

    character_count INTEGER NOT NULL
        CHECK (character_count >= 0),

    word_count INTEGER NOT NULL
        CHECK (word_count >= 0),

    extracted_at TEXT NOT NULL,

    FOREIGN KEY (document_id)
        REFERENCES documents(id)
        ON DELETE CASCADE
);

CREATE INDEX idx_document_extractions_extracted_at
    ON document_extractions(extracted_at DESC);