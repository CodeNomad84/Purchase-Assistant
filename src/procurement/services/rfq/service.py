"""RFQ (purchase request) management: create, edit drafts, submit, cancel/close, list, read.

Rules enforced here, never by the UI:
* everything is scoped to the caller's organization; a foreign id is "not found";
* permission ``inquiry.read`` reads, ``inquiry.manage`` writes - and a write also needs to be the
  requester or hold ``comparison.manage`` (procurement staff), so requesters cannot touch each
  other's drafts;
* only drafts are editable (their lines are what quotations will answer, so they freeze on
  submission); edits are optimistic-locked on ``Inquiry.version``;
* lifecycle moves follow services/rfq/lifecycle.py; the history shown is read from the
  append-only audit log. Nothing here creates suppliers, quotations or purchase orders.
"""

import re
import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from procurement.api.deps import Principal
from procurement.core.clock import utcnow
from procurement.core.errors import AppError, ErrorCode
from procurement.models import (
    ApprovalRequest,
    AuditLog,
    Comparison,
    Inquiry,
    LineItem,
    Quote,
    QuoteRevision,
    Supplier,
    User,
)
from procurement.models.enums import InquiryStatus as S
from procurement.schemas.rfq import (
    RfqApprovalLink,
    RfqComparisonLink,
    RfqContent,
    RfqCreate,
    RfqEvent,
    RfqLineOut,
    RfqListItem,
    RfqOut,
    RfqPage,
    RfqQuoteLink,
    RfqTransition,
    RfqUpdate,
)
from procurement.services.rfq import lifecycle as lc

READ = "inquiry.read"
MANAGE = "inquiry.manage"
STAFF = "comparison.manage"
PAGE_MAX = 100
_REF = re.compile(r"^RFQ-(\d{4})-(\d+)$")


def _like(term: str) -> str:
    return "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


