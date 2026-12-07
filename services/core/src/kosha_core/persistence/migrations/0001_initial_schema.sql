CREATE TABLE app_metadata (
    key TEXT PRIMARY KEY NOT NULL
        CHECK (length(trim(key)) > 0),

    value TEXT NOT NULL,

    created_at TEXT NOT NULL,

    updated_at TEXT NOT NULL
);

CREATE INDEX idx_app_metadata_updated_at
    ON app_metadata(updated_at);