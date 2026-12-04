# Kosha

Kosha is a personal intelligence environment that combines personal
knowledge, reasoning, research, productivity, creation and AI-powered
execution in one local-first desktop application.

## Architecture

- Desktop: Tauri 2
- Frontend: React + TypeScript
- Backend: Python + FastAPI
- Database: SQLite
- Local inference: Ollama
- JavaScript package management: pnpm
- Python environment and dependency management: uv

## Repository structure

```text
kosha/
├── apps/
│   └── desktop/
├── services/
│   └── core/
├── packages/
│   └── api-client/
├── docs/
├── scripts/
├── package.json
└── pnpm-workspace.yaml