import uuid
from typing import Annotated

from fastapi import APIRouter, Query

from procurement.api.deps import PrincipalDep, SessionDep
from procurement.schemas.products import ProductDetail, ProductPage
from procurement.services.catalog import CatalogService

router = APIRouter(prefix="/api/v1/products", tags=["catalog"])
READ_PERMISSION = "catalog.read"


@router.get("", response_model=ProductPage)
async def list_products(
    principal: PrincipalDep,
    session: SessionDep,
    q: Annotated[str | None, Query(max_length=200)] = None,
    category: Annotated[str | None, Query(max_length=100)] = None,
    needs_review: bool | None = None,
    sort: Annotated[str, Query(pattern="^(name|updated)$")] = "name",
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 25,
) -> ProductPage:
    principal.require(READ_PERMISSION)
    return await CatalogService(session, principal.organization_id).search(
        q=q, category=category, needs_review=needs_review, sort=sort, page=page, page_size=page_size
    )


@router.get("/categories", response_model=list[str])
async def categories(principal: PrincipalDep, session: SessionDep) -> list[str]:
    principal.require(READ_PERMISSION)
    return await CatalogService(session, principal.organization_id).categories()


@router.get("/{product_id}", response_model=ProductDetail)
async def product_detail(
    product_id: uuid.UUID, principal: PrincipalDep, session: SessionDep
) -> ProductDetail:
    principal.require(READ_PERMISSION)
    return await CatalogService(session, principal.organization_id).detail(product_id)
