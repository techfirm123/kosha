# ADR-0002: Personal Configuration Management

- Status: Accepted
- Decision: Store versioned personal preferences in local JSON
- Scope: Initial macOS and Windows desktop targets

## Context

Every Kosha installation requires an independent configuration.

Preferences must survive application restarts and upgrades without
being coupled to the application installation or source repository.

## Decision

Store personal preferences in:

config/settings.json

The initial schema is version 1.

The first supported preference is:

- appearance.theme

Supported values:

- system
- dark
- light

The default is dark.

## Configuration ownership

Rust/Kosha Core owns configuration persistence.

The React frontend accesses configuration through explicitly registered
Tauri commands.

## Persistence

- Create defaults only when the configuration file is absent.
- Validate existing configuration before loading it.
- Persist updates using atomic file replacement.
- Use restrictive file permissions on Unix systems.
- Keep updates serialized through the configuration store.

## Failure handling

Malformed configuration must not be silently replaced.

Unsupported schema versions must be rejected.

Unknown configuration fields and invalid preference values must be rejected.

## Security

- No credentials or API keys belong in settings.json.
- Configuration is kept inside the installation's local application data.
- React is not granted arbitrary filesystem access.
- Unix directory permissions: 0700.
- Unix configuration file permissions: 0600.

## Future considerations

- Additional validated preference settings.
- Configuration migrations.
- Import/export of personal preferences.
- Windows-specific permission verification.