class RfqService:
    def __init__(self, session: AsyncSession, principal: Principal) -> None:
        self._s = session
        self._p = principal
        self._org = principal.organization_id

    # ------------------------------------------------------------------ reads
    async def list_rfqs(
        self, *, q: str | None, status: S | None, limit: int, offset: int
    ) -> RfqPage:
        self._p.require(READ)
        limit = max(1, min(limit, PAGE_MAX))
        conditions: list[Any] = [Inquiry.organization_id == self._org]
        if q and q.strip():
            pattern = _like(q.strip())
            conditions.append(
                or_(
                    Inquiry.reference.ilike(pattern, escape="\\"),
                    Inquiry.title.ilike(pattern, escape="\\"),
                )
            )
        if status is not None:
            conditions.append(Inquiry.status == status)
        total = (
            await self._s.execute(select(func.count()).select_from(Inquiry).where(*conditions))
        ).scalar_one()
        lines = (
            select(LineItem.inquiry_id, func.count().label("n"))
            .where(LineItem.organization_id == self._org)
            .group_by(LineItem.inquiry_id)
            .subquery()
        )
        quotes = (
            select(Quote.inquiry_id, func.count().label("n"))
            .where(Quote.organization_id == self._org)
            .group_by(Quote.inquiry_id)
            .subquery()
        )
        rows = (
            await self._s.execute(
                select(Inquiry, User.display_name, lines.c.n, quotes.c.n)
                .outerjoin(User, User.id == Inquiry.created_by_user_id)
                .outerjoin(lines, lines.c.inquiry_id == Inquiry.id)
                .outerjoin(quotes, quotes.c.inquiry_id == Inquiry.id)
                .where(*conditions)
                .order_by(Inquiry.created_at.desc(), Inquiry.id)
                .limit(limit)
                .offset(max(0, offset))
            )
        ).all()
        return RfqPage(
            items=[
                RfqListItem(
                    id=i.id,
                    reference=i.reference,
                    title=i.title,
                    status=i.status,
                    requester_name=name,
                    line_count=int(n_lines or 0),
                    quote_count=int(n_quotes or 0),
                    created_at=i.created_at,
                    updated_at=i.updated_at,
                )
                for i, name, n_lines, n_quotes in rows
            ],
            total=int(total),
        )

    async def get(self, inquiry_id: uuid.UUID) -> RfqOut:
        self._p.require(READ)
        return await self._render(await self._load(inquiry_id))

    # ------------------------------------------------------------------ writes
    async def create(self, body: RfqCreate) -> RfqOut:
        self._p.require(MANAGE)
        reference = body.reference
        if reference is None:
            reference = await self._next_reference()
        elif await self._reference_exists(reference):
            raise AppError(
                ErrorCode.RFQ_CONFLICT, f"A request with reference {reference!r} already exists."
            )
        inquiry = Inquiry(
            organization_id=self._org,
            reference=reference,
            title=body.title,
            description=body.description,
            status=S.DRAFT,
            version=1,
            created_by_user_id=self._p.user_id,
        )
        self._s.add(inquiry)
        try:
            await self._s.flush()
        except IntegrityError as exc:
            await self._s.rollback()
            raise AppError(
                ErrorCode.RFQ_CONFLICT,
                f"A request with reference {reference!r} already exists.",
            ) from exc
        await self._write_lines(inquiry.id, [], body)
        self._audit(
            "rfq.created",
            inquiry,
            {"reference": reference, "lines": len(body.lines)},
        )
        await self._s.commit()
        return await self._render(inquiry)

    async def update(self, inquiry_id: uuid.UUID, body: RfqUpdate) -> RfqOut:
        self._p.require(MANAGE)
        inquiry = await lc.lock_inquiry(self._s, self._org, inquiry_id)
        self._require_modify(inquiry)
        self._check_version(inquiry, body.expected_version)
        if inquiry.status is not S.DRAFT:
            raise AppError(
                ErrorCode.RFQ_INVALID_STATE,
                f"Request {inquiry.reference} is {lc.describe(inquiry.status)}; only drafts can "
                "be edited.",
            )
        changed: list[str] = []
        if inquiry.title != body.title:
            inquiry.title = body.title
            changed.append("title")
        if inquiry.description != body.description:
            inquiry.description = body.description
            changed.append("description")
        existing = await self._line_rows(inquiry.id)
        try:
            if await self._write_lines(inquiry.id, existing, body):
                changed.append("lines")
            await self._s.flush()
        except IntegrityError as exc:  # a legacy import record still points at a removed line
            await self._s.rollback()
            raise AppError(
                ErrorCode.RFQ_INVALID,
                "A line that came from an import cannot be removed from this request.",
            ) from exc
        if changed:
            inquiry.version += 1
            self._audit("rfq.updated", inquiry, {"changed": changed, "lines": len(body.lines)})
        await self._s.commit()
        return await self._render(inquiry)

    async def submit(self, inquiry_id: uuid.UUID, body: RfqTransition) -> RfqOut:
        return await self._transition(inquiry_id, body, "submit")

    async def cancel(self, inquiry_id: uuid.UUID, body: RfqTransition) -> RfqOut:
        if body.reason is None:
            raise AppError(ErrorCode.RFQ_INVALID, "A reason is required to cancel a request.")
        return await self._transition(inquiry_id, body, "cancel")

    async def close(self, inquiry_id: uuid.UUID, body: RfqTransition) -> RfqOut:
        return await self._transition(inquiry_id, body, "close")

    async def _transition(self, inquiry_id: uuid.UUID, body: RfqTransition, action: str) -> RfqOut:
        self._p.require(MANAGE)
        inquiry = await lc.lock_inquiry(self._s, self._org, inquiry_id)
        self._require_modify(inquiry)
        self._check_version(inquiry, body.expected_version)
        target = lc.MANUAL_ACTIONS[action]
        lc.check(inquiry, target, lc.Actor.MANUAL)
        if action == "submit":
            problems = await self._submit_problems(inquiry)
            if problems:
                raise AppError(ErrorCode.RFQ_INVALID, "; ".join(problems))
        lc.move(
            self._s,
            inquiry,
            target,
            actor=lc.Actor.MANUAL,
            actor_user_id=self._p.user_id,
            trigger=action,
            reason=body.reason,
        )
        inquiry.version += 1
        await self._s.commit()
        return await self._render(inquiry)

    # ------------------------------------------------------------------ internals
    def _require_modify(self, inquiry: Inquiry) -> None:
        if inquiry.created_by_user_id != self._p.user_id and STAFF not in self._p.permissions:
            raise AppError(
                ErrorCode.FORBIDDEN, "Only the requester or procurement staff can change a request."
            )

    @staticmethod
    def _check_version(inquiry: Inquiry, expected: int) -> None:
        if inquiry.version != expected:
            raise AppError(
                ErrorCode.RFQ_CONFLICT,
                f"The request was changed by someone else (current version {inquiry.version}). "
                "Reload and try again.",
            )

    async def _submit_problems(self, inquiry: Inquiry) -> list[str]:
        problems = []
        if not (inquiry.title or "").strip():
            problems.append("a title is required")
        lines = await self._line_rows(inquiry.id)
        if not lines:
            problems.append("add at least one item before submitting")
        for ln in lines:
            if not (ln.unit or "").strip():
                problems.append(f"line {ln.line_number} needs a unit")
        return problems

    async def _reference_exists(self, reference: str) -> bool:
        return (
            await self._s.execute(
                select(Inquiry.id).where(
                    Inquiry.organization_id == self._org, Inquiry.reference == reference
                )
            )
        ).first() is not None

    async def _next_reference(self) -> str:
        """RFQ-<year>-<n>, n one above the highest used this year. Serialized per organization."""
        await self._s.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
            {"k": f"rfq-reference:{self._org}"},
        )
        year = utcnow().year
        refs = (
            await self._s.execute(
                select(Inquiry.reference).where(
                    Inquiry.organization_id == self._org,
                    Inquiry.reference.like(f"RFQ-{year}-%"),
                )
            )
        ).scalars()
        numbers = [
            int(m.group(2)) for r in refs if (m := _REF.match(r)) and int(m.group(1)) == year
        ]
        return f"RFQ-{year}-{max(numbers, default=0) + 1:04d}"

    async def _line_rows(self, inquiry_id: uuid.UUID) -> Sequence[LineItem]:
        return (
            (
                await self._s.execute(
                    select(LineItem)
                    .where(LineItem.organization_id == self._org, LineItem.inquiry_id == inquiry_id)
                    .order_by(LineItem.line_number)
                )
            )
            .scalars()
            .all()
        )

    async def _write_lines(
        self, inquiry_id: uuid.UUID, existing: Sequence[LineItem], body: RfqContent
    ) -> bool:
        """Make the stored lines equal ``body.lines`` (numbered by position). Existing rows are
        updated in place; returns True when anything changed."""
        changed = len(existing) != len(body.lines)
        for index, new in enumerate(body.lines, start=1):
            if index <= len(existing):
                row = existing[index - 1]
                values = (new.description, new.specification, new.quantity, new.unit, new.needed_by)
                current = (
                    row.description,
                    row.specification,
                    row.quantity,
                    row.unit,
                    row.needed_by,
                )
                if values != current:
                    row.description = new.description
                    row.specification = new.specification
                    row.quantity = new.quantity
                    row.unit = new.unit
                    row.needed_by = new.needed_by
                    changed = True
            else:
                self._s.add(
                    LineItem(
                        organization_id=self._org,
                        inquiry_id=inquiry_id,
                        line_number=index,
                        description=new.description,
                        specification=new.specification,
                        quantity=new.quantity,
                        unit=new.unit,
                        needed_by=new.needed_by,
                    )
                )
        for row in existing[len(body.lines) :]:
            await self._s.delete(row)
        return changed

    def _audit(self, action: str, inquiry: Inquiry, details: dict[str, Any]) -> None:
        self._s.add(
            AuditLog(
                organization_id=self._org,
                actor_user_id=self._p.user_id,
                action=action,
                entity_type="inquiry",
                entity_id=inquiry.id,
                details=details,
            )
        )

    async def _load(self, inquiry_id: uuid.UUID) -> Inquiry:
        inquiry = (
            await self._s.execute(
                select(Inquiry).where(
                    Inquiry.organization_id == self._org, Inquiry.id == inquiry_id
                )
            )
        ).scalar_one_or_none()
        if inquiry is None:  # also another tenant's request: existence is not revealed
            raise AppError(ErrorCode.NOT_FOUND, "Request not found")
        return inquiry

    async def _render(self, inquiry: Inquiry) -> RfqOut:
        org = self._org
        requester = (
            await self._s.execute(
                select(User.display_name).where(User.id == inquiry.created_by_user_id)
            )
        ).scalar_one_or_none()
        lines = await self._line_rows(inquiry.id)
        newest = (
            select(
                QuoteRevision.quote_id.label("quote_id"),
                func.max(QuoteRevision.revision_number).label("n"),
            )
            .where(QuoteRevision.organization_id == org)
            .group_by(QuoteRevision.quote_id)
            .subquery()
        )
        quote_rows = (
            await self._s.execute(
                select(Quote, Supplier.name, QuoteRevision, newest.c.n)
                .join(
                    Supplier,
                    (Supplier.organization_id == Quote.organization_id)
                    & (Supplier.id == Quote.supplier_id),
                )
                .join(newest, newest.c.quote_id == Quote.id)
                .join(
                    QuoteRevision,
                    (QuoteRevision.organization_id == Quote.organization_id)
                    & (QuoteRevision.quote_id == Quote.id)
                    & (QuoteRevision.revision_number == newest.c.n),
                )
                .where(Quote.organization_id == org, Quote.inquiry_id == inquiry.id)
                .order_by(Quote.created_at, Quote.id)
            )
        ).all()
        comparisons = (
            (
                await self._s.execute(
                    select(Comparison)
                    .where(Comparison.organization_id == org, Comparison.inquiry_id == inquiry.id)
                    .order_by(Comparison.created_at)
                )
            )
            .scalars()
            .all()
        )
        approvals = (
            (
                await self._s.execute(
                    select(ApprovalRequest)
                    .join(
                        Comparison,
                        (Comparison.organization_id == ApprovalRequest.organization_id)
                        & (Comparison.id == ApprovalRequest.comparison_id),
                    )
                    .where(Comparison.organization_id == org, Comparison.inquiry_id == inquiry.id)
                    .order_by(ApprovalRequest.created_at)
                )
            )
            .scalars()
            .all()
        )
        events = (
            await self._s.execute(
                select(AuditLog, User.display_name)
                .outerjoin(User, User.id == AuditLog.actor_user_id)
                .where(
                    AuditLog.organization_id == org,
                    AuditLog.entity_type == "inquiry",
                    AuditLog.entity_id == inquiry.id,
                    AuditLog.action.like("rfq.%"),
                )
                .order_by(AuditLog.created_at, AuditLog.id)
            )
        ).all()
        mine = (
            inquiry.created_by_user_id == self._p.user_id or STAFF in self._p.permissions
        ) and MANAGE in self._p.permissions
        return RfqOut(
            id=inquiry.id,
            reference=inquiry.reference,
            title=inquiry.title,
            description=inquiry.description,
            status=inquiry.status,
            version=inquiry.version,
            requester_id=inquiry.created_by_user_id,
            requester_name=requester,
            lines=[
                RfqLineOut(
                    line_number=ln.line_number,
                    description=ln.description,
                    specification=ln.specification,
                    quantity=ln.quantity,
                    unit=ln.unit,
                    needed_by=ln.needed_by,
                )
                for ln in lines
            ],
            quotes=[
                RfqQuoteLink(
                    id=q.id,
                    supplier_name=name,
                    quotation_reference=q.quotation_reference,
                    status=q.status.value,
                    currency=rev.currency,
                    total_amount=rev.total_amount,
                    revision_count=int(n),
                )
                for q, name, rev, n in quote_rows
            ],
            comparisons=[
                RfqComparisonLink(
                    id=c.id,
                    title=c.title,
                    status=c.status.value,
                    version=c.version,
                    has_recommendation=c.recommended_quote_id is not None,
                )
                for c in comparisons
            ],
            approvals=[
                RfqApprovalLink(
                    id=r.id,
                    comparison_id=r.comparison_id,
                    status=r.status.value,
                    created_at=r.created_at,
                )
                for r in approvals
            ],
            history=[
                RfqEvent(
                    action=e.action,
                    actor_name=name,
                    from_status=e.details.get("from"),
                    to_status=e.details.get("to"),
                    trigger=e.details.get("trigger"),
                    reason=e.details.get("reason"),
                    created_at=e.created_at,
                )
                for e, name in events
            ],
            can_edit=mine and inquiry.status is S.DRAFT,
            allowed_actions=lc.manual_actions(inquiry.status) if mine else [],
            created_at=inquiry.created_at,
            updated_at=inquiry.updated_at,
        )
