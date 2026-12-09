from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncEngine

from procurement.api import (
    administration,
    alerts,
    approval,
    assistant,
    auth,
    catalog,
    comparison,
    health,
    imports,
    organization,
    platform,
    quotation_imports,
    quotations,
    rfqs,
    sales,
    search,
    v1,
)
from procurement.api.limits import BodySizeLimitMiddleware
from procurement.api.security_headers import SecurityHeadersMiddleware
from procurement.core.config import Settings, get_settings
from procurement.core.errors import AppError, ErrorCode
from procurement.core.logging import configure_logging
from procurement.db.session import create_engine, create_sessionmaker
from procurement.services.administration.backups import BackupService
from procurement.services.administration.dex_store import DexPasswordStore
from procurement.services.auth.oidc import OidcClient
from procurement.services.imports.files import LocalFileStorage, build_scanner
from procurement.services.search.providers.base import SearchProvider
from procurement.services.search.providers.factory import build_provider, build_providers

_STATUS = {
    ErrorCode.UNAUTHENTICATED: 401,
    ErrorCode.FORBIDDEN: 403,
    ErrorCode.AMBIGUOUS_ORGANIZATION: 409,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.FILE_TOO_LARGE: 413,
    ErrorCode.UNSUPPORTED_FILE_TYPE: 415,
    ErrorCode.FILE_CONTENT_MISMATCH: 422,
    ErrorCode.IMPORT_MAPPING_INVALID: 422,
    ErrorCode.VALIDATION_FAILED: 422,
    ErrorCode.IMPORT_INVALID_STATE: 409,
    ErrorCode.IMPORT_PREVIEW_STALE: 409,
    ErrorCode.IMPORT_CONFLICT: 409,
    ErrorCode.SEARCH_INVALID: 422,
    ErrorCode.SETTINGS_CONFLICT: 409,
    ErrorCode.INTERNAL_ERROR: 500,
    ErrorCode.CAPABILITY_DISABLED: 403,
    ErrorCode.CSRF_FAILED: 403,
    ErrorCode.MALWARE_DETECTED: 422,
    ErrorCode.MALWARE_SCAN_UNAVAILABLE: 503,
    ErrorCode.AUTH_FAILED: 401,
    ErrorCode.AUTH_NOT_CONFIGURED: 503,
    ErrorCode.PASSKEY_UNAVAILABLE: 503,
    ErrorCode.PASSKEY_FAILED: 401,
    ErrorCode.PASSKEY_CONFLICT: 409,
    ErrorCode.AI_QUOTA_EXCEEDED: 429,
    ErrorCode.PRIVILEGE_ESCALATION: 403,
    ErrorCode.LAST_ADMIN: 409,
    ErrorCode.MEMBER_CONFLICT: 409,
    ErrorCode.ORGANIZATION_CONFLICT: 409,
    ErrorCode.COMPARISON_CONFLICT: 409,
    ErrorCode.NOT_RECOMMENDABLE: 409,
    ErrorCode.QUOTATION_INVALID: 422,
    ErrorCode.QUOTATION_CONFLICT: 409,
    ErrorCode.RFQ_INVALID: 422,
    ErrorCode.RFQ_INVALID_STATE: 409,
    ErrorCode.RFQ_CONFLICT: 409,
    ErrorCode.SALES_INVALID: 422,
    ErrorCode.SALES_INVALID_STATE: 409,
    ErrorCode.SALES_CONFLICT: 409,
    ErrorCode.APPROVAL_INVALID_STATE: 409,
    ErrorCode.APPROVAL_NOT_ELIGIBLE: 403,
    ErrorCode.DUPLICATE_DECISION: 409,
}


def create_app(
    settings: Settings | None = None,
    engine: AsyncEngine | None = None,
    search_provider: SearchProvider | None = None,
    free_search_provider: SearchProvider | None = None,
    oidc_http: httpx.AsyncClient | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, settings.log_json)
    owns_engine = engine is None
    db_engine = engine or create_engine(settings)
    password_store = (
        DexPasswordStore(settings.dex_password_db_url.get_secret_value())
        if settings.dex_password_db_url is not None
        else None
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        if password_store is not None:
            await password_store.close()
        if owns_engine:
            await db_engine.dispose()

    app = FastAPI(title="Procurement Platform", lifespan=lifespan)
    app.state.engine = db_engine
    app.state.settings = settings
    app.state.sessionmaker = create_sessionmaker(db_engine)
    app.state.storage = LocalFileStorage(Path(settings.storage_dir))
    app.state.scanner = build_scanner(settings)
    app.state.oidc = OidcClient(settings, oidc_http) if settings.oidc_configured else None
    app.state.password_store = password_store
    app.state.backups = BackupService(settings)
    if search_provider is None and free_search_provider is None:
        # Production path: both engines come from settings, so ``mode="free"`` always has a home.
        app.state.search_provider, app.state.free_search_provider = build_providers(settings)
    else:
        # Injected providers (tests): only what was handed in, so no test accidentally goes online.
        app.state.search_provider = search_provider or build_provider(settings)
        app.state.free_search_provider = free_search_provider
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(
        BodySizeLimitMiddleware,
        max_bytes=settings.max_upload_bytes,
        path_prefix="/api/v1/imports",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,  # session cookie; origins are an explicit list, never "*"
        allow_methods=["GET", "POST", "PUT"],
        allow_headers=["X-Dev-User", "Content-Type", "X-CSRF-Token", "Idempotency-Key"],
        # The download menu names saved files after the server's header; a cross-origin browser
        # can only read it when it is explicitly exposed.
        expose_headers=["Content-Disposition"],
    )
    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(v1.router)
    app.include_router(imports.router)
    app.include_router(catalog.router)
    app.include_router(search.router)
    app.include_router(organization.router)
    app.include_router(administration.router)
    app.include_router(platform.router)
    app.include_router(comparison.router)
    app.include_router(approval.router)
    app.include_router(quotations.router)
    app.include_router(quotation_imports.router)
    app.include_router(rfqs.router)
    app.include_router(sales.router)
    app.include_router(alerts.router)
    app.include_router(assistant.router)

    @app.exception_handler(AppError)
    async def _app_error(_: Request, exc: AppError) -> JSONResponse:
        status_code = _STATUS.get(exc.code, 400)
        return JSONResponse(
            status_code=status_code, content={"error": {"code": exc.code, "message": exc.message}}
        )

    @app.exception_handler(RequestValidationError)
    async def _invalid_request(_: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {}
        where = ".".join(str(p) for p in first.get("loc", ()) if p != "body")
        message = str(first.get("msg", "Invalid request")).removeprefix("Value error, ")
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": ErrorCode.VALIDATION_FAILED,
                    "message": f"{where}: {message}" if where else message,
                }
            },
        )

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, __: Exception) -> JSONResponse:
        # Never leak internals; the stack trace is in the (redacted) server log.
        return JSONResponse(
            status_code=500,
            content={"error": {"code": ErrorCode.INTERNAL_ERROR, "message": "Internal error"}},
        )

    return app
