"""RFQ (purchase request) API. Permissions (inquiry.read / inquiry.manage) are checked in the
service."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from procurement.api.deps import PrincipalDep, SessionDep
from procurement.api.organization import require_capability
from procurement.models.enums import InquiryStatus
from procurement.schemas.organization_settings import Capability
from procurement.schemas.rfq import RfqCreate, RfqOut, RfqPage, RfqTransition, RfqUpdate
from procurement.services.rfq.service import RfqService

router = APIRouter(
    prefix="/api/v1/rfqs",
    tags=["rfqs"],
    dependencies=[require_capability(Capability.PROCUREMENT)],
)


async def _service(principal: PrincipalDep, session: SessionDep) -> RfqService:
    return RfqService(session, principal)


ServiceDep = Annotated[RfqService, Depends(_service)]


@router.get("", response_model=RfqPage)
async def list_rfqs(
    service: ServiceDep,
    q: Annotated[str | None, Query(max_length=100)] = None,
    status: InquiryStatus | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> RfqPage:
    return await service.list_rfqs(q=q, status=status, limit=limit, offset=offset)


@router.post("", response_model=RfqOut, status_code=201)
async def create_rfq(body: RfqCreate, service: ServiceDep) -> RfqOut:
    return await service.create(body)


@router.get("/{inquiry_id}", response_model=RfqOut)
async def get_rfq(inquiry_id: uuid.UUID, service: ServiceDep) -> RfqOut:
    return await service.get(inquiry_id)


@router.put("/{inquiry_id}", response_model=RfqOut)
async def update_rfq(inquiry_id: uuid.UUID, body: RfqUpdate, service: ServiceDep) -> RfqOut:
    return await service.update(inquiry_id, body)


@router.post("/{inquiry_id}/submit", response_model=RfqOut)
async def submit_rfq(inquiry_id: uuid.UUID, body: RfqTransition, service: ServiceDep) -> RfqOut:
    return await service.submit(inquiry_id, body)


@router.post("/{inquiry_id}/cancel", response_model=RfqOut)
async def cancel_rfq(inquiry_id: uuid.UUID, body: RfqTransition, service: ServiceDep) -> RfqOut:
    return await service.cancel(inquiry_id, body)


@router.post("/{inquiry_id}/close", response_model=RfqOut)
async def close_rfq(inquiry_id: uuid.UUID, body: RfqTransition, service: ServiceDep) -> RfqOut:
    return await service.close(inquiry_id, body)
