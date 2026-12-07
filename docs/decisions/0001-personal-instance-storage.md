# ADR-0001: Personal Instance Storage

- Status: Accepted
- Decision: Use Tauri-managed local application data storage
- Scope: Initial macOS and Windows desktop targets

## Context

Every Kosha installation must maintain an independent personal environment.

The environment must survive application restarts and application upgrades.

It must not depend on the source repository, current working directory,
or the location from which Kosha was launched.

## Decision

Use Tauri's app_local_data_dir() resolver as the root of the
personal instance data environment.

The initial layout is:

- instance.json
- config/

Future capabilities will introduce:

- database/
- knowledge/
- artifacts/
- backups/

These directories will be introduced as their respective capabilities
are implemented.

## Instance identity

Each new environment receives a UUID v4.

The identity is stored in instance.json and remains stable across
application restarts and upgrades.

Metadata includes:

- Metadata format version
- Instance UUID
- Creation timestamp in Unix milliseconds
- Kosha version at creation

## Initialization rules

1. Create the application data directory when absent.
2. Create the configuration directory.
3. Generate identity only when metadata does not exist.
4. Restore existing identity when valid metadata exists.
5. Reject malformed metadata.
6. Reject unsupported metadata versions.
7. Never silently replace an existing identity.

Metadata publication must not overwrite another concurrently
initialized instance.

## Security

On Unix platforms:

- Application data directory permissions: 0700
- Metadata file permissions: 0600

Windows relies on the operating system's local application
data directory ACLs, which require separate platform validation.

Absolute filesystem paths are not exposed to the React frontend.

## Future considerations

- Metadata migration framework
- User-controlled backup and restore
- Configuration schema validation
- Encryption and operating-system credential storage
- Data export and deletion lifecycle