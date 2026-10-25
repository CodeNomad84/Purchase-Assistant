import uuid
from typing import Annotated

from fastapi import APIRouter, Query, Request

from procurement.api.deps import PrincipalDep, SessionDep
from procurement.core.config import Settings
from procurement.schemas.search import SearchHistoryItem, SearchResponse
from procurement.services.search.identity import SearchInput
from procurement.services.search.providers.base import SearchProvider
from procurement.services.search.service import SearchService

router = APIRouter(prefix="/api/v1/searches", tags=["search"])
RUN_PERMISSION = "search.run"  # may trigger provider calls
READ_PERMISSION = "catalog.read"  # may read stored results only


def _service(request: Request, principal: PrincipalDep, session: SessionDep) -> SearchService:
    settings: Settings = request.app.state.settings
    provider: SearchProvider = request.app.state.search_provider
    return SearchService(session, principal, settings, provider)


@router.post("", response_model=SearchResponse)
async def run_search(
    body: SearchInput, request: Request, principal: PrincipalDep, session: SessionDep
) -> SearchResponse:
    principal.require(RUN_PERMISSION)
    return await _service(request, principal, session).search(body)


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
