import uuid
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile

from procurement.api.deps import PrincipalDep, SessionDep
from procurement.core.config import Settings
from procurement.schemas.imports import (
    ConfirmRequest,
    ImportJobListItem,
    ImportJobOut,
    PreviewRequest,
)
from procurement.services.imports.files import CHUNK, FileStorage, MalwareScanner
from procurement.services.imports.service import ImportService

router = APIRouter(prefix="/api/v1/imports", tags=["imports"])
IMPORT_PERMISSION = "catalog.import"


def get_import_service(
    request: Request, principal: PrincipalDep, session: SessionDep
) -> ImportService:
    principal.require(IMPORT_PERMISSION)
    settings: Settings = request.app.state.settings
    storage: FileStorage = request.app.state.storage
    scanner: MalwareScanner = request.app.state.scanner
    return ImportService(session, principal, settings, storage, scanner)


ServiceDep = Annotated[ImportService, Depends(get_import_service)]


async def _chunks(file: UploadFile) -> AsyncIterator[bytes]:
    while chunk := await file.read(CHUNK):
        yield chunk


@router.post("", response_model=ImportJobOut, status_code=201)
async def upload(
    service: ServiceDep,
    file: Annotated[UploadFile, File()],
    encoding: Annotated[str | None, Form()] = None,
) -> ImportJobOut:
    return await service.upload(file.filename or "upload", _chunks(file), encoding or None)


@router.get("", response_model=list[ImportJobListItem])
async def list_imports(service: ServiceDep) -> list[ImportJobListItem]:
    return await service.list_jobs()


@router.get("/{job_id}", response_model=ImportJobOut)
async def get_import(job_id: uuid.UUID, service: ServiceDep) -> ImportJobOut:
    return await service.get(job_id)


@router.post("/{job_id}/preview", response_model=ImportJobOut)
async def refresh_preview(
    job_id: uuid.UUID, body: PreviewRequest, service: ServiceDep
) -> ImportJobOut:
    return await service.preview(job_id, body.mapping)


@router.post("/{job_id}/confirm", response_model=ImportJobOut)
async def confirm(job_id: uuid.UUID, body: ConfirmRequest, service: ServiceDep) -> ImportJobOut:
    return await service.confirm(job_id, body)


@router.post("/{job_id}/cancel", response_model=ImportJobOut)
async def cancel(job_id: uuid.UUID, service: ServiceDep) -> ImportJobOut:
    return await service.cancel(job_id)
