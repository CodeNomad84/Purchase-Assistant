import uuid
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Request, UploadFile
from pydantic import ValidationError

from procurement.api.deps import PrincipalDep, SessionDep
from procurement.core.config import Settings
from procurement.core.errors import AppError, ErrorCode
from procurement.schemas.imports import (
    ConfirmRequest,
    DetectionCommitRequest,
    DocDetection,
    ImportJobListItem,
    ImportJobOut,
    PreviewRequest,
)
from procurement.services.imports.files import CHUNK, FileStorage, MalwareScanner
from procurement.services.imports.service import ImportService
from procurement.services.search.auto import discover_after_import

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


@router.post("/detect", response_model=DocDetection)
async def detect(
    service: ServiceDep,
    file: Annotated[UploadFile, File()],
    encoding: Annotated[str | None, Form()] = None,
) -> DocDetection:
    """Read an upload and report what it appears to be. Creates no import job and no data.

    Declared before ``/{job_id}`` so the literal path always wins."""
    return await service.detect(file.filename or "upload", _chunks(file), encoding or None)


@router.post("/detect/commit", response_model=ImportJobOut, status_code=201)
async def commit_detection(
    request: Request,
    background: BackgroundTasks,
    principal: PrincipalDep,
    service: ServiceDep,
    file: Annotated[UploadFile, File()],
    payload: Annotated[str, Form()],
) -> ImportJobOut:
    """Import the rows the reviewer approved on the detect screen.

    The rows arrive as a JSON form field next to the file they were read from, because an edited
    payload has to be validated against the same money/currency/unit rules as any other import. The
    editor sends back the file it read so the rows keep a real source document and hash; a mismatch
    is refused instead of being attached to the wrong file.

    Declared before ``/{job_id}`` so the literal path always wins.
    """
    try:
        body = DetectionCommitRequest.model_validate_json(payload)
    except ValidationError as exc:
        raise AppError(
            ErrorCode.VALIDATION_FAILED,
            f"The reviewed rows could not be read ({exc.error_count()} problem(s)).",
        ) from exc
    job = await service.commit_reviewed(file.filename or "upload", _chunks(file), body)
    # Same follow-up as ``/confirm``: the offers for these products are searched in the background.
    background.add_task(discover_after_import, request.app, principal, job.id)
    return job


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
async def confirm(
    job_id: uuid.UUID,
    body: ConfirmRequest,
    request: Request,
    background: BackgroundTasks,
    principal: PrincipalDep,
    service: ServiceDep,
) -> ImportJobOut:
    """Confirm the reviewed rows, then look for suppliers of what was created.

    The response returns as soon as the rows are committed. The discovery search runs afterwards in
    a background task (``services/search/auto.py``), so nobody waits on the web and a failed search
    can never make a successful import look failed.
    """
    job = await service.confirm(job_id, body)
    background.add_task(discover_after_import, request.app, principal, job.id)
    return job


@router.post("/{job_id}/cancel", response_model=ImportJobOut)
async def cancel(job_id: uuid.UUID, service: ServiceDep) -> ImportJobOut:
    return await service.cancel(job_id)
