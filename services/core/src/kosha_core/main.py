"""Kosha Core FastAPI application."""

import asyncio
import logging
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from kosha_core import __version__
from kosha_core.ai.providers.ollama import OllamaProvider
from kosha_core.api.routes.ai_runtime import router as ai_runtime_router
from kosha_core.api.routes.conversations import router as conversations_router
from kosha_core.api.routes.developer_intelligence import (
    router as developer_intelligence_router,
)
from kosha_core.api.routes.documents import router as documents_router
from kosha_core.api.routes.health import router as health_router
from kosha_core.config import Settings
from kosha_core.developer_intelligence.repository.service import (
    RepositoryIntakeService,
)
from kosha_core.documents.docx_extraction import DocxTextExtractionService
from kosha_core.documents.extraction_service import DocumentExtractionCoordinator
from kosha_core.documents.import_service import DocumentImportService
from kosha_core.documents.pdf_extraction import PdfTextExtractionService
from kosha_core.documents.search_index import DocumentSearchIndexService
from kosha_core.documents.storage import (
    DEFAULT_MAX_DOCUMENT_SIZE_BYTES,
    DocumentStorage,
)
from kosha_core.documents.text_extraction import (
    DocumentTextExtractionService,
    DocumentTextStorage,
)
from kosha_core.lifecycle import record_core_start
from kosha_core.persistence.database import Database
from kosha_core.persistence.repositories import (
    AppMetadataRepository,
    DocumentExtractionRepository,
    DocumentRepository,
    DocumentSearchIndexRepository,
)

logger = logging.getLogger("kosha_core")


