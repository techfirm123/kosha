"""Document import and library listing endpoints."""

from __future__ import annotations

import asyncio
import os
import tempfile
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict

from kosha_core.documents.errors import (
    DocumentAlreadyExistsError,
    DocumentImportError,
    DocumentRepositoryError,
    DocumentSourceError,
    DocumentStorageError,
    DocumentTooLargeError,
    UnsupportedDocumentTypeError,
)
from kosha_core.documents.import_service import DocumentImportService
from kosha_core.documents.models import DocumentRecord, DocumentStatus
from kosha_core.documents.storage import DocumentStorage
from kosha_core.persistence.repositories.documents import DocumentRepository

router = APIRouter(
    prefix="/documents",
    tags=["Documents"],
)


class DocumentResponse(BaseModel):
    """Public representation of an imported document."""

    model_config = ConfigDict(extra="forbid")

    id: str
    original_filename: str
    file_extension: str
    media_type: str | None
    size_bytes: int
    sha256: str
    storage_key: str
    status: DocumentStatus
    error_code: str | None
    created_at: str
    updated_at: str
    processed_at: str | None


class DocumentListResponse(BaseModel):
    """Paginated document library response."""

    items: list[DocumentResponse]
    total: int
    limit: int
    offset: int


def _get_repository(request: Request) -> DocumentRepository:
    repository = getattr(request.app.state, "document_repository", None)

    if repository is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "database_unavailable",
                "message": "Persistent document storage is not configured.",
            },
        )

    return repository


def _get_storage(request: Request) -> DocumentStorage:
    storage = getattr(request.app.state, "document_storage", None)

    if storage is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "document_storage_unavailable",
                "message": "Managed document storage is not initialized.",
            },
        )

    return storage


def _get_import_service(request: Request) -> DocumentImportService:
    if getattr(request.app.state, "database", None) is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "database_unavailable",
                "message": "Persistent document storage is not configured.",
            },
        )

    service = getattr(request.app.state, "document_import_service", None)

    if service is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "document_import_unavailable",
                "message": "Document import is not initialized.",
            },
        )

    return service


def _to_document_response(record: DocumentRecord) -> DocumentResponse:
    return DocumentResponse(
        id=str(record.id),
        original_filename=record.original_filename,
        file_extension=record.file_extension,
        media_type=record.media_type,
        size_bytes=record.size_bytes,
        sha256=record.sha256,
        storage_key=record.storage_key,
        status=record.status,
        error_code=record.error_code,
        created_at=record.created_at,
        updated_at=record.updated_at,
        processed_at=record.processed_at,
    )


def _validate_upload_filename(filename: str) -> None:
    """Reject path-like or unsafe filenames before creating a staging path."""

    invalid = (
        not filename.strip()
        or filename in {".", ".."}
        or "/" in filename
        or "\\" in filename
        or len(filename) > 255
        or any(ord(character) < 32 or ord(character) == 127 for character in filename)
    )

    if invalid:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={
                "code": "invalid_document_filename",
                "message": "A valid document filename without path components is required.",
            },
        )


async def _stage_upload(
    request: Request,
    destination: Path,
    *,
    maximum_size_bytes: int,
) -> int:
    """Stream the raw request body into a private temporary file."""

    content_type = request.headers.get("content-type", "").split(";", maxsplit=1)[0]
    if content_type.strip().lower() == "multipart/form-data":
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail={
                "code": "unsupported_upload_encoding",
                "message": "Send the document as a raw binary request body.",
            },
        )

    content_length = request.headers.get("content-length")

    if content_length is not None:
        try:
            declared_size = int(content_length)
        except ValueError as error:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "code": "invalid_content_length",
                    "message": "The upload content length is invalid.",
                },
            ) from error

        if declared_size < 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "code": "invalid_content_length",
                    "message": "The upload content length is invalid.",
                },
            )

        if declared_size > maximum_size_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail={
                    "code": "document_too_large",
                    "message": "The document exceeds the maximum allowed upload size.",
                },
            )

    descriptor: int | None = None

    try:
        descriptor = os.open(
            destination,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
        )

        total_bytes = 0

        with os.fdopen(descriptor, "wb") as output:
            descriptor = None

            async for chunk in request.stream():
                if not chunk:
                    continue

                total_bytes += len(chunk)

                if total_bytes > maximum_size_bytes:
                    raise HTTPException(
                        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                        detail={
                            "code": "document_too_large",
                            "message": ("The document exceeds the maximum allowed upload size."),
                        },
                    )

                await asyncio.to_thread(output.write, chunk)

            await asyncio.to_thread(output.flush)
            await asyncio.to_thread(os.fsync, output.fileno())

        return total_bytes

    except HTTPException:
        raise

    except OSError as error:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "code": "upload_staging_failed",
                "message": "The document could not be staged for import.",
            },
        ) from error

    finally:
        if descriptor is not None:
            os.close(descriptor)


def _raise_import_error(error: Exception) -> None:
    if isinstance(error, DocumentAlreadyExistsError):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "document_already_exists",
                "message": str(error),
            },
        ) from error

    if isinstance(error, UnsupportedDocumentTypeError):
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail={
                "code": "unsupported_document_type",
                "message": str(error),
            },
        ) from error

    if isinstance(error, DocumentTooLargeError):
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail={
                "code": "document_too_large",
                "message": str(error),
            },
        ) from error

    if isinstance(error, DocumentSourceError):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={
                "code": "invalid_document_source",
                "message": str(error),
            },
        ) from error

    if isinstance(
        error,
        (
            DocumentImportError,
            DocumentRepositoryError,
            DocumentStorageError,
        ),
    ):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "code": "document_import_failed",
                "message": "The document could not be imported.",
            },
        ) from error

    raise error


@router.post(
    "",
    response_model=DocumentResponse,
    status_code=status.HTTP_201_CREATED,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/octet-stream": {
                    "schema": {
                        "type": "string",
                        "format": "binary",
                    }
                }
            },
        }
    },
)
async def import_document(
    request: Request,
    filename: str = Query(min_length=1, max_length=255),
) -> DocumentResponse:
    """Import one document from a raw binary request body.

    The filename is supplied separately as a query parameter. The request
    body is streamed to a private temporary file and is subject to the
    configured managed-storage size limit.
    """

    service = _get_import_service(request)
    storage = _get_storage(request)

    _validate_upload_filename(filename)

    with tempfile.TemporaryDirectory(prefix="kosha-document-upload-") as directory:
        staged_path = Path(directory) / filename

        await _stage_upload(
            request,
            staged_path,
            maximum_size_bytes=storage.max_document_size_bytes,
        )

        try:
            record = await asyncio.to_thread(
                service.import_file,
                staged_path,
            )

        except Exception as error:
            _raise_import_error(error)

    return _to_document_response(record)


@router.get(
    "",
    response_model=DocumentListResponse,
)
def list_documents(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> DocumentListResponse:
    """List imported documents, ordered by most recently updated."""

    repository = _get_repository(request)

    try:
        records, total = repository.list(
            limit=limit,
            offset=offset,
        )

    except (DocumentRepositoryError, ValueError) as error:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "code": "document_list_failed",
                "message": "The document library could not be retrieved.",
            },
        ) from error

    return DocumentListResponse(
        items=[_to_document_response(record) for record in records],
        total=total,
        limit=limit,
        offset=offset,
    )
