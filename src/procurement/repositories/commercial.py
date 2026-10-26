import hashlib
import json
import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import func, select

from procurement.models import (
    Approval,
    PurchaseOrder,
    PurchaseOrderRevision,
    Quote,
    QuoteRevision,
)
from procurement.models.enums import ApprovalDecision, PurchaseOrderStatus, QuoteStatus
from procurement.repositories.base import TenantRepository
from procurement.schemas.commercial import (
    PurchaseOrderCreate,
    PurchaseOrderRevisionCreate,
    QuoteCreate,
    QuoteRevisionCreate,
)


def payload_digest(payload: dict[str, Any]) -> str:
    """Canonical SHA-256 of a JSON payload (sorted keys, no whitespace)."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


class QuoteRepository(TenantRepository):
    async def add(self, data: QuoteCreate) -> tuple[Quote, QuoteRevision]:
        quote = Quote(
            organization_id=self._org,
            inquiry_id=data.inquiry_id,
            supplier_id=data.supplier_id,
            quotation_reference=data.quotation_reference,
            status=QuoteStatus.RECEIVED,
        )
        self._session.add(quote)
        await self._session.flush()
        revision = await self.add_revision(quote.id, data.first_revision)
        return quote, revision

    async def get(self, quote_id: uuid.UUID) -> Quote | None:
        stmt = select(Quote).where(Quote.organization_id == self._org, Quote.id == quote_id)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def add_revision(self, quote_id: uuid.UUID, data: QuoteRevisionCreate) -> QuoteRevision:
        # Lock the parent so concurrent writers serialize and revision numbers stay gapless.
        lock = (
            select(Quote.id)
            .where(Quote.organization_id == self._org, Quote.id == quote_id)
            .with_for_update()
        )
        if (await self._session.execute(lock)).scalar_one_or_none() is None:
            raise LookupError("quote not found in this organization")
        next_number = (
            await self._session.execute(
                select(func.coalesce(func.max(QuoteRevision.revision_number), 0) + 1).where(
                    QuoteRevision.organization_id == self._org, QuoteRevision.quote_id == quote_id
                )
            )
        ).scalar_one()
        revision = QuoteRevision(
            organization_id=self._org,
            quote_id=quote_id,
            revision_number=next_number,
            **data.model_dump(),
        )
        self._session.add(revision)
        await self._session.flush()
        return revision

    async def list_revisions(self, quote_id: uuid.UUID) -> Sequence[QuoteRevision]:
        stmt = (
            select(QuoteRevision)
            .where(QuoteRevision.organization_id == self._org, QuoteRevision.quote_id == quote_id)
            .order_by(QuoteRevision.revision_number)
        )
        return (await self._session.execute(stmt)).scalars().all()

    async def latest_revision(self, quote_id: uuid.UUID) -> QuoteRevision | None:
        stmt = (
            select(QuoteRevision)
            .where(QuoteRevision.organization_id == self._org, QuoteRevision.quote_id == quote_id)
            .order_by(QuoteRevision.revision_number.desc())
            .limit(1)
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_revision(self, revision_id: uuid.UUID) -> QuoteRevision | None:
        stmt = select(QuoteRevision).where(
            QuoteRevision.organization_id == self._org, QuoteRevision.id == revision_id
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()


class PurchaseOrderRepository(TenantRepository):
    async def add(
        self, data: PurchaseOrderCreate, *, created_by: uuid.UUID | None
    ) -> tuple[PurchaseOrder, PurchaseOrderRevision]:
        po = PurchaseOrder(
            organization_id=self._org,
            po_number=data.po_number,
            supplier_id=data.supplier_id,
            inquiry_id=data.inquiry_id,
            status=PurchaseOrderStatus.DRAFT,
            created_by_user_id=created_by,
        )
        self._session.add(po)
        await self._session.flush()
        revision = await self.add_revision(po.id, data.first_revision)
        return po, revision

    async def get(self, po_id: uuid.UUID) -> PurchaseOrder | None:
        stmt = select(PurchaseOrder).where(
            PurchaseOrder.organization_id == self._org, PurchaseOrder.id == po_id
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def add_revision(
        self, po_id: uuid.UUID, data: PurchaseOrderRevisionCreate
    ) -> PurchaseOrderRevision:
        lock = (
            select(PurchaseOrder.id)
            .where(PurchaseOrder.organization_id == self._org, PurchaseOrder.id == po_id)
            .with_for_update()
        )
        if (await self._session.execute(lock)).scalar_one_or_none() is None:
            raise LookupError("purchase order not found in this organization")
        next_number = (
            await self._session.execute(
                select(func.coalesce(func.max(PurchaseOrderRevision.revision_number), 0) + 1).where(
                    PurchaseOrderRevision.organization_id == self._org,
                    PurchaseOrderRevision.purchase_order_id == po_id,
                )
            )
        ).scalar_one()
        revision = PurchaseOrderRevision(
            organization_id=self._org,
            purchase_order_id=po_id,
            revision_number=next_number,
            **data.model_dump(),
        )
        self._session.add(revision)
        await self._session.flush()
        return revision

    async def list_revisions(self, po_id: uuid.UUID) -> Sequence[PurchaseOrderRevision]:
        stmt = (
            select(PurchaseOrderRevision)
            .where(
                PurchaseOrderRevision.organization_id == self._org,
                PurchaseOrderRevision.purchase_order_id == po_id,
            )
            .order_by(PurchaseOrderRevision.revision_number)
        )
        return (await self._session.execute(stmt)).scalars().all()


class ApprovalRepository(TenantRepository):
    async def record(
        self,
        *,
        actor_user_id: uuid.UUID,
        decision: ApprovalDecision,
        rationale: str,
        approved_payload: dict[str, Any],
        quote_revision_id: uuid.UUID | None = None,
        purchase_order_revision_id: uuid.UUID | None = None,
    ) -> Approval:
        """Persist a decision. Authorization (actor role/state/version checks) is the caller's job
        and must already have happened in the service layer; this only stores the outcome."""
        approval = Approval(
            organization_id=self._org,
            quote_revision_id=quote_revision_id,
            purchase_order_revision_id=purchase_order_revision_id,
            decision=decision,
            rationale=rationale,
            actor_user_id=actor_user_id,
            approved_payload=approved_payload,
            payload_sha256=payload_digest(approved_payload),
        )
        self._session.add(approval)
        await self._session.flush()
        return approval

    async def list_for_quote_revision(self, revision_id: uuid.UUID) -> Sequence[Approval]:
        stmt = (
            select(Approval)
            .where(Approval.organization_id == self._org, Approval.quote_revision_id == revision_id)
            .order_by(Approval.decided_at)
        )
        return (await self._session.execute(stmt)).scalars().all()
