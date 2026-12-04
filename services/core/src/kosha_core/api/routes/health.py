"""Health and readiness endpoints."""

from datetime import UTC, datetime

from fastapi import APIRouter

router = APIRouter(tags=["System"])


@router.get("/live")
async def liveness() -> dict[str, str]:
    """Report whether the application process is running."""
    return {
        "status": "alive",
        "service": "kosha-core",
    }


@router.get("/ready")
async def readiness() -> dict[str, str]:
    """Report whether the initial application foundation is ready."""
    return {
        "status": "ready",
        "service": "kosha-core",
        "timestamp": datetime.now(UTC).isoformat(),
    }