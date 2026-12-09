"""Customer-facing sales: customers, sales requests and the quotations we send to customers.

Rules enforced here, never by the UI:
* everything is scoped to the caller's organization (a foreign id is "not found");
* ``customer.manage`` writes customers, ``customer_quote.manage`` writes requests/quotations;
* ``customer_quote.send`` is required to send - human approval before anything goes out;
* requests are optimistic-locked on ``version``; only DRAFT requests are editable;
* quotation content lives in immutable revisions; totals are recomputed from lines here;
* a request can only be sent when it has at least one READY quotation.
"""

import uuid
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import and_, func, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from procurement.api.deps import Principal
from procurement.core.clock import utcnow
from procurement.core.errors import AppError, ErrorCode
from procurement.core.text import normalize_name
from procurement.models import (
    AuditLog,
    Customer,
    CustomerQuote,
    CustomerQuoteRevision,
    Organization,
    SalesRequest,
)
from procurement.models.enums import CustomerQuoteStatus as Q
from procurement.models.enums import SalesRequestStatus as S
from procurement.schemas.sales import (
    CustomerCreate,
    CustomerListItem,
    CustomerOut,
    CustomerPage,
    CustomerQuoteCreate,
    CustomerQuoteLink,
    CustomerQuoteOut,
    CustomerQuoteRevisionCreate,
    CustomerQuoteRevisionOut,
    CustomerUpdate,
    QuoteLineOut,
    SalesRequestCreate,
    SalesRequestListItem,
    SalesRequestOut,
    SalesRequestPage,
    SalesRequestTransition,
    SalesRequestUpdate,
)
from procurement.services.sales import lifecycle as lc
from procurement.services.sales.documents import (
    QUOTE_DOCUMENT_MEDIA_TYPES,
    QuoteDocumentFormat,
    build_quote_document,
    render_quote,
)
from procurement.services.sales.domain import revision_payload

READ_CUSTOMER = "customer.read"
MANAGE_CUSTOMER = "customer.manage"
READ_QUOTE = "customer_quote.read"
MANAGE_QUOTE = "customer_quote.manage"
SEND_QUOTE = "customer_quote.send"
CONFIDENTIAL = "confidential.read_all"
PAGE_MAX = 100


def _like(term: str) -> str:
    return "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


