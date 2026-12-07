# ADR-0003: SQLite Database Foundation

- Status: Accepted
- Date: 2026-12-07

## Context

Kosha is a local-first personal intelligence environment.

Each installation must maintain independent application data, including
its own database.

The database must operate locally, support offline use, and provide a
reliable foundation for future application capabilities.

## Decision

Kosha Core (Python) owns application database access.

The Tauri host owns personal instance initialization and resolves the
installation-specific database location. It passes the explicit database
path to Kosha Core through its managed process environment.

The React frontend must not access SQLite directly.

### Database location

The database is stored at:

`<personal-instance-data-directory>/database/kosha.sqlite3`

The database directory and file use restrictive permissions.

### Database implementation

- Use Python's standard-library `sqlite3`.
- Use independent connections for individual units of work.
- Do not share a global SQLite connection across threads.
- Use explicit transaction boundaries.
- Enable foreign-key enforcement on every connection.
- Use WAL journaling.
- Configure a bounded busy timeout.
- Use full synchronous writes.

### Schema migrations

Migrations are immutable, versioned SQL files.

The migration runner:

- Maintains a schema migration history table.
- Records migration version, name, checksum and application time.
- Applies pending migrations in order.
- Applies each migration transactionally.
- Rejects changed checksums for already-applied migrations.
- Rejects missing or unknown migration versions.
- Fails Core startup when the database schema cannot be validated.

### Initial schema

The foundation migration creates the application metadata table.

Domain-specific tables will be introduced by subsequent feature slices.

### Configuration separation

Personal appearance and application preferences remain in the existing
`config/settings.json` file.

The database owns structured application and domain data.

Configuration migration into SQLite is not part of this decision.

### Security

- The database directory must be private to the current user.
- The database file must use restrictive file permissions.
- Database access remains inside Kosha Core.
- Database paths must come from the Tauri-managed personal instance.
- No remote database service is required.

## Consequences

Positive:

- One clear owner for application persistence.
- Independent personal databases.
- No additional database server or Docker requirement.
- Version-controlled and verifiable schema evolution.
- A foundation suitable for future repository and domain services.

Trade-offs:

- SQLite has write-concurrency limitations.
- Schema changes require deliberate migrations.
- Database backup and restore must account for WAL files and
  transaction consistency.

## Deferred

- ORM adoption.
- Vector database integration.
- Conversation and message schemas.
- Knowledge and document schemas.
- Backup and restore implementation.
- Database encryption strategy.