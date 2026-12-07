"""Kosha Core FastAPI application."""

import secrets
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from kosha_core import __version__
from kosha_core.api.routes.health import router as health_router
from kosha_core.config import Settings


def create_app(config: Settings | None = None) -> FastAPI:
    """Create a Kosha Core application with explicit configuration."""

    current_settings = config or Settings.from_environment()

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