"""Comparison API. Requires the procurement capability; permissions are checked in the service."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends

from procurement.api.deps import PrincipalDep, SessionDep
from procurement.api.organization import require_capability
from procurement.schemas.comparison import (
    ComparableInquiry,
    ComparisonListItem,
    ComparisonOut,
    CreateComparison,
    Recommend,
    UpdateComparison,
)
from procurement.schemas.organization_settings import Capability
from procurement.services.comparison.service import ComparisonService

router = APIRouter(
    prefix="/api/v1/comparisons",
    tags=["comparison"],
    dependencies=[require_capability(Capability.PROCUREMENT)],
)


async def _service(principal: PrincipalDep, session: SessionDep) -> ComparisonService:
    return ComparisonService(session, principal)


ServiceDep = Annotated[ComparisonService, Depends(_service)]


@router.get("/inquiries", response_model=list[ComparableInquiry])
async def comparable_inquiries(service: ServiceDep) -> list[ComparableInquiry]:
    return await service.comparable_inquiries()


@router.get("", response_model=list[ComparisonListItem])
async def list_comparisons(service: ServiceDep) -> list[ComparisonListItem]:
    return await service.list_comparisons()


@router.post("", response_model=ComparisonOut, status_code=201)
async def create_comparison(body: CreateComparison, service: ServiceDep) -> ComparisonOut:
    return await service.create(body)


@router.get("/{comparison_id}", response_model=ComparisonOut)
async def get_comparison(comparison_id: uuid.UUID, service: ServiceDep) -> ComparisonOut:
    return await service.get(comparison_id)


@router.put("/{comparison_id}", response_model=ComparisonOut)
async def update_comparison(
    comparison_id: uuid.UUID, body: UpdateComparison, service: ServiceDep
) -> ComparisonOut:
    return await service.update(comparison_id, body)


@router.post("/{comparison_id}/recommendation", response_model=ComparisonOut)
async def recommend(
    comparison_id: uuid.UUID, body: Recommend, service: ServiceDep
) -> ComparisonOut:
    return await service.recommend(comparison_id, body)
