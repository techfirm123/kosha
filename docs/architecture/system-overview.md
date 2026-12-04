# Kosha System Architecture

## 1. Product architecture

Kosha is a local-first personal intelligence desktop application.

The initial architecture is a cross-platform modular monolith.

## 2. Application layers

### Desktop Application

Technology:
- Tauri 2
- React
- TypeScript

Responsibilities:
- User experience
- Navigation
- Workspace presentation
- User interaction
- Desktop integration

The frontend does not own business rules or unrestricted system access.

### Kosha Core

Technology:
- Python
- FastAPI
- Uvicorn

Responsibilities:
- Application services
- Domain orchestration
- Persistence
- Knowledge management
- AI provider integrations
- Tool execution
- Permission enforcement

The backend runs as an application-managed process.

### Local Persistence

Initial technology:
- SQLite

Responsibilities:
- Application configuration
- Conversations
- Personal information
- Project metadata
- Audit history

Document content and generated artifacts will use dedicated local storage.

### Intelligence Runtime

Initial provider:
- Ollama

Responsibilities:
- Local model discovery
- Model inference
- Embeddings
- AI capability execution

Provider integrations must remain replaceable.

## 3. Security boundaries

- Application services bind to loopback only when HTTP transport is used.
- Backend process lifecycle is owned by the native application host.
- The frontend receives only narrowly scoped Tauri commands.
- Arbitrary shell and filesystem access are prohibited.
- Sensitive and destructive actions require explicit authorization.
- Local and external processing must be distinguishable.

## 4. Distribution

Initial targets:
- macOS Apple Silicon
- Windows x64

The frontend and backend source code are shared.

Platform-specific application and backend binaries are produced independently.

## 5. Engineering approach

- Modular monolith
- Domain-oriented boundaries
- Explicit dependency management
- Automated tests
- Reproducible builds
- Incremental vertical slices