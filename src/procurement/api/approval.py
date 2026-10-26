"""Review & approval API. Permissions and workflow state are enforced in the service."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Response

from procurement.api.deps import PrincipalDep, SessionDep
from procurement.api.organization import require_capability
from procurement.schemas.approval import (
    ApprovalListItem,
    ApprovalOut,
    DecideStep,
    PolicyIn,
    PolicyOut,
    SubmitForApproval,
)
from procurement.schemas.organization_settings import Capability
from procurement.services.approval.service import ApprovalService

router = APIRouter(
    prefix="/api/v1/approvals",
    tags=["approval"],
    dependencies=[require_capability(Capability.PROCUREMENT)],
)


async def _service(principal: PrincipalDep, session: SessionDep) -> ApprovalService:
    return ApprovalService(session, principal)


ServiceDep = Annotated[ApprovalService, Depends(_service)]


@router.get("/policy", response_model=PolicyOut)
async def get_policy(service: ServiceDep) -> PolicyOut:
    return await service.get_policy()


@router.put("/policy", response_model=PolicyOut)
async def set_policy(body: PolicyIn, service: ServiceDep) -> PolicyOut:
    return await service.set_policy(body)


@router.get("", response_model=list[ApprovalListItem])
async def list_requests(
    service: ServiceDep,
    scope: Annotated[str | None, Query(pattern="^(pending_for_me|requested_by_me|all)$")] = None,
) -> list[ApprovalListItem]:
    return await service.list_requests(scope)


@router.post("", response_model=ApprovalOut)
async def submit(
    body: SubmitForApproval,
    response: Response,
    service: ServiceDep,
    idempotency_key: Annotated[str | None, Header(max_length=100)] = None,
) -> ApprovalOut:
    """201 for a new request; 200 when the open (or same-key) request is returned unchanged."""
    out, created = await service.submit(body, idempotency_key)
    response.status_code = 201 if created else 200
    return out


@router.get("/{request_id}", response_model=ApprovalOut)
async def get_request(request_id: uuid.UUID, service: ServiceDep) -> ApprovalOut:
    return await service.get(request_id)


@router.post("/{request_id}/steps/{step_id}/decision", response_model=ApprovalOut)
async def decide(
    request_id: uuid.UUID, step_id: uuid.UUID, body: DecideStep, service: ServiceDep
) -> ApprovalOut:
    return await service.decide(request_id, step_id, body)
