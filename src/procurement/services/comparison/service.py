"""Comparison workflow: select an RFQ, pin its quotations, evaluate, record a recommendation.

Every state change takes a row lock on the comparison and checks ``expected_version`` so concurrent
editors cannot overwrite each other. Any change that can alter what reviewers would see bumps the
version, clears a stale recommendation, and supersedes pending approval requests (their history and
recorded decisions are kept untouched).
"""

import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from procurement.api.deps import Principal
from procurement.core.clock import utcnow
from procurement.core.errors import AppError, ErrorCode
from procurement.models import (
    ApprovalRequest,
    ApprovalStep,
    AuditLog,
    Comparison,
    ComparisonEntry,
    Inquiry,
    LineItem,
    Quote,
    QuoteRevision,
    Supplier,
)
from procurement.models.enums import (
    ApprovalRequestStatus,
    ApprovalStepStatus,
    ComparisonStatus,
    InquiryStatus,
)
from procurement.schemas.comparison import (
    ApprovalSummary,
    ComparableInquiry,
    ComparisonListItem,
    ComparisonOut,
    CreateComparison,
    Criteria,
    InquiryLine,
    Recommend,
    RecommendationOut,
    UpdateComparison,
)
from procurement.services.comparison.engine import InquiryLineInput, QuoteInput, evaluate
from procurement.services.rfq import lifecycle

READ = "comparison.read"
MANAGE = "comparison.manage"


