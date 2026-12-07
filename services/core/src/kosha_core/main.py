"""Kosha Core FastAPI application."""

import asyncio
import logging
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from kosha_core import __version__
from kosha_core.api.routes.health import router as health_router
from kosha_core.config import Settings
from kosha_core.lifecycle import record_core_start
from kosha_core.persistence.database import Database
from kosha_core.persistence.repositories import AppMetadataRepository

logger = logging.getLogger("kosha_core")


def create_app(config: Settings | None = None) -> FastAPI:
    """Create a Kosha Core application with explicit configuration."""

    current_settings = config or Settings.from_environment()

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        """Initialize persistence and lifecycle metadata before readiness."""

        database: Database | None = None

        if current_settings.database_path is None:
            if current_settings.environment == "desktop":
                raise RuntimeError(
                    "KOSHA_DATABASE_PATH must be configured in desktop mode."
                )

            logger.info(
                "No database path configured; running without persistent "
                "database storage."
            )
        else:
            database = Database(current_settings.database_path)

            # Database creation and schema migrations happen before Uvicorn
            # reports the application as ready.
            await asyncio.to_thread(database.initialize)

            logger.info("Kosha database initialized.")

            # Record lifecycle metadata before exposing the application
            # as ready. A failure here must prevent successful startup.
            metadata_repository = AppMetadataRepository(database)

            await asyncio.to_thread(
                record_core_start,
                metadata_repository,
                __version__,
            )

            logger.info("Kosha Core lifecycle metadata recorded.")

        application.state.database = database

        try:
            yield
        finally:
            # Database connections are short-lived and owned by individual
            # operations. There is no persistent connection to close here.
            application.state.database = None

    application = FastAPI(
        title=current_settings.app_name,
        description="Local intelligence engine powering Kosha.",
        version=__version__,
        docs_url=(
            "/docs"
            if current_settings.environment == "development"
            else None
        ),
        redoc_url=None,
        openapi_url=(
            "/openapi.json"
            if current_settings.environment == "development"
            else None
        ),
        lifespan=lifespan,
    )

    @application.middleware("http")
    async def authenticate_desktop_session(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        """Protect desktop-mode API requests with a session token."""

        token = current_settings.session_token

        # Standalone development mode permits local health checks.
        if current_settings.environment == "development" and not token:
            return await call_next(request)

        if not token:
            return JSONResponse(
                status_code=503,
                content={
                    "error": "session_not_configured",
                    "message": "Kosha Core session authentication is not configured.",
                },
            )

        supplied_token = request.headers.get("x-kosha-session", "")

        if not secrets.compare_digest(supplied_token, token):
            return JSONResponse(
                status_code=401,
                content={
                    "error": "unauthorized",
                    "message": "A valid Kosha desktop session is required.",
                },
            )

        return await call_next(request)

    application.include_router(health_router, prefix="/health")

    return application


app = create_app()