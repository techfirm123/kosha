"""Developer Intelligence repository inspection endpoints."""

import asyncio
from threading import Event

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from kosha_core.developer_intelligence.repository.errors import (
    RepositoryAccessError,
    RepositoryNotDirectoryError,
    RepositoryNotFoundError,
    RepositoryPathError,
)
from kosha_core.developer_intelligence.repository.models import RepositoryProfile
from kosha_core.developer_intelligence.repository.service import (
    RepositoryIntakeService,
)

router = APIRouter(
    prefix="/developer-intelligence",
    tags=["Developer Intelligence"],
)


class InspectRepositoryRequest(BaseModel):
    """Request body for inspecting an explicitly selected repository."""

    model_config = ConfigDict(extra="forbid")

    repository_path: str = Field(min_length=1, max_length=4096)

    @field_validator("repository_path")
    @classmethod
    def validate_repository_path(cls, value: str) -> str:
        """Reject an empty path after whitespace trimming."""

        normalized = value.strip()
        if not normalized:
            raise ValueError("repository_path must not be empty.")

        return normalized


@router.post(
    "/repositories/inspect",
    response_model=RepositoryProfile,
)
async def inspect_repository(
    payload: InspectRepositoryRequest,
    request: Request,
) -> RepositoryProfile:
    """Inspect a selected repository and stop work if the client disconnects."""

    service: RepositoryIntakeService = request.app.state.repository_intake
    cancel_event = Event()

    worker = asyncio.create_task(
        asyncio.to_thread(
            service.inspect,
            payload.repository_path,
            cancel_event=cancel_event,
        )
    )

    try:
        while not worker.done():
            if await request.is_disconnected():
                cancel_event.set()
                break

            await asyncio.sleep(0.05)

        return await worker

    except asyncio.CancelledError:
        cancel_event.set()

        try:
            await asyncio.shield(worker)
        except Exception:
            # The client has already cancelled its request. The worker's
            # cancellation signal is set; no response can be delivered.
            pass

        raise

    except RepositoryNotFoundError as error:
        raise HTTPException(
            status_code=404,
            detail={
                "code": "repository_not_found",
                "message": str(error),
            },
        ) from error

    except RepositoryNotDirectoryError as error:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "repository_not_directory",
                "message": str(error),
            },
        ) from error

    except RepositoryAccessError as error:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "repository_access_denied",
                "message": str(error),
            },
        ) from error

    except RepositoryPathError as error:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "invalid_repository_path",
                "message": str(error),
            },
        ) from error
