"""AI runtime and model discovery endpoints."""

from dataclasses import asdict

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from kosha_core.ai.providers.base import (
    AIProvider,
    AIProviderError,
    AIProviderUnavailableError,
)

router = APIRouter(
    prefix="/ai",
    tags=["AI Runtime"],
)

PROVIDER_UNAVAILABLE_MESSAGE = (
    "Ollama was not detected or is not running. "
    "Install or start Ollama, then retry."
)


@router.get("/runtime")
async def runtime_status(request: Request) -> dict[str, object]:
    """Report whether the configured AI provider is available."""

    provider: AIProvider = request.app.state.ai_provider

    try:
        version = await provider.get_version()

    except AIProviderUnavailableError:
        return {
            "provider": provider.name,
            "state": "unavailable",
            "version": None,
            "error": {
                "code": "provider_unavailable",
                "message": PROVIDER_UNAVAILABLE_MESSAGE,
            },
        }

    except AIProviderError:
        return {
            "provider": provider.name,
            "state": "unavailable",
            "version": None,
            "error": {
                "code": "provider_error",
                "message": "Ollama returned an invalid response.",
            },
        }

    return {
        "provider": provider.name,
        "state": "available",
        "version": version,
        "error": None,
    }


@router.get("/models", response_model=None)
async def list_models(request: Request) -> JSONResponse | dict[str, object]:
    """List locally installed models from the configured AI provider."""

    provider: AIProvider = request.app.state.ai_provider

    try:
        models = await provider.list_models()

    except AIProviderUnavailableError:
        return JSONResponse(
            status_code=503,
            content={
                "provider": provider.name,
                "models": [],
                "error": {
                    "code": "provider_unavailable",
                    "message": PROVIDER_UNAVAILABLE_MESSAGE,
                },
            },
        )

    except AIProviderError:
        return JSONResponse(
            status_code=502,
            content={
                "provider": provider.name,
                "models": [],
                "error": {
                    "code": "provider_error",
                    "message": "Ollama returned an invalid response.",
                },
            },
        )

    return {
        "provider": provider.name,
        "models": [
            asdict(model)
            for model in models
        ],
        "error": None,
    }