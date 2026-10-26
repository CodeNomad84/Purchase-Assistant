"""Request (RFQ) lifecycle: one explicit transition table, no generic workflow engine.

    draft --submit--> open --(comparison created)--> evaluation --(submitted for approval)-->
    approval_pending --(all steps approved)--> approved
                     --(rejected)-----------> rejected
                     --(changes requested / superseded)--> evaluation
    draft | open | evaluation --cancel--> cancelled
    open | evaluation | approved | rejected --close--> closed
    imported behaves like open (legacy imports).

Two kinds of transition, enforced by ``ACTORS``:
* MANUAL transitions are requested by a user through the RFQ endpoints (submit, cancel, close);
* SYSTEM transitions are made only by the comparison / approval services as a consequence of
  their own records. A client can never set EVALUATION, APPROVAL_PENDING, APPROVED or REJECTED.
Every transition locks the inquiry row, is checked against this table, and writes an audit entry.
Existing comparison and approval records are never modified by a lifecycle change.
"""

import uuid
from enum import StrEnum
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from procurement.core.errors import AppError, ErrorCode
from procurement.models import AuditLog, Inquiry
from procurement.models.enums import InquiryStatus as S

# Statuses in which supplier quotations may be entered, imported or revised.
ACCEPTS_QUOTATIONS: Final = (S.OPEN, S.IMPORTED, S.EVALUATION)
# Statuses in which a comparison may be created.
ACCEPTS_COMPARISON: Final = (S.OPEN, S.IMPORTED, S.EVALUATION)
TERMINAL: Final = (S.CLOSED, S.CANCELLED)


class Actor(StrEnum):
    MANUAL = "manual"
    SYSTEM = "system"


TRANSITIONS: Final[dict[S, dict[S, Actor]]] = {
    S.DRAFT: {S.OPEN: Actor.MANUAL, S.CANCELLED: Actor.MANUAL},
    S.OPEN: {S.EVALUATION: Actor.SYSTEM, S.CANCELLED: Actor.MANUAL, S.CLOSED: Actor.MANUAL},
    S.IMPORTED: {S.EVALUATION: Actor.SYSTEM, S.CANCELLED: Actor.MANUAL, S.CLOSED: Actor.MANUAL},
    S.EVALUATION: {
        S.APPROVAL_PENDING: Actor.SYSTEM,
        S.CANCELLED: Actor.MANUAL,
        S.CLOSED: Actor.MANUAL,
    },
    S.APPROVAL_PENDING: {
        S.EVALUATION: Actor.SYSTEM,
        S.APPROVED: Actor.SYSTEM,
        S.REJECTED: Actor.SYSTEM,
    },
    S.APPROVED: {S.CLOSED: Actor.MANUAL},
    S.REJECTED: {S.CLOSED: Actor.MANUAL},
    S.CLOSED: {},
    S.CANCELLED: {},
}
MANUAL_ACTIONS: Final[dict[str, S]] = {"submit": S.OPEN, "cancel": S.CANCELLED, "close": S.CLOSED}


def allowed(current: S, target: S, actor: Actor) -> bool:
    return TRANSITIONS.get(current, {}).get(target) is actor


def manual_actions(current: S) -> list[str]:
    """Names of the user-requested transitions available from ``current``."""
    return [a for a, t in MANUAL_ACTIONS.items() if allowed(current, t, Actor.MANUAL)]


def describe(status: S) -> str:
    return status.value.replace("_", " ")


def check(inquiry: Inquiry, target: S, actor: Actor) -> None:
    if not allowed(inquiry.status, target, actor):
        raise AppError(
            ErrorCode.RFQ_INVALID_STATE,
            f"Request {inquiry.reference} is {describe(inquiry.status)}; it cannot move to "
            f"{describe(target)}.",
        )


def move(
    session: AsyncSession,
    inquiry: Inquiry,
    target: S,
    *,
    actor: Actor,
    actor_user_id: uuid.UUID,
    trigger: str,
    reason: str | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    """Apply a transition on an inquiry the caller has already locked. Raises when not allowed."""
    check(inquiry, target, actor)
    details: dict[str, Any] = {
        "from": inquiry.status.value,
        "to": target.value,
        "trigger": trigger,
        "reference": inquiry.reference,
    }
    if reason:
        details["reason"] = reason
    if extra:
        details.update(extra)
    inquiry.status = target
    session.add(
        AuditLog(
            organization_id=inquiry.organization_id,
            actor_user_id=actor_user_id,
            action="rfq.status_changed",
            entity_type="inquiry",
            entity_id=inquiry.id,
            details=details,
        )
    )


async def lock_inquiry(
    session: AsyncSession, organization_id: uuid.UUID, inquiry_id: uuid.UUID, *, share: bool = False
) -> Inquiry:
    """Row-lock an inquiry (FOR UPDATE, or FOR SHARE to stop it moving while a dependent write
    such as a quotation is validated)."""
    inquiry = (
        await session.execute(
            select(Inquiry)
            .where(Inquiry.organization_id == organization_id, Inquiry.id == inquiry_id)
            .with_for_update(read=share)
        )
    ).scalar_one_or_none()
    if inquiry is None:
        raise AppError(ErrorCode.NOT_FOUND, "Request not found")
    return inquiry


async def system_move(
    session: AsyncSession,
    organization_id: uuid.UUID,
    inquiry_id: uuid.UUID,
    target: S,
    *,
    actor_user_id: uuid.UUID,
    trigger: str,
    only_from: tuple[S, ...] | None = None,
    extra: dict[str, Any] | None = None,
) -> bool:
    """Consequence of a comparison / approval event. With ``only_from`` the move is skipped (and
    False returned) when the inquiry is elsewhere, e.g. already past that stage; otherwise an
    impossible transition raises."""
    inquiry = await lock_inquiry(session, organization_id, inquiry_id)
    if only_from is not None and inquiry.status not in only_from:
        return False
    move(
        session,
        inquiry,
        target,
        actor=Actor.SYSTEM,
        actor_user_id=actor_user_id,
        trigger=trigger,
        extra=extra,
    )
    return True
