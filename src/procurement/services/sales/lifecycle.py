"""Customer-request lifecycle: one explicit transition table, no generic workflow engine.

    draft --submit--> open --send--> sent --accept--> accepted --close--> closed
                                              \\--reject--> rejected --close--> closed
    draft | open --cancel--> cancelled
    open | sent | accepted | rejected --close--> closed

Every transition is a manual, audited action by a user; the request's version is the optimistic
lock. Sending additionally requires a READY customer quotation and the ``customer_quote.send``
permission (human approval before anything goes out).
"""

import uuid
from enum import StrEnum
from typing import Any, Final

from sqlalchemy.ext.asyncio import AsyncSession

from procurement.core.errors import AppError, ErrorCode
from procurement.models import AuditLog, SalesRequest
from procurement.models.enums import SalesRequestStatus as S


class Actor(StrEnum):
    MANUAL = "manual"


TRANSITIONS: Final[dict[S, dict[S, Actor]]] = {
    S.DRAFT: {S.OPEN: Actor.MANUAL, S.CANCELLED: Actor.MANUAL},
    S.OPEN: {S.SENT: Actor.MANUAL, S.CANCELLED: Actor.MANUAL, S.CLOSED: Actor.MANUAL},
    S.SENT: {S.ACCEPTED: Actor.MANUAL, S.REJECTED: Actor.MANUAL, S.CLOSED: Actor.MANUAL},
    S.ACCEPTED: {S.CLOSED: Actor.MANUAL},
    S.REJECTED: {S.CLOSED: Actor.MANUAL},
    S.CLOSED: {},
    S.CANCELLED: {},
}
MANUAL_ACTIONS: Final[dict[str, S]] = {
    "submit": S.OPEN,
    "send": S.SENT,
    "accept": S.ACCEPTED,
    "reject": S.REJECTED,
    "cancel": S.CANCELLED,
    "close": S.CLOSED,
}
TERMINAL: Final = (S.CLOSED, S.CANCELLED)


def allowed(current: S, target: S) -> bool:
    return TRANSITIONS.get(current, {}).get(target) is Actor.MANUAL


def manual_actions(current: S) -> list[str]:
    return [a for a, t in MANUAL_ACTIONS.items() if allowed(current, t)]


def describe(status: S) -> str:
    return status.value.replace("_", " ")


def check(request: SalesRequest, target: S) -> None:
    if not allowed(request.status, target):
        raise AppError(
            ErrorCode.SALES_INVALID_STATE,
            f"Request {request.reference} is {describe(request.status)}; it cannot move to "
            f"{describe(target)}.",
        )


def move(
    session: AsyncSession,
    request: SalesRequest,
    target: S,
    *,
    actor_user_id: uuid.UUID,
    reason: str | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    """Apply a transition on a request the caller has already locked. Raises when not allowed."""
    check(request, target)
    details: dict[str, Any] = {
        "from": request.status.value,
        "to": target.value,
        "reference": request.reference,
    }
    if reason:
        details["reason"] = reason
    if extra:
        details.update(extra)
    request.status = target
    session.add(
        AuditLog(
            organization_id=request.organization_id,
            actor_user_id=actor_user_id,
            action="sales.status_changed",
            entity_type="sales_request",
            entity_id=request.id,
            details=details,
        )
    )
