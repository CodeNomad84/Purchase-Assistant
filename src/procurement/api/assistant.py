"""AI command center: grounded chat, optionally with one attached document.

Grounding is deterministic (see ``services/assistant``): the model only phrases facts that SQL and
Decimal code already computed for this organization, and a reply that fails validation is discarded.
The ``/chat/file`` variant reads the upload through the existing detection pipeline - it creates no
import job and no business row, so attaching a document to a question never changes data.
"""

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile

from procurement.api.deps import PrincipalDep, SessionDep
from procurement.api.imports import ServiceDep as ImportServiceDep
from procurement.core.config import Settings
from procurement.schemas.assistant import MAX_QUESTION_CHARS, ChatReply, ChatRequest
from procurement.services.alerts.service import DEFAULT_WITHIN_DAYS, MAX_WITHIN_DAYS
from procurement.services.assistant.service import (
    CHAT_PERMISSION,
    AssistantService,
    attachment_summary,
)
from procurement.services.imports.files import CHUNK

router = APIRouter(prefix="/api/v1/assistant", tags=["assistant"])

# Used when the user attaches a file without typing a question.
DEFAULT_ATTACHMENT_QUESTION = "What is in this file, and what should I do with it next?"


def get_assistant_service(
    request: Request, principal: PrincipalDep, session: SessionDep
) -> AssistantService:
    principal.require(CHAT_PERMISSION)
    settings: Settings = request.app.state.settings
    return AssistantService(session, principal, settings)


ServiceDep = Annotated[AssistantService, Depends(get_assistant_service)]


async def _chunks(file: UploadFile) -> AsyncIterator[bytes]:
    while chunk := await file.read(CHUNK):
        yield chunk


@router.post("/chat", response_model=ChatReply)
async def chat(
    body: ChatRequest,
    service: ServiceDep,
    within_days: Annotated[int, Query(ge=1, le=MAX_WITHIN_DAYS)] = DEFAULT_WITHIN_DAYS,
) -> ChatReply:
    """Answer one question. ``within_days`` widens the same window the alerts board shows."""
    return await service.chat(body.message, within_days=within_days)


@router.post("/chat/file", response_model=ChatReply)
async def chat_with_file(
    service: ServiceDep,
    importer: ImportServiceDep,
    file: Annotated[UploadFile, File()],
    message: Annotated[str, Form()] = "",
    encoding: Annotated[str | None, Form()] = None,
    within_days: Annotated[int, Form(ge=1, le=MAX_WITHIN_DAYS)] = DEFAULT_WITHIN_DAYS,
) -> ChatReply:
    """Detect the attachment (no import), then answer with its reading in the context.

    The form field bypasses ``ChatRequest``'s validator, so the question is normalized here with the
    same whitespace rule before it reaches the service.
    """
    question = " ".join(message.split())[:MAX_QUESTION_CHARS] or DEFAULT_ATTACHMENT_QUESTION
    detection = await importer.detect(file.filename or "upload", _chunks(file), encoding or None)
    return await service.chat(
        question,
        attachment=attachment_summary(detection),
        within_days=within_days,
    )