class ComparisonService:
    def __init__(self, session: AsyncSession, principal: Principal) -> None:
        self._s = session
        self._p = principal
        self._org = principal.organization_id

    # ------------------------------------------------------------------ reads
    async def comparable_inquiries(self) -> list[ComparableInquiry]:
        self._p.require(READ)
        rows = (
            await self._s.execute(
                select(
                    Inquiry.id,
                    Inquiry.reference,
                    Inquiry.title,
                    Inquiry.review_status,
                    func.count(Quote.id),
                )
                .join(
                    Quote,
                    (Quote.organization_id == Inquiry.organization_id)
                    & (Quote.inquiry_id == Inquiry.id),
                )
                .where(Inquiry.organization_id == self._org)
                .group_by(Inquiry.id)
                .order_by(Inquiry.reference)
            )
        ).all()
        return [
            ComparableInquiry(
                inquiry_id=i, reference=r, title=t, review_status=rs.value, quote_count=int(n)
            )
            for i, r, t, rs, n in rows
        ]

    async def list_comparisons(self) -> list[ComparisonListItem]:
        self._p.require(READ)
        rows = (
            await self._s.execute(
                select(
                    Comparison,
                    Inquiry.reference,
                    select(func.count())
                    .select_from(ComparisonEntry)
                    .where(
                        ComparisonEntry.organization_id == Comparison.organization_id,
                        ComparisonEntry.comparison_id == Comparison.id,
                    )
                    .scalar_subquery(),
                )
                .join(
                    Inquiry,
                    (Inquiry.organization_id == Comparison.organization_id)
                    & (Inquiry.id == Comparison.inquiry_id),
                )
                .where(Comparison.organization_id == self._org)
                .order_by(Comparison.updated_at.desc(), Comparison.id)
            )
        ).all()
        return [
            ComparisonListItem(
                id=c.id,
                inquiry_reference=ref,
                title=c.title,
                status=c.status,
                version=c.version,
                quote_count=int(n),
                has_recommendation=c.recommended_quote_id is not None,
                updated_at=c.updated_at,
            )
            for c, ref, n in rows
        ]

    async def get(self, comparison_id: uuid.UUID) -> ComparisonOut:
        self._p.require(READ)
        comparison = await self._load(comparison_id)
        return await self.render(comparison)

    # ------------------------------------------------------------------ writes
    async def create(self, body: CreateComparison) -> ComparisonOut:
        self._p.require(MANAGE)
        inquiry = await lifecycle.lock_inquiry(self._s, self._org, body.inquiry_id)
        if inquiry.status not in lifecycle.ACCEPTS_COMPARISON:
            raise AppError(
                ErrorCode.RFQ_INVALID_STATE,
                f"Request {inquiry.reference} is {lifecycle.describe(inquiry.status)}; a "
                "comparison can only be started while it is collecting or evaluating quotations.",
            )
        pinned = await self._latest_revisions(inquiry.id)
        if not pinned:
            raise AppError(
                ErrorCode.VALIDATION_FAILED, "This request has no supplier quotations to compare."
            )
        comparison = Comparison(
            organization_id=self._org,
            inquiry_id=inquiry.id,
            title=body.title,
            price_weight=body.criteria.price_weight,
            lead_time_weight=body.criteria.lead_time_weight,
            created_by_user_id=self._p.user_id,
        )
        self._s.add(comparison)
        await self._s.flush()
        for quote_id, revision_id in pinned:
            self._s.add(
                ComparisonEntry(
                    organization_id=self._org,
                    comparison_id=comparison.id,
                    quote_id=quote_id,
                    quote_revision_id=revision_id,
                )
            )
        self._audit(
            "comparison.created",
            comparison.id,
            {"inquiry_reference": inquiry.reference, "quotes": len(pinned)},
        )
        if inquiry.status in (InquiryStatus.OPEN, InquiryStatus.IMPORTED):
            lifecycle.move(
                self._s,
                inquiry,
                InquiryStatus.EVALUATION,
                actor=lifecycle.Actor.SYSTEM,
                actor_user_id=self._p.user_id,
                trigger="comparison_created",
                extra={"comparison_id": str(comparison.id)},
            )
        await self._s.commit()
        return await self.render(comparison)

    async def update(self, comparison_id: uuid.UUID, body: UpdateComparison) -> ComparisonOut:
        self._p.require(MANAGE)
        comparison = await self._load(comparison_id, lock=True)
        self._check_version(comparison, body.expected_version)
        changes: dict[str, Any] = {}
        outcome_changed = False
        if body.title is not None and body.title != comparison.title:
            changes["title"] = {"from": comparison.title, "to": body.title}
            comparison.title = body.title
        if body.criteria is not None and (
            body.criteria.price_weight != comparison.price_weight
            or body.criteria.lead_time_weight != comparison.lead_time_weight
        ):
            changes["criteria"] = {
                "from": {
                    "price": str(comparison.price_weight),
                    "lead_time": str(comparison.lead_time_weight),
                },
                "to": {
                    "price": str(body.criteria.price_weight),
                    "lead_time": str(body.criteria.lead_time_weight),
                },
            }
            comparison.price_weight = body.criteria.price_weight
            comparison.lead_time_weight = body.criteria.lead_time_weight
            outcome_changed = True
        if body.refresh_revisions:
            refreshed = await self._refresh_entries(comparison)
            if refreshed:
                changes["refreshed_quotes"] = refreshed
                outcome_changed = True
        if not changes:
            return await self.render(comparison)
        if outcome_changed:
            await self._bump(comparison, reason="comparison edited")
        self._audit("comparison.updated", comparison.id, {"changes": changes})
        await self._s.commit()
        return await self.render(comparison)

    async def recommend(self, comparison_id: uuid.UUID, body: Recommend) -> ComparisonOut:
        self._p.require(MANAGE)
        comparison = await self._load(comparison_id, lock=True)
        self._check_version(comparison, body.expected_version)
        out = await self.render(comparison)
        entry = next(
            (e for g in out.result.groups for e in g.entries if e.quote_id == body.quote_id), None
        )
        if entry is None:
            raise AppError(ErrorCode.NOT_FOUND, "That quotation is not part of this comparison")
        if not entry.recommendable:
            raise AppError(
                ErrorCode.NOT_RECOMMENDABLE,
                "This quotation cannot be recommended: it is incomplete, expired, or from a "
                "blocked supplier.",
            )
        comparison.recommended_quote_id = entry.quote_id
        comparison.recommended_quote_revision_id = entry.quote_revision_id
        comparison.recommendation_rationale = body.rationale
        comparison.recommended_by_user_id = self._p.user_id
        comparison.recommended_at = utcnow()
        comparison.status = ComparisonStatus.RECOMMENDED
        await self._bump(comparison, reason="recommendation changed")
        self._audit(
            "comparison.recommended",
            comparison.id,
            {
                "supplier": entry.supplier_name,
                "quote_revision_id": str(entry.quote_revision_id),
                "currency": entry.source.currency,
                "cross_currency": out.result.cross_currency,
            },
        )
        await self._s.commit()
        return await self.render(comparison)

    # ------------------------------------------------------------------ rendering
    async def render(self, comparison: Comparison) -> ComparisonOut:
        inquiry = (
            await self._s.execute(
                select(Inquiry).where(
                    Inquiry.organization_id == self._org, Inquiry.id == comparison.inquiry_id
                )
            )
        ).scalar_one()
        line_rows = (
            (
                await self._s.execute(
                    select(LineItem)
                    .where(LineItem.organization_id == self._org, LineItem.inquiry_id == inquiry.id)
                    .order_by(LineItem.line_number)
                )
            )
            .scalars()
            .all()
        )
        inputs = [
            InquiryLineInput(li.line_number, li.description, li.quantity, li.unit)
            for li in line_rows
        ]
        quotes = await self._quote_inputs(comparison.id)
        criteria = Criteria(
            price_weight=comparison.price_weight, lead_time_weight=comparison.lead_time_weight
        )
        result = evaluate(quotes, criteria, inputs, utcnow().date())
        recommendation = None
        if comparison.recommended_quote_id is not None:
            assert comparison.recommended_quote_revision_id is not None
            assert comparison.recommended_by_user_id is not None
            assert comparison.recommended_at is not None
            assert comparison.recommendation_rationale is not None
            name = next(
                (q.supplier_name for q in quotes if q.quote_id == comparison.recommended_quote_id),
                "",
            )
            recommendation = RecommendationOut(
                quote_id=comparison.recommended_quote_id,
                quote_revision_id=comparison.recommended_quote_revision_id,
                supplier_name=name,
                rationale=comparison.recommendation_rationale,
                recommended_by_user_id=comparison.recommended_by_user_id,
                recommended_at=comparison.recommended_at,
            )
        requests = (
            (
                await self._s.execute(
                    select(ApprovalRequest)
                    .where(
                        ApprovalRequest.organization_id == self._org,
                        ApprovalRequest.comparison_id == comparison.id,
                    )
                    .order_by(ApprovalRequest.created_at.desc())
                )
            )
            .scalars()
            .all()
        )
        return ComparisonOut(
            id=comparison.id,
            inquiry_id=inquiry.id,
            inquiry_reference=inquiry.reference,
            inquiry_title=inquiry.title,
            inquiry_review_status=inquiry.review_status.value,
            title=comparison.title,
            status=comparison.status,
            version=comparison.version,
            criteria=criteria,
            lines=[
                InquiryLine(
                    line_number=li.line_number,
                    description=li.description,
                    quantity=li.quantity,
                    unit=li.unit,
                )
                for li in line_rows
            ],
            result=result,
            recommendation=recommendation,
            approvals=[
                ApprovalSummary(
                    id=r.id,
                    status=r.status.value,
                    comparison_version=r.comparison_version,
                    is_current=(
                        r.comparison_version == comparison.version
                        and r.status is not ApprovalRequestStatus.SUPERSEDED
                    ),
                    created_at=r.created_at,
                )
                for r in requests
            ],
            created_by_user_id=comparison.created_by_user_id,
            created_at=comparison.created_at,
            updated_at=comparison.updated_at,
        )

    # ------------------------------------------------------------------ internals
    async def _load(self, comparison_id: uuid.UUID, *, lock: bool = False) -> Comparison:
        stmt = select(Comparison).where(
            Comparison.organization_id == self._org, Comparison.id == comparison_id
        )
        if lock:
            stmt = stmt.with_for_update()
        comparison = (await self._s.execute(stmt)).scalar_one_or_none()
        if comparison is None:
            raise AppError(ErrorCode.NOT_FOUND, "Comparison not found")
        return comparison

    @staticmethod
    def _check_version(comparison: Comparison, expected: int) -> None:
        if comparison.version != expected:
            raise AppError(
                ErrorCode.COMPARISON_CONFLICT,
                f"The comparison was changed by someone else (current version "
                f"{comparison.version}). Reload and try again.",
            )

    def _audit(self, action: str, comparison_id: uuid.UUID, details: dict[str, Any]) -> None:
        self._s.add(
            AuditLog(
                organization_id=self._org,
                actor_user_id=self._p.user_id,
                action=action,
                entity_type="comparison",
                entity_id=comparison_id,
                details=details,
            )
        )

    async def _bump(self, comparison: Comparison, *, reason: str) -> None:
        """New version: drop a recommendation that no longer matches (unless this IS the new
        recommendation) and supersede pending approval requests. Decisions are never touched."""
        keeps_recommendation = comparison.status is ComparisonStatus.RECOMMENDED
        comparison.version += 1
        if reason == "comparison edited" and keeps_recommendation:
            comparison.recommended_quote_id = None
            comparison.recommended_quote_revision_id = None
            comparison.recommendation_rationale = None
            comparison.recommended_by_user_id = None
            comparison.recommended_at = None
            comparison.status = ComparisonStatus.DRAFT
            self._audit("comparison.recommendation_cleared", comparison.id, {"reason": reason})
        await supersede_pending(self._s, self._org, comparison.id, self._p.user_id, reason)

    async def _latest_revisions(self, inquiry_id: uuid.UUID) -> list[tuple[uuid.UUID, uuid.UUID]]:
        latest = (
            select(
                QuoteRevision.quote_id.label("quote_id"),
                func.max(QuoteRevision.revision_number).label("n"),
            )
            .where(QuoteRevision.organization_id == self._org)
            .group_by(QuoteRevision.quote_id)
            .subquery()
        )
        rows = (
            await self._s.execute(
                select(Quote.id, QuoteRevision.id)
                .join(latest, latest.c.quote_id == Quote.id)
                .join(
                    QuoteRevision,
                    (QuoteRevision.organization_id == Quote.organization_id)
                    & (QuoteRevision.quote_id == Quote.id)
                    & (QuoteRevision.revision_number == latest.c.n),
                )
                .where(Quote.organization_id == self._org, Quote.inquiry_id == inquiry_id)
                .order_by(Quote.created_at, Quote.id)
            )
        ).all()
        return [(q, r) for q, r in rows]

    async def _refresh_entries(self, comparison: Comparison) -> list[dict[str, Any]]:
        latest = dict(await self._latest_revisions(comparison.inquiry_id))
        entries = (
            (
                await self._s.execute(
                    select(ComparisonEntry).where(
                        ComparisonEntry.organization_id == self._org,
                        ComparisonEntry.comparison_id == comparison.id,
                    )
                )
            )
            .scalars()
            .all()
        )
        changed: list[dict[str, Any]] = []
        known = {e.quote_id for e in entries}
        for e in entries:
            new = latest.get(e.quote_id)
            if new is not None and new != e.quote_revision_id:
                changed.append(
                    {"quote_id": str(e.quote_id), "from": str(e.quote_revision_id), "to": str(new)}
                )
                e.quote_revision_id = new
        for quote_id, revision_id in latest.items():  # quotations received since creation
            if quote_id not in known:
                self._s.add(
                    ComparisonEntry(
                        organization_id=self._org,
                        comparison_id=comparison.id,
                        quote_id=quote_id,
                        quote_revision_id=revision_id,
                    )
                )
                changed.append({"quote_id": str(quote_id), "added": str(revision_id)})
        await self._s.flush()
        return changed

    async def _quote_inputs(self, comparison_id: uuid.UUID) -> Sequence[QuoteInput]:
        newest = (
            select(
                QuoteRevision.quote_id.label("quote_id"),
                func.max(QuoteRevision.revision_number).label("n"),
            )
            .where(QuoteRevision.organization_id == self._org)
            .group_by(QuoteRevision.quote_id)
            .subquery()
        )
        rows = (
            await self._s.execute(
                select(
                    ComparisonEntry.quote_id,
                    QuoteRevision,
                    Supplier,
                    newest.c.n,
                    Quote.quotation_reference,
                )
                .join(
                    QuoteRevision,
                    (QuoteRevision.organization_id == ComparisonEntry.organization_id)
                    & (QuoteRevision.id == ComparisonEntry.quote_revision_id),
                )
                .join(
                    Quote,
                    (Quote.organization_id == ComparisonEntry.organization_id)
                    & (Quote.id == ComparisonEntry.quote_id),
                )
                .join(
                    Supplier,
                    (Supplier.organization_id == Quote.organization_id)
                    & (Supplier.id == Quote.supplier_id),
                )
                .join(newest, newest.c.quote_id == ComparisonEntry.quote_id)
                .where(
                    ComparisonEntry.organization_id == self._org,
                    ComparisonEntry.comparison_id == comparison_id,
                )
            )
        ).all()
        return [
            QuoteInput(
                quote_id=quote_id,
                quote_revision_id=rev.id,
                revision_number=rev.revision_number,
                has_newer_revision=newest_n > rev.revision_number,
                supplier_id=supplier.id,
                supplier_name=supplier.name,
                supplier_status=supplier.status,
                currency=rev.currency,
                total_amount=rev.total_amount,
                lead_time_days=rev.lead_time_days,
                valid_until=rev.valid_until,
                payload=rev.payload,
                quotation_reference=reference,
                quoted_on=rev.quoted_on,
                supplier_is_trusted=supplier.is_trusted,
                supplier_credit_rating=supplier.credit_rating,
                supplier_payment_terms=supplier.payment_terms,
                supplier_incoterms=supplier.incoterms,
            )
            for quote_id, rev, supplier, newest_n, reference in rows
        ]


