CREATE TABLE document_extractions_v2 (
    document_id TEXT PRIMARY KEY NOT NULL
        CHECK (length(document_id) = 36),

    extractor_name TEXT NOT NULL
        CHECK (
            extractor_name IN (
                'plain_text',
                'markdown',
                'pdf',
                'docx'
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

    page_count INTEGER,

    extracted_at TEXT NOT NULL,

    CHECK (
        (
            extractor_name = 'pdf'
            AND page_count IS NOT NULL
            AND page_count > 0
        )
        OR
        (
            extractor_name IN ('plain_text', 'markdown', 'docx')
            AND page_count IS NULL
        )
    ),

    FOREIGN KEY (document_id)
        REFERENCES documents(id)
        ON DELETE CASCADE
);

INSERT INTO document_extractions_v2 (
    document_id,
    extractor_name,
    extractor_version,
    encoding,
    content_storage_key,
    content_sha256,
    character_count,
    word_count,
    page_count,
    extracted_at
)
SELECT
    document_id,
    extractor_name,
    extractor_version,
    encoding,
    content_storage_key,
    content_sha256,
    character_count,
    word_count,
    page_count,
    extracted_at
FROM document_extractions;

DROP TABLE document_extractions;

ALTER TABLE document_extractions_v2
    RENAME TO document_extractions;

CREATE INDEX idx_document_extractions_extracted_at
    ON document_extractions(extracted_at DESC);