class SalesService:
    def __init__(self, session: AsyncSession, principal: Principal) -> None:
        self._s = session
        self._p = principal
        self._org = principal.organization_id

    # --------------------------------------------------------------- confidentiality
    def _may_read_private(self) -> bool:
        return CONFIDENTIAL in self._p.permissions

    def _visible_requests(self) -> Any:
        """Confidential requests are visible to their creator and to the executive level only.

        Applied to every read path (list, detail, lock, quotations) so an id can never be used to
        peek at a request the caller may not see: a hidden request is indistinguishable from a
        missing one.
        """
        if self._may_read_private():
            return true()
        return or_(
            SalesRequest.is_private.is_(False),
            SalesRequest.created_by_user_id == self._p.user_id,
        )

    def _visible_quotes(self) -> Any:
        """A quotation is only as visible as the request it belongs to."""
        return (
            select(SalesRequest.id)
            .where(
                SalesRequest.organization_id == CustomerQuote.organization_id,
                SalesRequest.id == CustomerQuote.sales_request_id,
                self._visible_requests(),
            )
            .exists()
        )

    def _may_toggle_private(self, request: SalesRequest) -> bool:
        """The creator decides who may see their request; the executive level may overrule."""
        return self._may_read_private() or request.created_by_user_id == self._p.user_id

    async def _next_reference(self) -> str:
        # Serialize per organization so two concurrent requests cannot mint the same number.
        await self._s.execute(
            select(Organization.id).where(Organization.id == self._org).with_for_update()
        )
        prefix = f"SR-{date.today().year}-"
        refs = (
            (
                await self._s.execute(
                    select(SalesRequest.reference).where(
                        SalesRequest.organization_id == self._org,
                        SalesRequest.reference.like(prefix + "%"),
                    )
                )
            )
            .scalars()
            .all()
        )
        # A user may enter any reference (including one that starts like ours), so only numeric
        # suffixes count towards the sequence instead of failing on int().
        numbers = [int(r[len(prefix) :]) for r in refs if r and r[len(prefix) :].isdigit()]
        seq = max(numbers, default=0) + 1
        return f"{prefix}{seq:04d}"

    # ------------------------------------------------------------------ customers
    async def create_customer(self, body: CustomerCreate) -> CustomerOut:
        self._p.require(MANAGE_CUSTOMER)
        customer = Customer(
            organization_id=self._org,
            name=body.name,
            normalized_name=normalize_name(body.name),
            contact_name=body.contact_name,
            email=body.email,
            phone=body.phone,
            country_code=body.country_code,
            currency=body.currency,
            notes=body.notes,
        )
        self._s.add(customer)
        self._s.add(
            AuditLog(
                organization_id=self._org,
                actor_user_id=self._p.user_id,
                action="sales.customer_created",
                entity_type="customer",
                entity_id=customer.id,
                details={"name": customer.name},
            )
        )
        await self._s.commit()
        return self._customer_out(customer)

    async def list_customers(self, *, q: str | None, limit: int, offset: int) -> CustomerPage:
        self._p.require(READ_CUSTOMER)
        limit = max(1, min(limit, PAGE_MAX))
        conditions: list[Any] = [Customer.organization_id == self._org]
        if q and q.strip():
            pattern = _like(q.strip())
            conditions.append(
                or_(
                    Customer.name.ilike(pattern, escape="\\"),
                    Customer.normalized_name.ilike(pattern, escape="\\"),
                    Customer.email.ilike(pattern, escape="\\"),
                )
            )
        total = (
            await self._s.execute(select(func.count()).select_from(Customer).where(*conditions))
        ).scalar_one()
        rows = (
            (
                await self._s.execute(
                    select(Customer)
                    .where(*conditions)
                    .order_by(Customer.normalized_name, Customer.id)
                    .limit(limit)
                    .offset(offset)
                )
            )
            .scalars()
            .all()
        )
        return CustomerPage(items=[self._customer_item(c) for c in rows], total=int(total))

    async def get_customer(self, customer_id: uuid.UUID) -> CustomerOut:
        self._p.require(READ_CUSTOMER)
        return self._customer_out(await self._customer(customer_id))

    async def update_customer(self, customer_id: uuid.UUID, body: CustomerUpdate) -> CustomerOut:
        self._p.require(MANAGE_CUSTOMER)
        customer = await self._customer(customer_id)
        for field in ("contact_name", "email", "phone", "country_code", "currency", "notes"):
            setattr(customer, field, getattr(body, field))
        self._s.add(
            AuditLog(
                organization_id=self._org,
                actor_user_id=self._p.user_id,
                action="sales.customer_updated",
                entity_type="customer",
                entity_id=customer.id,
                details={"name": customer.name},
            )
        )
        await self._s.commit()
        return self._customer_out(customer)

    async def _customer(self, customer_id: uuid.UUID) -> Customer:
        customer = (
            await self._s.execute(
                select(Customer).where(
                    Customer.organization_id == self._org, Customer.id == customer_id
                )
            )
        ).scalar_one_or_none()
        if customer is None:
            raise AppError(ErrorCode.NOT_FOUND, "Customer not found")
        return customer

    @staticmethod
    def _customer_item(c: Customer) -> CustomerListItem:
        return CustomerListItem(
            id=c.id,
            name=c.name,
            contact_name=c.contact_name,
            email=c.email,
            country_code=c.country_code,
            currency=c.currency,
            created_at=c.created_at,
        )

    @staticmethod
    def _customer_out(c: Customer) -> CustomerOut:
        return CustomerOut(
            id=c.id,
            organization_id=c.organization_id,
            name=c.name,
            contact_name=c.contact_name,
            email=c.email,
            phone=c.phone,
            country_code=c.country_code,
            currency=c.currency,
            notes=c.notes,
            is_demo=c.is_demo,
            created_at=c.created_at,
            updated_at=c.updated_at,
        )

    # ------------------------------------------------------------------ sales requests
    async def create_request(self, body: SalesRequestCreate) -> SalesRequestOut:
        self._p.require(MANAGE_QUOTE)
        await self._customer(body.customer_id)  # foreign customers are "not found"
        request = SalesRequest(
            organization_id=self._org,
            customer_id=body.customer_id,
            reference=body.reference or await self._next_reference(),
            title=body.title,
            description=body.description,
            origin=body.origin,
            currency=body.currency,
            is_private=body.is_private,
            created_by_user_id=self._p.user_id,
        )
        self._s.add(request)
        self._s.add(
            AuditLog(
                organization_id=self._org,
                actor_user_id=self._p.user_id,
                action="sales.request_created",
                entity_type="sales_request",
                entity_id=request.id,
                details={"reference": request.reference},
            )
        )
        await self._s.commit()
        return await self._request_out(request, can_edit=True)

    async def list_requests(
        self, *, q: str | None, status: S | None, limit: int, offset: int
    ) -> SalesRequestPage:
        self._p.require(READ_QUOTE)
        limit = max(1, min(limit, PAGE_MAX))
        conditions: list[Any] = [
            SalesRequest.organization_id == self._org,
            self._visible_requests(),
        ]
        if q and q.strip():
            pattern = _like(q.strip())
            conditions.append(
                or_(
                    SalesRequest.reference.ilike(pattern, escape="\\"),
                    SalesRequest.title.ilike(pattern, escape="\\"),
                )
            )
        if status is not None:
            conditions.append(SalesRequest.status == status)
        total = (
            await self._s.execute(select(func.count()).select_from(SalesRequest).where(*conditions))
        ).scalar_one()
        rows = (
            await self._s.execute(
                select(SalesRequest, Customer.name)
                .join(
                    Customer,
                    and_(
                        Customer.organization_id == SalesRequest.organization_id,
                        Customer.id == SalesRequest.customer_id,
                    ),
                )
                .where(*conditions)
                .order_by(SalesRequest.created_at.desc(), SalesRequest.id)
                .limit(limit)
                .offset(offset)
            )
        ).all()
        return SalesRequestPage(
            items=[
                SalesRequestListItem(
                    id=r.id,
                    reference=r.reference,
                    title=r.title,
                    customer_name=cname,
                    status=r.status,
                    origin=r.origin,
                    is_private=r.is_private,
                    created_at=r.created_at,
                    updated_at=r.updated_at,
                )
                for r, cname in rows
            ],
            total=int(total),
        )

    async def get_request(self, request_id: uuid.UUID) -> SalesRequestOut:
        self._p.require(READ_QUOTE)
        request = await self._request(request_id)
        return await self._request_out(
            request, can_edit=request.status is S.DRAFT and MANAGE_QUOTE in self._p.permissions
        )

    async def update_request(
        self, request_id: uuid.UUID, body: SalesRequestUpdate
    ) -> SalesRequestOut:
        self._p.require(MANAGE_QUOTE)
        request = await self._lock_request(request_id)
        if request.status is not S.DRAFT:
            raise AppError(ErrorCode.SALES_INVALID_STATE, "Only draft requests are editable.")
        if request.version != body.expected_version:
            raise AppError(ErrorCode.SALES_CONFLICT, "The request changed; reload and retry.")
        if body.is_private is not None and body.is_private != request.is_private:
            if not self._may_toggle_private(request):
                raise AppError(
                    ErrorCode.FORBIDDEN,
                    "Only the creator or an executive can change a request's confidentiality.",
                )
            request.is_private = body.is_private
        request.title = body.title
        request.description = body.description
        request.currency = body.currency
        request.version += 1
        self._s.add(
            AuditLog(
                organization_id=self._org,
                actor_user_id=self._p.user_id,
                action="sales.request_updated",
                entity_type="sales_request",
                entity_id=request.id,
                details={"reference": request.reference},
            )
        )
        await self._s.commit()
        return await self._request_out(request, can_edit=True)

    async def transition_request(
        self, request_id: uuid.UUID, action: str, body: SalesRequestTransition
    ) -> SalesRequestOut:
        target = lc.MANUAL_ACTIONS.get(action)
        if target is None:
            raise AppError(ErrorCode.SALES_INVALID, f"Unknown action: {action}")
        request = await self._lock_request(request_id)
        if request.version != body.expected_version:
            raise AppError(ErrorCode.SALES_CONFLICT, "The request changed; reload and retry.")
        if target is S.SENT:
            self._p.require(SEND_QUOTE)
            await self._require_ready_quote(request.id)
        else:
            self._p.require(MANAGE_QUOTE)
        lc.move(self._s, request, target, actor_user_id=self._p.user_id, reason=body.reason)
        if target is S.SENT:
            await self._mark_quotes(request.id, Q.READY, Q.SENT)
        elif target is S.ACCEPTED:
            await self._mark_quotes(request.id, Q.SENT, Q.ACCEPTED)
        elif target is S.REJECTED:
            await self._mark_quotes(request.id, Q.SENT, Q.REJECTED)
        request.version += 1
        await self._s.commit()
        return await self._request_out(request, can_edit=False)

    async def _request(self, request_id: uuid.UUID) -> SalesRequest:
        return await self.visible_request(request_id)

    async def visible_request(self, request_id: uuid.UUID) -> SalesRequest:
        """The request, when this caller may see it. A confidential request they may not see is
        reported exactly like a missing one, so an id can never confirm that it exists."""
        request = (
            await self._s.execute(
                select(SalesRequest).where(
                    SalesRequest.organization_id == self._org,
                    SalesRequest.id == request_id,
                    self._visible_requests(),
                )
            )
        ).scalar_one_or_none()
        if request is None:
            raise AppError(ErrorCode.NOT_FOUND, "Request not found")
        return request

    async def _lock_request(self, request_id: uuid.UUID) -> SalesRequest:
        request = (
            await self._s.execute(
                select(SalesRequest)
                .where(
                    SalesRequest.organization_id == self._org,
                    SalesRequest.id == request_id,
                    self._visible_requests(),
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if request is None:
            raise AppError(ErrorCode.NOT_FOUND, "Request not found")
        return request

    async def _require_ready_quote(self, request_id: uuid.UUID) -> None:
        """Sending needs at least one READY quotation that has not passed its validity date."""
        quotes = (
            (
                await self._s.execute(
                    select(CustomerQuote).where(
                        CustomerQuote.organization_id == self._org,
                        CustomerQuote.sales_request_id == request_id,
                        CustomerQuote.status == Q.READY,
                    )
                )
            )
            .scalars()
            .all()
        )
        if not quotes:
            raise AppError(
                ErrorCode.SALES_INVALID_STATE, "A READY quotation is required before sending."
            )
        today = utcnow().date()
        expired: list[str] = []
        for quote in quotes:
            revision = await self._latest_revision(quote.id)
            if revision is None or revision.valid_until is None:
                expired.append(f"{quote.reference} (no validity date)")
                continue
            if revision.valid_until < today:
                expired.append(f"{quote.reference} (expired {revision.valid_until.isoformat()})")
                continue
            return
        raise AppError(
            ErrorCode.SALES_INVALID_STATE,
            "Every READY quotation is expired or has no validity date: "
            + ", ".join(expired)
            + ". Add a revision before sending.",
        )

    async def _mark_quotes(self, request_id: uuid.UUID, from_status: Q, to_status: Q) -> None:
        quotes = (
            (
                await self._s.execute(
                    select(CustomerQuote).where(
                        CustomerQuote.organization_id == self._org,
                        CustomerQuote.sales_request_id == request_id,
                        CustomerQuote.status == from_status,
                    )
                )
            )
            .scalars()
            .all()
        )
        for q in quotes:
            q.status = to_status
            self._s.add(
                AuditLog(
                    organization_id=self._org,
                    actor_user_id=self._p.user_id,
                    action="sales.quote_status_changed",
                    entity_type="customer_quote",
                    entity_id=q.id,
                    details={"from": from_status.value, "to": to_status.value},
                )
            )

    def _allowed_actions(self, status: S) -> list[str]:
        if MANAGE_QUOTE not in self._p.permissions:
            return []
        actions = lc.manual_actions(status)
        if "send" in actions and SEND_QUOTE not in self._p.permissions:
            actions.remove("send")
        return actions

    async def _request_out(self, request: SalesRequest, *, can_edit: bool) -> SalesRequestOut:
        customer_name = (
            await self._s.execute(
                select(Customer.name).where(
                    Customer.organization_id == self._org, Customer.id == request.customer_id
                )
            )
        ).scalar_one_or_none()
        quotes = (
            (
                await self._s.execute(
                    select(CustomerQuote)
                    .where(
                        CustomerQuote.organization_id == self._org,
                        CustomerQuote.sales_request_id == request.id,
                    )
                    .order_by(CustomerQuote.created_at, CustomerQuote.id)
                )
            )
            .scalars()
            .all()
        )
        by_quote: dict[uuid.UUID, list[CustomerQuoteRevision]] = {}
        if quotes:
            revs = (
                (
                    await self._s.execute(
                        select(CustomerQuoteRevision)
                        .where(
                            CustomerQuoteRevision.organization_id == self._org,
                            CustomerQuoteRevision.customer_quote_id.in_([q.id for q in quotes]),
                        )
                        .order_by(
                            CustomerQuoteRevision.customer_quote_id,
                            CustomerQuoteRevision.revision_number,
                        )
                    )
                )
                .scalars()
                .all()
            )
            for r in revs:
                by_quote.setdefault(r.customer_quote_id, []).append(r)
        quote_links: list[CustomerQuoteLink] = []
        for q in quotes:
            rs = by_quote.get(q.id, [])
            latest = rs[-1] if rs else None
            quote_links.append(
                CustomerQuoteLink(
                    id=q.id,
                    reference=q.reference,
                    status=q.status,
                    currency=latest.currency if latest else "",
                    total_amount=latest.total_amount if latest else Decimal("0"),
                    revision_count=len(rs),
                )
            )
        return SalesRequestOut(
            id=request.id,
            customer_id=request.customer_id,
            customer_name=customer_name or "",
            reference=request.reference,
            title=request.title,
            description=request.description,
            origin=request.origin,
            status=request.status,
            version=request.version,
            currency=request.currency,
            is_private=request.is_private,
            quotes=quote_links,
            can_edit=can_edit,
            allowed_actions=self._allowed_actions(request.status),
            created_at=request.created_at,
            updated_at=request.updated_at,
        )

    # ------------------------------------------------------------------ customer quotations
    async def create_quote(self, body: CustomerQuoteCreate) -> CustomerQuoteOut:
        self._p.require(MANAGE_QUOTE)
        request = await self._lock_request(body.sales_request_id)
        if request.status not in (S.DRAFT, S.OPEN):
            raise AppError(
                ErrorCode.SALES_INVALID_STATE,
                "Quotations can only be added to a draft or open request.",
            )
        payload, total = revision_payload(body.first_revision)
        quote = CustomerQuote(
            organization_id=self._org,
            sales_request_id=request.id,
            reference=body.reference,
            status=Q.DRAFT,
            created_by_user_id=self._p.user_id,
        )
        self._s.add(quote)
        await self._s.flush()
        self._s.add(
            CustomerQuoteRevision(
                organization_id=self._org,
                customer_quote_id=quote.id,
                revision_number=1,
                currency=body.first_revision.currency,
                total_amount=total,
                quoted_on=body.first_revision.quoted_on,
                valid_until=body.first_revision.valid_until,
                payload=payload,
            )
        )
        self._s.add(
            AuditLog(
                organization_id=self._org,
                actor_user_id=self._p.user_id,
                action="sales.quote_created",
                entity_type="customer_quote",
                entity_id=quote.id,
                details={"reference": quote.reference},
            )
        )
        await self._s.commit()
        return await self._quote_out(quote)

    async def get_quote(self, quote_id: uuid.UUID) -> CustomerQuoteOut:
        self._p.require(READ_QUOTE)
        return await self._quote_out(await self._quote(quote_id))

    async def add_revision(
        self, quote_id: uuid.UUID, body: CustomerQuoteRevisionCreate
    ) -> CustomerQuoteOut:
        self._p.require(MANAGE_QUOTE)
        quote = await self._lock_quote(quote_id)
        if quote.status not in (Q.DRAFT, Q.READY):
            raise AppError(ErrorCode.SALES_INVALID_STATE, "This quotation cannot be revised.")
        payload, total = revision_payload(body)
        self._s.add(
            CustomerQuoteRevision(
                organization_id=self._org,
                customer_quote_id=quote.id,
                revision_number=await self._next_revision_number(quote.id),
                currency=body.currency,
                total_amount=total,
                quoted_on=body.quoted_on,
                valid_until=body.valid_until,
                payload=payload,
            )
        )
        quote.version += 1
        quote.status = Q.DRAFT
        self._s.add(
            AuditLog(
                organization_id=self._org,
                actor_user_id=self._p.user_id,
                action="sales.quote_revised",
                entity_type="customer_quote",
                entity_id=quote.id,
                details={"reference": quote.reference},
            )
        )
        await self._s.commit()
        return await self._quote_out(quote)

    async def ready_quote(self, quote_id: uuid.UUID) -> CustomerQuoteOut:
        self._p.require(MANAGE_QUOTE)
        quote = await self._lock_quote(quote_id)
        if quote.status is not Q.DRAFT:
            raise AppError(
                ErrorCode.SALES_INVALID_STATE, "Only a draft quotation can be made ready."
            )
        revision = await self._latest_revision(quote.id)
        if revision is None:
            raise AppError(
                ErrorCode.SALES_INVALID_STATE, "A quotation needs a revision before it is ready."
            )
        today = utcnow().date()
        if revision.valid_until is None:
            raise AppError(
                ErrorCode.SALES_INVALID_STATE,
                f"Quotation {quote.reference} has no validity date; "
                "add a revision before marking it ready.",
            )
        if revision.valid_until < today:
            raise AppError(
                ErrorCode.SALES_INVALID_STATE,
                f"Quotation {quote.reference} expired on {revision.valid_until.isoformat()}; "
                "add a revision with a later validity date first.",
            )
        quote.status = Q.READY
        self._s.add(
            AuditLog(
                organization_id=self._org,
                actor_user_id=self._p.user_id,
                action="sales.quote_ready",
                entity_type="customer_quote",
                entity_id=quote.id,
                details={"reference": quote.reference},
            )
        )
        await self._s.commit()
        return await self._quote_out(quote)

    async def quote_document(
        self, quote_id: uuid.UUID, *, fmt: QuoteDocumentFormat = "pdf"
    ) -> tuple[bytes, str, str]:
        """Render the latest revision of ``quote_id`` as ``pdf`` (default) or ``docx``.

        Authorization (``customer_quote.read``) and tenant scoping are identical for every format,
        so a document never exposes more than the caller may already read.
        """
        self._p.require(READ_QUOTE)
        quote = await self._quote(quote_id)
        request = await self._request(quote.sales_request_id)
        customer = await self._customer(request.customer_id)
        revision = await self._latest_revision(quote.id)
        if revision is None:
            raise AppError(ErrorCode.SALES_INVALID_STATE, "The quotation has no revision.")
        org_name = (
            await self._s.execute(select(Organization.name).where(Organization.id == self._org))
        ).scalar_one()
        document = build_quote_document(
            organization_name=org_name,
            request=request,
            customer=customer,
            quote=quote,
            revision=revision,
        )
        return (
            render_quote(document, fmt),
            f"{document['reference']}.{fmt}",
            QUOTE_DOCUMENT_MEDIA_TYPES[fmt],
        )

    async def _quote(self, quote_id: uuid.UUID) -> CustomerQuote:
        quote = (
            await self._s.execute(
                select(CustomerQuote).where(
                    CustomerQuote.organization_id == self._org,
                    CustomerQuote.id == quote_id,
                    self._visible_quotes(),
                )
            )
        ).scalar_one_or_none()
        if quote is None:
            raise AppError(ErrorCode.NOT_FOUND, "Quotation not found")
        return quote

    async def _lock_quote(self, quote_id: uuid.UUID) -> CustomerQuote:
        quote = (
            await self._s.execute(
                select(CustomerQuote)
                .where(
                    CustomerQuote.organization_id == self._org,
                    CustomerQuote.id == quote_id,
                    self._visible_quotes(),
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if quote is None:
            raise AppError(ErrorCode.NOT_FOUND, "Quotation not found")
        return quote

    async def _latest_revision(self, quote_id: uuid.UUID) -> CustomerQuoteRevision | None:
        return (
            await self._s.execute(
                select(CustomerQuoteRevision)
                .where(
                    CustomerQuoteRevision.organization_id == self._org,
                    CustomerQuoteRevision.customer_quote_id == quote_id,
                )
                .order_by(CustomerQuoteRevision.revision_number.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    async def _next_revision_number(self, quote_id: uuid.UUID) -> int:
        max_num = (
            await self._s.execute(
                select(func.max(CustomerQuoteRevision.revision_number)).where(
                    CustomerQuoteRevision.organization_id == self._org,
                    CustomerQuoteRevision.customer_quote_id == quote_id,
                )
            )
        ).scalar_one_or_none()
        return (max_num or 0) + 1

    async def _quote_out(self, quote: CustomerQuote) -> CustomerQuoteOut:
        revs = (
            (
                await self._s.execute(
                    select(CustomerQuoteRevision)
                    .where(
                        CustomerQuoteRevision.organization_id == self._org,
                        CustomerQuoteRevision.customer_quote_id == quote.id,
                    )
                    .order_by(CustomerQuoteRevision.revision_number)
                )
            )
            .scalars()
            .all()
        )
        return CustomerQuoteOut(
            id=quote.id,
            sales_request_id=quote.sales_request_id,
            reference=quote.reference,
            status=quote.status,
            version=quote.version,
            revisions=[self._revision_out(r) for r in revs],
            created_at=quote.created_at,
            updated_at=quote.updated_at,
        )

    @staticmethod
    def _line_out(line: dict[str, Any]) -> QuoteLineOut:
        return QuoteLineOut(
            line_number=int(line.get("line_number", "0")),
            description=str(line.get("description", "")),
            quantity=Decimal(str(line.get("quantity", "0"))),
            unit=line.get("unit"),
            unit_price=Decimal(str(line.get("unit_price", "0"))),
            line_total=Decimal(str(line.get("line_total", "0"))),
        )

    @staticmethod
    def _revision_out(rev: CustomerQuoteRevision) -> CustomerQuoteRevisionOut:
        payload = rev.payload if isinstance(rev.payload, dict) else {}
        lines = payload.get("lines", []) if isinstance(payload.get("lines"), list) else []
        return CustomerQuoteRevisionOut(
            revision_number=rev.revision_number,
            currency=rev.currency,
            total_amount=rev.total_amount,
            quoted_on=rev.quoted_on,
            valid_until=rev.valid_until,
            lines=[SalesService._line_out(ln) for ln in lines],
            terms=payload.get("terms"),
            notes=payload.get("notes"),
            created_at=rev.created_at,
        )
