"""Deterministic follow-up board.

Read-only and scoped by the authenticated principal: the service decides which sections the caller
may see (read permission per section, plus the confidential rule for private sales requests).
"""

from typing import Annotated

from fastapi import APIRouter, Query

from procurement.api.deps import PrincipalDep, SessionDep
from procurement.schemas.alerts import AlertsOut
from procurement.services.alerts.service import (
    DEFAULT_WITHIN_DAYS,
    MAX_WITHIN_DAYS,
    AlertService,
)

router = APIRouter(prefix="/api/v1", tags=["alerts"])

DASHBOARD_PERMISSION = "catalog.read"


@router.get("/alerts", response_model=AlertsOut)
async def alerts(
    principal: PrincipalDep,
    session: SessionDep,
    within_days: Annotated[int, Query(ge=1, le=MAX_WITHIN_DAYS)] = DEFAULT_WITHIN_DAYS,
) -> AlertsOut:
    """Stored deadlines and validity dates that are due, overdue or running out."""
    principal.require(DASHBOARD_PERMISSION)
    return await AlertService(session, principal).collect(within_days=within_days)
