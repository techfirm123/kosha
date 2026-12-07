"""Health and readiness endpoints."""

import asyncio
import logging
import sqlite3
from datetime import UTC, datetime

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from kosha_core.persistence.database import Database, DatabaseError

logger = logging.getLogger("kosha_core.health")

router = APIRouter(tags=["System"])


def _database_is_ready(database: Database) -> bool:
    """Verify that the initialized database and its essential schema are usable."""

    try:
        with database.connection() as connection:
            migration = connection.execute(
                """
                SELECT version
                FROM schema_migrations
                ORDER BY version DESC
                LIMIT 1
                """
            ).fetchone()

            if migration is None:
                logger.warning(
                    "Kosha database readiness probe found no applied migrations."
                )
                return False

            connection.execute(
                "SELECT 1 FROM app_metadata LIMIT 1"
            ).fetchone()

        return True

    except (DatabaseError, sqlite3.Error) as error:
        logger.warning(
            "Kosha database readiness probe failed: %s",
            error,
        )
        return False


@router.get("/live")
async def liveness() -> dict[str, str]:
    """Report whether the application process is running."""

    return {
        "status": "alive",
        "service": "kosha-core",
    }


@router.get("/ready", response_model=None)
async def readiness(request: Request) -> JSONResponse:
    """Report whether the application and its configured database are ready."""

    database: Database | None = getattr(
        request.app.state,
        "database",
        None,
    )

    if database is not None:
        database_ready = await asyncio.to_thread(
            _database_is_ready,
            database,
        )

        if not database_ready:
            return JSONResponse(
                status_code=503,
                content={
                    "status": "not_ready",
                    "service": "kosha-core",
                    "timestamp": datetime.now(UTC).isoformat(),
                    "error": "database_unavailable",
                },
            )

    return JSONResponse(
        status_code=200,
        content={
            "status": "ready",
            "service": "kosha-core",
            "timestamp": datetime.now(UTC).isoformat(),
        },
    )