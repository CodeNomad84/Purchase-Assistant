"""Quotation API. Permissions (quote.read / quote.manage) are checked in the service."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends

from procurement.api.deps import PrincipalDep, SessionDep
from procurement.api.organization import require_capability
from procurement.schemas.organization_settings import Capability
from procurement.schemas.quotation import (
    QuotationCreate,
    QuotationListItem,
    QuotationOptions,
    QuotationOut,
    QuotationRevise,
)
from procurement.services.quotation.service import QuotationService

router = APIRouter(
    prefix="/api/v1/quotations",
    tags=["quotations"],
    dependencies=[require_capability(Capability.PROCUREMENT)],
)


async def _service(principal: PrincipalDep, session: SessionDep) -> QuotationService:
    return QuotationService(session, principal)


ServiceDep = Annotated[QuotationService, Depends(_service)]


@router.get("/options", response_model=QuotationOptions)
async def options(service: ServiceDep) -> QuotationOptions:
    return await service.options()


@router.get("", response_model=list[QuotationListItem])
async def list_quotations(
    service: ServiceDep, inquiry_id: uuid.UUID | None = None
) -> list[QuotationListItem]:
    return await service.list_quotations(inquiry_id)


@router.post("", response_model=QuotationOut, status_code=201)
async def create_quotation(body: QuotationCreate, service: ServiceDep) -> QuotationOut:
    return await service.create(body)


@router.get("/{quote_id}", response_model=QuotationOut)
async def get_quotation(quote_id: uuid.UUID, service: ServiceDep) -> QuotationOut:
    return await service.get(quote_id)


@router.post("/{quote_id}/revisions", response_model=QuotationOut, status_code=201)
async def revise_quotation(
    quote_id: uuid.UUID, body: QuotationRevise, service: ServiceDep
) -> QuotationOut:
    return await service.revise(quote_id, body)
