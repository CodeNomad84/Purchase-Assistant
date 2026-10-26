"""Quotation management: the ONE persistence path for manual entry and file import.

Rules enforced here (never by the UI):
* every reference is resolved inside the caller's organization; a foreign id is "not found";
* only an eligible supplier (not blocked) and an open request can receive a quotation;
* a quotation is never edited: new terms add a revision under a row lock, guarded by
  ``expected_revision`` so two editors cannot silently overwrite each other;
* nothing here approves, accepts, recommends or creates a purchase order.
"""

import uuid
from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from procurement.api.deps import Principal
from procurement.core.clock import utcnow
from procurement.core.errors import AppError, ErrorCode
from procurement.models import AuditLog, Inquiry, LineItem, Quote, QuoteRevision, Supplier
from procurement.models.enums import InquiryStatus, QuoteStatus, SupplierStatus
from procurement.repositories.commercial import QuoteRepository
from procurement.schemas.commercial import QuoteCreate, QuoteRevisionCreate
from procurement.schemas.quotation import (
    QuotationContent,
    QuotationCreate,
    QuotationInquiryLine,
    QuotationInquiryOption,
    QuotationLineOut,
    QuotationListItem,
    QuotationOptions,
    QuotationOut,
    QuotationRevise,
    QuotationRevisionOut,
    QuotationSupplierOption,
)
from procurement.services.quotation.domain import (
    InquiryLineRef,
    QuotationRuleError,
    RevisionDraft,
    build_revision,
    line_total,
    missing_lines,
)

READ = "quote.read"
MANAGE = "quote.manage"
_OPEN_INQUIRY = (InquiryStatus.DRAFT, InquiryStatus.IMPORTED, InquiryStatus.OPEN)
_REVISABLE = (QuoteStatus.RECEIVED, QuoteStatus.UNDER_REVIEW)
MANUAL_SOURCE: dict[str, Any] = {"kind": "manual"}


def _invalid(exc: QuotationRuleError) -> AppError:
    where = f" ({exc.field})" if exc.field else ""
    return AppError(ErrorCode.QUOTATION_INVALID, f"{exc.message}{where}")


