CREATE TABLE document_search_entries (
    rowid INTEGER PRIMARY KEY AUTOINCREMENT,

    document_id TEXT NOT NULL UNIQUE
        CHECK (length(document_id) = 36),

    original_filename TEXT NOT NULL
        CHECK (
            length(trim(original_filename)) BETWEEN 1 AND 255
        ),

    content_sha256 TEXT NOT NULL
        CHECK (
            length(content_sha256) = 64
            AND content_sha256 NOT GLOB '*[^0-9a-f]*'
        ),

    indexed_at TEXT NOT NULL,

    FOREIGN KEY (document_id)
        REFERENCES documents(id)
        ON DELETE CASCADE
);

CREATE VIRTUAL TABLE document_search_fts USING fts5(
    original_filename,
    extracted_text,
    content = '',
    contentless_delete = 1,
    tokenize = 'unicode61 remove_diacritics 2'
);

CREATE TRIGGER document_search_entries_after_delete
AFTER DELETE ON document_search_entries
BEGIN
    DELETE FROM document_search_fts
    WHERE rowid = old.rowid;
END;