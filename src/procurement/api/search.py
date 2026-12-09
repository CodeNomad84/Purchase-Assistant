import uuid
from typing import Annotated

from fastapi import APIRouter, Query, Request

from procurement.api.deps import PrincipalDep, SessionDep
from procurement.core.config import Settings
from procurement.schemas.search import (
    FromImportOut,
    FromImportRequest,
    SearchHistoryItem,
    SearchResponse,
)
from procurement.services.search.from_import import FromImportSearch
from procurement.services.search.identity import SearchInput
from procurement.services.search.providers.base import SearchProvider
from procurement.services.search.service import SearchService

router = APIRouter(prefix="/api/v1/searches", tags=["search"])
RUN_PERMISSION = "search.run"  # may trigger provider calls
READ_PERMISSION = "catalog.read"  # may read stored results only


def _providers(request: Request) -> tuple[SearchProvider, SearchProvider | None]:
    """The paid provider plus the keyless free one (absent when the deployment disabled it)."""
    paid: SearchProvider = request.app.state.search_provider
    free: SearchProvider | None = getattr(request.app.state, "free_search_provider", None)
    return paid, free


def _service(request: Request, principal: PrincipalDep, session: SessionDep) -> SearchService:
    settings: Settings = request.app.state.settings
    paid, free = _providers(request)
    return SearchService(session, principal, settings, paid, free)


@router.post("", response_model=SearchResponse)
async def run_search(
    body: SearchInput, request: Request, principal: PrincipalDep, session: SessionDep
) -> SearchResponse:
    principal.require(RUN_PERMISSION)
    return await _service(request, principal, session).search(body)


@router.post("/from-import/{job_id}", response_model=FromImportOut)
async def search_from_import(
    job_id: uuid.UUID,
    body: FromImportRequest,
    request: Request,
    principal: PrincipalDep,
    session: SessionDep,
) -> FromImportOut:
    """Upload -> search: ask the web about every product one confirmed import created."""
    principal.require(RUN_PERMISSION)
    settings: Settings = request.app.state.settings
    paid, free = _providers(request)
    return await FromImportSearch(session, principal, settings, paid, free).run(
        job_id, mode=body.mode, max_products=body.max_products, external=body.external
    )


@router.get("", response_model=list[SearchHistoryItem])
async def history(
    request: Request,
    principal: PrincipalDep,
    session: SessionDep,
    q: Annotated[str | None, Query(max_length=200)] = None,
) -> list[SearchHistoryItem]:
    principal.require(READ_PERMISSION)
    return await _service(request, principal, session).history(q)


@router.get("/{search_id}", response_model=SearchResponse)
async def reopen(
    search_id: uuid.UUID, request: Request, principal: PrincipalDep, session: SessionDep
) -> SearchResponse:
    principal.require(READ_PERMISSION)
    return await _service(request, principal, session).get(search_id)


@router.post("/{search_id}/refresh", response_model=SearchResponse)
async def refresh(
    search_id: uuid.UUID, request: Request, principal: PrincipalDep, session: SessionDep
) -> SearchResponse:
    principal.require(RUN_PERMISSION)
    return await _service(request, principal, session).refresh(search_id)