async def supersede_pending(
    session: AsyncSession,
    organization_id: uuid.UUID,
    comparison_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    reason: str,
) -> None:
    """Mark open approval requests for a comparison superseded. Recorded decisions stay as they
    are; only the request/step status moves, and the move is audited."""
    pending = (
        (
            await session.execute(
                select(ApprovalRequest)
                .where(
                    ApprovalRequest.organization_id == organization_id,
                    ApprovalRequest.comparison_id == comparison_id,
                    ApprovalRequest.status == ApprovalRequestStatus.PENDING,
                )
                .with_for_update()
            )
        )
        .scalars()
        .all()
    )
    if pending:
        inquiry_id = (
            await session.execute(
                select(Comparison.inquiry_id).where(
                    Comparison.organization_id == organization_id, Comparison.id == comparison_id
                )
            )
        ).scalar_one()
        await lifecycle.system_move(
            session,
            organization_id,
            inquiry_id,
            InquiryStatus.EVALUATION,
            actor_user_id=actor_user_id,
            trigger="approval_superseded",
            only_from=(InquiryStatus.APPROVAL_PENDING,),
            extra={"reason": reason},
        )
    for request in pending:
        request.status = ApprovalRequestStatus.SUPERSEDED
        request.completed_at = utcnow()
        steps = (
            (
                await session.execute(
                    select(ApprovalStep).where(
                        ApprovalStep.organization_id == organization_id,
                        ApprovalStep.request_id == request.id,
                        ApprovalStep.status.in_(
                            [ApprovalStepStatus.ACTIVE, ApprovalStepStatus.WAITING]
                        ),
                    )
                )
            )
            .scalars()
            .all()
        )
        for step in steps:
            step.status = ApprovalStepStatus.CLOSED
        session.add(
            AuditLog(
                organization_id=organization_id,
                actor_user_id=actor_user_id,
                action="approval.request.superseded",
                entity_type="approval_request",
                entity_id=request.id,
                details={"reason": reason, "comparison_id": str(comparison_id)},
            )
        )
