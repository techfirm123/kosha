"""Kosha Core FastAPI application."""

from fastapi import FastAPI

from kosha_core import __version__
from kosha_core.api.routes.health import router as health_router
from kosha_core.config import settings

app = FastAPI(
    title=settings.app_name,
    description="Local intelligence engine powering the Kosha desktop application.",
    version=__version__,
    docs_url="/docs" if settings.environment == "development" else None,
    redoc_url=None,
    openapi_url="/openapi.json" if settings.environment == "development" else None,
)

app.include_router(health_router, prefix="/health")