class QuotationService:
    def __init__(self, session: AsyncSession, principal: Principal) -> None:
        self._s = session
        self._p = principal
        self._org = principal.organization_id
        self._repo = QuoteRepository(session, principal.organization_id)

    # ------------------------------------------------------------------ reads
    async def options(self) -> QuotationOptions:
        self._p.require(READ)
        inquiries = (
            (
                await self._s.execute(
                    select(Inquiry)
                    .where(Inquiry.organization_id == self._org, Inquiry.status.in_(_OPEN_INQUIRY))
                    .order_by(Inquiry.reference)
                )
            )
            .scalars()
            .all()
        )
        lines = await self._lines_by_inquiry([i.id for i in inquiries])
        suppliers = (
            (
                await self._s.execute(
                    select(Supplier)
                    .where(Supplier.organization_id == self._org)
                    .order_by(Supplier.name)
                )
            )
            .scalars()
            .all()
        )
        return QuotationOptions(
            inquiries=[
                QuotationInquiryOption(
                    id=i.id,
                    reference=i.reference,
                    title=i.title,
                    status=i.status.value,
                    lines=[
                        QuotationInquiryLine(
                            line_number=ln.line_number,
                            description=ln.description,
                            quantity=ln.quantity,
                            unit=ln.unit,
                        )
                        for ln in lines.get(i.id, [])
                    ],
                )
                for i in inquiries
            ],
            suppliers=[
                QuotationSupplierOption(
                    id=s.id,
                    name=s.name,
                    status=s.status,
                    eligible=s.status is not SupplierStatus.BLOCKED,
                )
                for s in suppliers
            ],
        )

    async def list_quotations(self, inquiry_id: uuid.UUID | None = None) -> list[QuotationListItem]:
        self._p.require(READ)
        newest = (
            select(
                QuoteRevision.quote_id.label("quote_id"),
                func.max(QuoteRevision.revision_number).label("n"),
                func.count().label("count"),
            )
            .where(QuoteRevision.organization_id == self._org)
            .group_by(QuoteRevision.quote_id)
            .subquery()
        )
        stmt = (
            select(Quote, Inquiry.reference, Supplier, QuoteRevision, newest.c.count)
            .join(
                Inquiry,
                (Inquiry.organization_id == Quote.organization_id)
                & (Inquiry.id == Quote.inquiry_id),
            )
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
            .where(Quote.organization_id == self._org)
            .order_by(QuoteRevision.created_at.desc(), Quote.id)
            .limit(500)
        )
        if inquiry_id is not None:
            stmt = stmt.where(Quote.inquiry_id == inquiry_id)
        today = utcnow().date()
        return [
            QuotationListItem(
                id=q.id,
                inquiry_id=q.inquiry_id,
                inquiry_reference=ref,
                supplier_id=sup.id,
                supplier_name=sup.name,
                supplier_status=sup.status,
                quotation_reference=q.quotation_reference,
                status=q.status,
                revision_count=int(count),
                currency=rev.currency,
                total_amount=rev.total_amount,
                valid_until=rev.valid_until,
                is_expired=rev.valid_until is not None and rev.valid_until < today,
                updated_at=rev.created_at,
            )
            for q, ref, sup, rev, count in (await self._s.execute(stmt)).all()
        ]

    async def get(self, quote_id: uuid.UUID) -> QuotationOut:
        self._p.require(READ)
        return await self._render(await self._load(quote_id))

    # ------------------------------------------------------------------ writes
    async def create(self, body: QuotationCreate) -> QuotationOut:
        self._p.require(MANAGE)
        quote = await self.create_in_transaction(body, source=MANUAL_SOURCE)
        await self._s.commit()
        return await self._render(quote)

    async def revise(self, quote_id: uuid.UUID, body: QuotationRevise) -> QuotationOut:
        self._p.require(MANAGE)
        quote = await self.revise_in_transaction(quote_id, body, source=MANUAL_SOURCE)
        await self._s.commit()
        return await self._render(quote)

    async def create_in_transaction(
        self,
        body: QuotationCreate,
        *,
        source: dict[str, Any],
        source_document_id: uuid.UUID | None = None,
    ) -> Quote:
        """Validate and stage a new quotation + revision 1. The caller owns the commit (import
        confirmation batches many). Raises AppError on any rule violation."""
        inquiry = await self._inquiry(body.inquiry_id)
        supplier = await self._supplier(body.supplier_id)
        self._require_open(inquiry)
        self._require_eligible(supplier)
        draft = self._draft(body, await self._inquiry_lines(inquiry.id), source, None)
        existing = (
            await self._s.execute(
                select(Quote.quotation_reference).where(
                    Quote.organization_id == self._org,
                    Quote.inquiry_id == inquiry.id,
                    Quote.supplier_id == supplier.id,
                )
            )
        ).first()
        if existing is not None:
            raise AppError(
                ErrorCode.QUOTATION_CONFLICT,
                f"{supplier.name} already has a quotation for {inquiry.reference}"
                f" ({existing[0] or 'no reference'}). Add a revision instead of a second one.",
            )
        if await self._reference_taken(supplier.id, body.quotation_reference):
            raise AppError(
                ErrorCode.QUOTATION_CONFLICT,
                f"Quotation reference {body.quotation_reference!r} is already used by "
                f"{supplier.name} on another request.",
            )
        try:
            async with self._s.begin_nested():
                quote, revision = await self._repo.add(
                    QuoteCreate(
                        inquiry_id=inquiry.id,
                        supplier_id=supplier.id,
                        quotation_reference=body.quotation_reference,
                        first_revision=self._revision_input(draft, source_document_id),
                    )
                )
        except IntegrityError as exc:  # concurrent creation of the same quotation
            raise AppError(
                ErrorCode.QUOTATION_CONFLICT,
                "This quotation was created by someone else at the same time. Reload and retry.",
            ) from exc
        self._audit("quotation.created", quote.id, inquiry, supplier, revision, draft, source, None)
        return quote

    async def revise_in_transaction(
        self,
        quote_id: uuid.UUID,
        body: QuotationRevise,
        *,
        source: dict[str, Any],
        source_document_id: uuid.UUID | None = None,
        require_change: bool = True,
    ) -> Quote:
        locked = (
            await self._s.execute(
                select(Quote)
                .where(Quote.organization_id == self._org, Quote.id == quote_id)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if locked is None:
            raise AppError(ErrorCode.NOT_FOUND, "Quotation not found")
        inquiry = await self._inquiry(locked.inquiry_id)
        supplier = await self._supplier(locked.supplier_id)
        self._require_open(inquiry)
        self._require_eligible(supplier)
        if locked.status not in _REVISABLE:
            raise AppError(
                ErrorCode.QUOTATION_CONFLICT,
                f"A {locked.status.value} quotation cannot be revised.",
            )
        latest = await self._repo.latest_revision(quote_id)
        assert latest is not None
        if latest.revision_number != body.expected_revision:
            raise AppError(
                ErrorCode.QUOTATION_CONFLICT,
                f"The quotation is now at revision {latest.revision_number} (you edited revision "
                f"{body.expected_revision}). Reload and try again.",
            )
        draft = self._draft(body, await self._inquiry_lines(inquiry.id), source, body.reason)
        previous = self._draft_of(latest)
        if require_change and previous.fingerprint() == draft.fingerprint():
            raise AppError(
                ErrorCode.QUOTATION_INVALID,
                "Nothing changed: the terms equal the current revision.",
            )
        revision = await self._repo.add_revision(
            quote_id, self._revision_input(draft, source_document_id)
        )
        self._audit(
            "quotation.revised", quote_id, inquiry, supplier, revision, draft, source, body.reason
        )
        return locked

    # ------------------------------------------------------------------ queries used by import
    async def latest_draft(self, quote_id: uuid.UUID) -> tuple[RevisionDraft, int] | None:
        latest = await self._repo.latest_revision(quote_id)
        return None if latest is None else (self._draft_of(latest), latest.revision_number)

    # ------------------------------------------------------------------ internals
    def _draft(
        self,
        content: QuotationContent,
        lines: Sequence[InquiryLineRef],
        source: dict[str, Any],
        reason: str | None,
    ) -> RevisionDraft:
        try:
            return build_revision(
                content, lines, today=utcnow().date(), source=source, revision_reason=reason
            )
        except QuotationRuleError as exc:
            raise _invalid(exc) from exc

    @staticmethod
    def _revision_input(draft: RevisionDraft, document_id: uuid.UUID | None) -> QuoteRevisionCreate:
        return QuoteRevisionCreate(
            currency=draft.currency,
            total_amount=draft.total_amount,
            lead_time_days=draft.lead_time_days,
            quoted_on=draft.quoted_on,
            valid_until=draft.valid_until,
            source_document_id=document_id,
            payload=draft.payload,
        )

    @staticmethod
    def _draft_of(rev: QuoteRevision) -> RevisionDraft:
        return RevisionDraft(
            currency=rev.currency,
            total_amount=rev.total_amount,
            lead_time_days=rev.lead_time_days,
            quoted_on=rev.quoted_on,
            valid_until=rev.valid_until,
            payload=rev.payload,
        )

    @staticmethod
    def _require_open(inquiry: Inquiry) -> None:
        if inquiry.status not in _OPEN_INQUIRY:
            raise AppError(
                ErrorCode.QUOTATION_INVALID,
                f"Request {inquiry.reference} is {inquiry.status.value}; it takes no quotations.",
            )

    @staticmethod
    def _require_eligible(supplier: Supplier) -> None:
        if supplier.status is SupplierStatus.BLOCKED:
            raise AppError(
                ErrorCode.QUOTATION_INVALID,
                f"Supplier {supplier.name} is blocked and cannot receive or hold new quotations.",
            )

    async def _reference_taken(self, supplier_id: uuid.UUID, reference: str) -> bool:
        return (
            await self._s.execute(
                select(Quote.id).where(
                    Quote.organization_id == self._org,
                    Quote.supplier_id == supplier_id,
                    func.lower(Quote.quotation_reference) == reference.lower(),
                )
            )
        ).first() is not None

    async def _inquiry(self, inquiry_id: uuid.UUID) -> Inquiry:
        inquiry = (
            await self._s.execute(
                select(Inquiry).where(
                    Inquiry.organization_id == self._org, Inquiry.id == inquiry_id
                )
            )
        ).scalar_one_or_none()
        if inquiry is None:
            raise AppError(ErrorCode.NOT_FOUND, "Request for quotation not found")
        return inquiry

    async def _supplier(self, supplier_id: uuid.UUID) -> Supplier:
        supplier = (
            await self._s.execute(
                select(Supplier).where(
                    Supplier.organization_id == self._org, Supplier.id == supplier_id
                )
            )
        ).scalar_one_or_none()
        if supplier is None:
            raise AppError(ErrorCode.NOT_FOUND, "Supplier not found")
        return supplier

    async def _load(self, quote_id: uuid.UUID) -> Quote:
        quote = await self._repo.get(quote_id)
        if quote is None:  # also another tenant's quotation: existence is not revealed
            raise AppError(ErrorCode.NOT_FOUND, "Quotation not found")
        return quote

    async def _lines_by_inquiry(self, ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, list[LineItem]]:
        out: dict[uuid.UUID, list[LineItem]] = {}
        if not ids:
            return out
        rows = (
            await self._s.execute(
                select(LineItem)
                .where(LineItem.organization_id == self._org, LineItem.inquiry_id.in_(ids))
                .order_by(LineItem.inquiry_id, LineItem.line_number)
            )
        ).scalars()
        for ln in rows:
            out.setdefault(ln.inquiry_id, []).append(ln)
        return out

    async def _inquiry_lines(self, inquiry_id: uuid.UUID) -> list[InquiryLineRef]:
        lines = (await self._lines_by_inquiry([inquiry_id])).get(inquiry_id, [])
        return [InquiryLineRef(ln.line_number, ln.quantity, ln.unit) for ln in lines]

    def _audit(
        self,
        action: str,
        quote_id: uuid.UUID,
        inquiry: Inquiry,
        supplier: Supplier,
        revision: QuoteRevision,
        draft: RevisionDraft,
        source: dict[str, Any],
        reason: str | None,
    ) -> None:
        details: dict[str, Any] = {
            "inquiry_reference": inquiry.reference,
            "supplier_id": str(supplier.id),
            "revision_id": str(revision.id),
            "revision_number": revision.revision_number,
            "currency": draft.currency,
            "total_amount": str(draft.total_amount),
            "content_sha256": draft.fingerprint(),
            "source_kind": source.get("kind"),
        }
        if "import_job_id" in source:
            details["import_job_id"] = source["import_job_id"]
        if reason is not None:
            details["reason"] = reason
        self._s.add(
            AuditLog(
                organization_id=self._org,
                actor_user_id=self._p.user_id,
                action=action,
                entity_type="quote",
                entity_id=quote_id,
                details=details,
            )
        )

    async def _render(self, quote: Quote) -> QuotationOut:
        inquiry = await self._inquiry(quote.inquiry_id)
        supplier = await self._supplier(quote.supplier_id)
        lines = {
            ln.line_number: ln
            for ln in (await self._lines_by_inquiry([inquiry.id])).get(inquiry.id, [])
        }
        refs = [InquiryLineRef(n, ln.quantity, ln.unit) for n, ln in lines.items()]
        today = utcnow().date()
        revisions = [
            self._revision_out(rev, lines, refs, today)
            for rev in await self._repo.list_revisions(quote.id)
        ]
        return QuotationOut(
            id=quote.id,
            inquiry_id=inquiry.id,
            inquiry_reference=inquiry.reference,
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            supplier_status=supplier.status,
            quotation_reference=quote.quotation_reference,
            status=quote.status,
            revisions=revisions,
            warnings=_warnings(revisions[-1], supplier),
            created_at=quote.created_at,
            updated_at=quote.updated_at,
        )

    @staticmethod
    def _revision_out(
        rev: QuoteRevision,
        inquiry_lines: dict[int, LineItem],
        refs: Sequence[InquiryLineRef],
        today: date,
    ) -> QuotationRevisionOut:
        payload = rev.payload or {}
        raw_lines = payload.get("lines")
        out_lines: list[QuotationLineOut] | None = None
        absent: list[int] = []
        if isinstance(raw_lines, list):
            out_lines = []
            for raw in raw_lines:
                number = int(raw["line_number"])
                req = inquiry_lines.get(number)
                qty = Decimal(raw["quantity"])
                unit = raw.get("unit")
                out_lines.append(
                    QuotationLineOut(
                        line_number=number,
                        description=req.description if req else "",
                        requested_quantity=req.quantity if req else Decimal(0),
                        requested_unit=req.unit if req else None,
                        quantity=qty,
                        unit=unit,
                        unit_price=Decimal(raw["unit_price"]),
                        line_total=line_total(qty, Decimal(raw["unit_price"])),
                        quantity_differs=req is not None and qty != req.quantity,
                        unit_differs=req is not None
                        and unit is not None
                        and req.unit is not None
                        and unit.casefold() != req.unit.casefold(),
                    )
                )
            absent = missing_lines([ln.line_number for ln in out_lines], refs)
        source = payload.get("source")
        terms = payload.get("payment_terms")
        return QuotationRevisionOut(
            id=rev.id,
            revision_number=rev.revision_number,
            currency=rev.currency,
            total_amount=rev.total_amount,
            lead_time_days=rev.lead_time_days,
            quoted_on=rev.quoted_on,
            valid_until=rev.valid_until,
            payment_terms=terms if isinstance(terms, str) else None,
            lines=out_lines,
            lines_missing=absent,
            is_expired=rev.valid_until is not None and rev.valid_until < today,
            revision_reason=payload.get("revision_reason"),
            source_kind=str(source.get("kind")) if isinstance(source, dict) else "unknown",
            source_document_id=rev.source_document_id,
            created_at=rev.created_at,
        )


def _warnings(rev: QuotationRevisionOut, supplier: Supplier) -> list[str]:
    found: list[str] = []
    if rev.is_expired:
        found.append("quote_expired")
    if supplier.status is not SupplierStatus.APPROVED:
        found.append("supplier_not_approved")
    if rev.lines is None:
        found.append("not_itemized")
    else:
        if rev.lines_missing:
            found.append("partial_line_coverage")
        if any(ln.quantity_differs for ln in rev.lines):
            found.append("quantity_differs")
        if any(ln.unit_differs for ln in rev.lines):
            found.append("unit_differs")
    if rev.lead_time_days is None:
        found.append("lead_time_missing")
    if rev.payment_terms is None:
        found.append("payment_terms_missing")
    return found