def create_app(config: Settings | None = None) -> FastAPI:
    """Create a Kosha Core application with explicit configuration."""

    current_settings = config or Settings.from_environment()

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        """Initialize Core services and release their resources on shutdown."""

        provider = OllamaProvider(
            base_url=current_settings.ollama_base_url,
            timeout_seconds=current_settings.ollama_timeout_seconds,
            generation_timeout_seconds=(current_settings.ollama_generation_timeout_seconds),
        )

        application.state.ai_provider = provider
        application.state.database = None
        application.state.document_storage = None
        application.state.document_text_storage = None
        application.state.document_repository = None
        application.state.document_extraction_repository = None
        application.state.document_search_index_repository = None
        application.state.document_search_index_service = None
        application.state.document_text_extraction_service = None
        application.state.document_pdf_extraction_service = None
        application.state.document_docx_extraction_service = None
        application.state.document_extraction_service = None
        application.state.document_import_service = None

        try:
            database: Database | None = None

            if current_settings.database_path is None:
                if current_settings.environment == "desktop":
                    raise RuntimeError("KOSHA_DATABASE_PATH must be configured in desktop mode.")

                logger.info(
                    "No database path configured; running without persistent database storage."
                )

            else:
                database = Database(current_settings.database_path)

                await asyncio.to_thread(database.initialize)

                logger.info("Kosha database initialized.")

                metadata_repository = AppMetadataRepository(database)

                await asyncio.to_thread(
                    record_core_start,
                    metadata_repository,
                    __version__,
                )

                logger.info("Kosha Core lifecycle metadata recorded.")

                document_storage_root = database.path.parent.parent / "documents"

                document_storage = DocumentStorage(
                    document_storage_root,
                    max_document_size_bytes=DEFAULT_MAX_DOCUMENT_SIZE_BYTES,
                )

                document_text_storage = DocumentTextStorage(
                    document_storage_root,
                    max_content_size_bytes=DEFAULT_MAX_DOCUMENT_SIZE_BYTES,
                )

                document_repository = DocumentRepository(database)

                document_extraction_repository = DocumentExtractionRepository(database)

                document_search_index_repository = DocumentSearchIndexRepository(database)

                document_text_extraction_service = DocumentTextExtractionService(
                    documents=document_repository,
                    extractions=document_extraction_repository,
                    document_storage=document_storage,
                    text_storage=document_text_storage,
                )

                document_pdf_extraction_service = PdfTextExtractionService(
                    documents=document_repository,
                    extractions=document_extraction_repository,
                    document_storage=document_storage,
                    text_storage=document_text_storage,
                )

                document_docx_extraction_service = DocxTextExtractionService(
                    documents=document_repository,
                    extractions=document_extraction_repository,
                    document_storage=document_storage,
                    text_storage=document_text_storage,
                )

                document_search_index_service = DocumentSearchIndexService(
                    documents=document_repository,
                    extractions=document_extraction_repository,
                    text_reader=document_text_extraction_service,
                    search_index=document_search_index_repository,
                )

                document_extraction_service = DocumentExtractionCoordinator(
                    text_extractor=document_text_extraction_service,
                    pdf_extractor=document_pdf_extraction_service,
                    docx_extractor=document_docx_extraction_service,
                    search_indexer=document_search_index_service,
                )

                document_import_service = DocumentImportService(
                    document_repository,
                    document_storage,
                    post_import_processor=document_extraction_service.process,
                )

                application.state.database = database
                application.state.document_storage = document_storage
                application.state.document_text_storage = document_text_storage
                application.state.document_repository = document_repository
                application.state.document_extraction_repository = document_extraction_repository
                application.state.document_search_index_repository = (
                    document_search_index_repository
                )
                application.state.document_search_index_service = document_search_index_service
                application.state.document_text_extraction_service = (
                    document_text_extraction_service
                )
                application.state.document_pdf_extraction_service = document_pdf_extraction_service
                application.state.document_docx_extraction_service = (
                    document_docx_extraction_service
                )
                application.state.document_extraction_service = document_extraction_service
                application.state.document_import_service = document_import_service

                logger.info("Kosha document services initialized.")

                # Recover documents imported before their format-specific
                # extractor was installed, including interrupted processing.
                try:
                    processed_documents = await asyncio.to_thread(
                        document_extraction_service.process_pending,
                    )

                    ready_count = sum(
                        document.status.value == "ready" for document in processed_documents
                    )

                    failed_count = sum(
                        document.status.value == "failed" for document in processed_documents
                    )

                    logger.info(
                        "Document extraction recovery completed: %s ready, %s failed.",
                        ready_count,
                        failed_count,
                    )

                except Exception:
                    # Document processing failures must not prevent Core startup.
                    logger.exception("Could not complete pending document extraction.")

                # Reconcile documents extracted by earlier Kosha versions
                # and retry any indexing operations that previously failed.
                try:
                    reconciliation = await asyncio.to_thread(
                        document_search_index_service.reconcile,
                    )

                    logger.info(
                        (
                            "Document search index reconciliation completed: "
                            "%s scanned, %s indexed, %s unchanged, %s failed."
                        ),
                        reconciliation.documents_scanned,
                        reconciliation.indexed_documents,
                        reconciliation.unchanged_documents,
                        reconciliation.failed_documents,
                    )

                except Exception:
                    # Search indexing recovery must not prevent Core startup.
                    logger.exception("Could not complete document search index reconciliation.")

            yield

        finally:
            application.state.database = None
            application.state.document_storage = None
            application.state.document_text_storage = None
            application.state.document_repository = None
            application.state.document_extraction_repository = None
            application.state.document_search_index_repository = None
            application.state.document_search_index_service = None
            application.state.document_text_extraction_service = None
            application.state.document_pdf_extraction_service = None
            application.state.document_docx_extraction_service = None
            application.state.document_extraction_service = None
            application.state.document_import_service = None
            application.state.ai_provider = None

            await provider.aclose()

    application = FastAPI(
        title=current_settings.app_name,
        description="Local intelligence engine powering Kosha.",
        version=__version__,
        docs_url=("/docs" if current_settings.environment == "development" else None),
        redoc_url=None,
        openapi_url=("/openapi.json" if current_settings.environment == "development" else None),
        lifespan=lifespan,
    )

    application.state.repository_intake = RepositoryIntakeService()

    @application.middleware("http")
    async def authenticate_desktop_session(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        """Protect desktop-mode API requests with a session token."""

        token = current_settings.session_token

        if current_settings.environment == "development" and not token:
            return await call_next(request)

        if not token:
            return JSONResponse(
                status_code=503,
                content={
                    "error": "session_not_configured",
                    "message": ("Kosha Core session authentication is not configured."),
                },
            )

        supplied_token = request.headers.get("x-kosha-session", "")

        if not secrets.compare_digest(supplied_token, token):
            return JSONResponse(
                status_code=401,
                content={
                    "error": "unauthorized",
                    "message": ("A valid Kosha desktop session is required."),
                },
            )

        return await call_next(request)

    application.include_router(
        health_router,
        prefix="/health",
    )
    application.include_router(ai_runtime_router)
    application.include_router(developer_intelligence_router)
    application.include_router(conversations_router)
    application.include_router(documents_router)

    return application


app = create_app()
