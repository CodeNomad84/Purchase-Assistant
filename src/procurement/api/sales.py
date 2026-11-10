"""Customer-facing sales API. Permissions are checked in the service."""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Response

from procurement.api.deps import PrincipalDep, SessionDep
from procurement.api.organization import require_capability
from procurement.models.enums import SalesRequestStatus
from procurement.schemas.organization_settings import Capability
from procurement.schemas.sales import (
    CustomerCreate,
    CustomerOut,
    CustomerPage,
    CustomerQuoteCreate,
    CustomerQuoteOut,
    CustomerQuoteRevisionCreate,
    CustomerUpdate,
    SalesRequestCreate,
    SalesRequestOut,
    SalesRequestPage,
    SalesRequestTransition,
    SalesRequestUpdate,
)
from procurement.services.sales.documents import QuoteDocumentFormat
from procurement.services.sales.service import SalesService

router = APIRouter(
    prefix="/api/v1",
    tags=["sales"],
    dependencies=[require_capability(Capability.SALES)],
)


async def _service(principal: PrincipalDep, session: SessionDep) -> SalesService:
    return SalesService(session, principal)


ServiceDep = Annotated[SalesService, Depends(_service)]

Action = Literal["submit", "send", "cancel", "close", "accept", "reject"]


# -------------------------------------------------------------------------------- customers
@router.get("/customers", response_model=CustomerPage)
async def list_customers(
    service: ServiceDep,
    q: Annotated[str | None, Query(max_length=100)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> CustomerPage:
    return await service.list_customers(q=q, limit=limit, offset=offset)


@router.post("/customers", response_model=CustomerOut, status_code=201)
async def create_customer(body: CustomerCreate, service: ServiceDep) -> CustomerOut:
    return await service.create_customer(body)


@router.get("/customers/{customer_id}", response_model=CustomerOut)
async def get_customer(customer_id: uuid.UUID, service: ServiceDep) -> CustomerOut:
    return await service.get_customer(customer_id)


@router.put("/customers/{customer_id}", response_model=CustomerOut)
async def update_customer(
    customer_id: uuid.UUID, body: CustomerUpdate, service: ServiceDep
) -> CustomerOut:
    return await service.update_customer(customer_id, body)


# ---------------------------------------------------------------------------- sales requests
@router.get("/sales-requests", response_model=SalesRequestPage)
async def list_requests(
    service: ServiceDep,
    q: Annotated[str | None, Query(max_length=100)] = None,
    status: SalesRequestStatus | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> SalesRequestPage:
    return await service.list_requests(q=q, status=status, limit=limit, offset=offset)


@router.post("/sales-requests", response_model=SalesRequestOut, status_code=201)
async def create_request(body: SalesRequestCreate, service: ServiceDep) -> SalesRequestOut:
    return await service.create_request(body)


@router.get("/sales-requests/{request_id}", response_model=SalesRequestOut)
async def get_request(request_id: uuid.UUID, service: ServiceDep) -> SalesRequestOut:
    return await service.get_request(request_id)


@router.put("/sales-requests/{request_id}", response_model=SalesRequestOut)
async def update_request(
    request_id: uuid.UUID, body: SalesRequestUpdate, service: ServiceDep
) -> SalesRequestOut:
    return await service.update_request(request_id, body)


@router.post("/sales-requests/{request_id}/{action}", response_model=SalesRequestOut)
async def transition_request(
    request_id: uuid.UUID, action: Action, body: SalesRequestTransition, service: ServiceDep
) -> SalesRequestOut:
    return await service.transition_request(request_id, action, body)


# ------------------------------------------------------------------------- customer quotations
@router.post("/customer-quotes", response_model=CustomerQuoteOut, status_code=201)
async def create_quote(body: CustomerQuoteCreate, service: ServiceDep) -> CustomerQuoteOut:
    return await service.create_quote(body)


@router.get("/customer-quotes/{quote_id}", response_model=CustomerQuoteOut)
async def get_quote(quote_id: uuid.UUID, service: ServiceDep) -> CustomerQuoteOut:
    return await service.get_quote(quote_id)


@router.post("/customer-quotes/{quote_id}/revisions", response_model=CustomerQuoteOut)
async def add_revision(
    quote_id: uuid.UUID, body: CustomerQuoteRevisionCreate, service: ServiceDep
) -> CustomerQuoteOut:
    return await service.add_revision(quote_id, body)


@router.post("/customer-quotes/{quote_id}/ready", response_model=CustomerQuoteOut)
async def ready_quote(quote_id: uuid.UUID, service: ServiceDep) -> CustomerQuoteOut:
    return await service.ready_quote(quote_id)


@router.get("/customer-quotes/{quote_id}/document")
async def quote_document(
    quote_id: uuid.UUID,
    service: ServiceDep,
    doc_format: Annotated[QuoteDocumentFormat, Query(alias="format")] = "pdf",
) -> Response:
    content, filename, media_type = await service.quote_document(quote_id, fmt=doc_format)
    disposition = "attachment" if doc_format == "docx" else "inline"
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'{disposition}; filename="{filename}"'},
    )
