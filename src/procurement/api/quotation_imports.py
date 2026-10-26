"""Quotation import API (upload -> preview -> confirm). Needs the quote.manage permission."""

import uuid
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Request, Response, UploadFile

from procurement.api.deps import PrincipalDep, SessionDep
from procurement.api.organization import require_capability
from procurement.core.config import Settings
from procurement.schemas.imports import ImportJobListItem, PreviewRequest
from procurement.schemas.organization_settings import Capability
from procurement.schemas.quotation_import import QuotationConfirmRequest, QuotationImportJobOut
from procurement.services.imports import quotation_mapping as qm
from procurement.services.imports.files import CHUNK, FileStorage, MalwareScanner
from procurement.services.imports.quotation_service import MANAGE, QuotationImportService

router = APIRouter(
    prefix="/api/v1/quotation-imports",
    tags=["quotation-imports"],
    dependencies=[require_capability(Capability.PROCUREMENT)],
)


def get_service(
    request: Request, principal: PrincipalDep, session: SessionDep
) -> QuotationImportService:
    settings: Settings = request.app.state.settings
    storage: FileStorage = request.app.state.storage
    scanner: MalwareScanner = request.app.state.scanner
    return QuotationImportService(session, principal, settings, storage, scanner)


ServiceDep = Annotated[QuotationImportService, Depends(get_service)]


async def _chunks(file: UploadFile) -> AsyncIterator[bytes]:
    while chunk := await file.read(CHUNK):
        yield chunk


@router.get("/template")
async def template(principal: PrincipalDep) -> Response:
    """The canonical template: header plus invented example rows (static, no tenant data)."""
    principal.require(MANAGE)
    return Response(
        qm.template_csv(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="quotation-import-template.csv"'},
    )


@router.post("", response_model=QuotationImportJobOut, status_code=201)
async def upload(
    service: ServiceDep,
    file: Annotated[UploadFile, File()],
    encoding: Annotated[str | None, Form()] = None,
) -> QuotationImportJobOut:
    return await service.upload(file.filename or "upload", _chunks(file), encoding or None)


@router.get("", response_model=list[ImportJobListItem])
async def list_imports(service: ServiceDep) -> list[ImportJobListItem]:
    return await service.list_jobs()


@router.get("/{job_id}", response_model=QuotationImportJobOut)
async def get_import(job_id: uuid.UUID, service: ServiceDep) -> QuotationImportJobOut:
    return await service.get(job_id)


@router.post("/{job_id}/preview", response_model=QuotationImportJobOut)
async def refresh_preview(
    job_id: uuid.UUID, body: PreviewRequest, service: ServiceDep
) -> QuotationImportJobOut:
    return await service.preview(job_id, body.mapping)


@router.post("/{job_id}/confirm", response_model=QuotationImportJobOut)
async def confirm(
    job_id: uuid.UUID, body: QuotationConfirmRequest, service: ServiceDep
) -> QuotationImportJobOut:
    return await service.confirm(job_id, body)


@router.post("/{job_id}/cancel", response_model=QuotationImportJobOut)
async def cancel(job_id: uuid.UUID, service: ServiceDep) -> QuotationImportJobOut:
    return await service.cancel(job_id)
