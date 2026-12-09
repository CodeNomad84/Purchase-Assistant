"""The follow-up board: deterministic alerts from stored dates.

Every alert is a pure function of rows this organization already stored - a line item's
``needed_by``, a quotation revision's ``valid_until``, an approval request's age. No date is
estimated, no amount is recomputed, and a row without a stored date produces no due-date alert.

Scoping is two-layered:

* tenant: every query is filtered by ``organization_id`` from the authenticated principal;
* permission and confidentiality: a section is only queried when the caller holds its read
  permission, and a private sales request stays invisible to everyone except its creator and the
  executive level (the same rule the sales service applies to every read path).
"""

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import and_, distinct, func, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from procurement.api.deps import Principal
from procurement.core.clock import utcnow
from procurement.models import (
    ApprovalRequest,
    Comparison,
    Customer,
    CustomerQuote,
    CustomerQuoteRevision,
    Inquiry,
    LineItem,
    Quote,
    QuoteRevision,
    SalesRequest,
    Supplier,
)
from procurement.models.enums import (
    ApprovalRequestStatus,
    CustomerQuoteStatus,
    InquiryReviewStatus,
    InquiryStatus,
    QuoteStatus,
    SalesRequestStatus,
)
from procurement.schemas.alerts import AlertCounts, AlertItem, AlertKind, AlertsOut
from procurement.services.alerts.rules import (
    APPROVAL_CRITICAL_AGE_DAYS,
    APPROVAL_WARNING_AGE_DAYS,
    REVIEW_CRITICAL_AGE_DAYS,
    REVIEW_WARNING_AGE_DAYS,
    SEVERITY_RANK,
    age_severity,
    days_since,
    days_until,
    due_phrase,
    due_severity,
)

READ_INQUIRY = "inquiry.read"
READ_QUOTE = "quote.read"
READ_APPROVALS = ("approval.review", "approval.submit", "approval.read_all")
READ_SALES = ("customer_quote.read", "customer_quote.manage", "customer_quote.send")
CONFIDENTIAL = "confidential.read_all"

DEFAULT_WITHIN_DAYS = 7
MAX_WITHIN_DAYS = 60
MAX_ITEMS = 50
MESSAGE_MAX = 400

# Requests still collecting or evaluating quotations: the states where a deadline means work.
ACTIVE_INQUIRY = (InquiryStatus.OPEN, InquiryStatus.IMPORTED, InquiryStatus.EVALUATION)
# Quotations a buyer can still act on; an accepted or rejected one needs no follow-up.
OPEN_QUOTE = (QuoteStatus.RECEIVED, QuoteStatus.UNDER_REVIEW)
OPEN_SALES_REQUEST = (SalesRequestStatus.OPEN, SalesRequestStatus.SENT)
LIVE_CUSTOMER_QUOTE = (CustomerQuoteStatus.READY, CustomerQuoteStatus.SENT)
AWAITING_REVIEW = (
    InquiryReviewStatus.PENDING_REVIEW,
    InquiryReviewStatus.CLARIFICATION_REQUESTED,
)


def _money(value: Decimal) -> str:
    """Exact decimal text (no float, no rounding): "12500.0000" stays as stored."""
    return format(value, "f")


def _order(alert: AlertItem) -> tuple[int, int, str, str]:
    """Critical first, then the closest date; the id keeps the order stable for equal rows."""
    return (
        SEVERITY_RANK[alert.severity],
        alert.days_remaining if alert.days_remaining is not None else 10**6,
        alert.kind,
        alert.id,
    )


class AlertService:
    def __init__(
        self, session: AsyncSession, principal: Principal, *, today: date | None = None
    ) -> None:
        self._s = session
        self._p = principal
        self._org = principal.organization_id
        # Injected so tests are not tied to the wall clock; production uses the real date.
        self._today = today or utcnow().date()

    # ------------------------------------------------------------------ scoping helpers
    def _can(self, *permissions: str) -> bool:
        return any(permission in self._p.permissions for permission in permissions)

    def _visible_requests(self) -> Any:
        """A private sales request is visible to its creator and the executive level only."""
        if CONFIDENTIAL in self._p.permissions:
            return true()
        return or_(
            SalesRequest.is_private.is_(False),
            SalesRequest.created_by_user_id == self._p.user_id,
        )

    # ------------------------------------------------------------------------- collection
    async def collect(
        self, within_days: int = DEFAULT_WITHIN_DAYS, limit: int = MAX_ITEMS
    ) -> AlertsOut:
        horizon = self._today + timedelta(days=within_days)
        items: list[AlertItem] = []
        if self._can(READ_INQUIRY):
            items.extend(await self._requests_awaiting_quotes(horizon))
            items.extend(await self._reviews_aging())
        if self._can(READ_QUOTE):
            items.extend(await self._supplier_quotes(horizon))
        if self._can(*READ_APPROVALS):
            items.extend(await self._approvals_aging())
        if self._can(*READ_SALES):
            items.extend(await self._customer_quotes(horizon))
        items.sort(key=_order)
        counts = AlertCounts(
            critical=sum(1 for item in items if item.severity == "critical"),
            warning=sum(1 for item in items if item.severity == "warning"),
            info=sum(1 for item in items if item.severity == "info"),
        )
        return AlertsOut(
            generated_at=utcnow(),
            within_days=within_days,
            total=len(items),
            counts=counts,
            items=items[:limit],
        )

    # ------------------------------------------------------- procurement requests (RFQs)
    async def _requests_awaiting_quotes(self, horizon: date) -> list[AlertItem]:
        """Open requests whose stored need-by date has arrived or is inside the window."""
        deadline = func.min(LineItem.needed_by).label("deadline")
        quotes = func.count(distinct(Quote.id)).label("quote_count")
        rows = (
            await self._s.execute(
                select(Inquiry.id, Inquiry.reference, deadline, quotes)
                .outerjoin(
                    LineItem,
                    and_(
                        LineItem.organization_id == Inquiry.organization_id,
                        LineItem.inquiry_id == Inquiry.id,
                    ),
                )
                .outerjoin(
                    Quote,
                    and_(
                        Quote.organization_id == Inquiry.organization_id,
                        Quote.inquiry_id == Inquiry.id,
                    ),
                )
                .where(
                    Inquiry.organization_id == self._org,
                    Inquiry.status.in_(ACTIVE_INQUIRY),
                )
                .group_by(Inquiry.id, Inquiry.reference)
            )
        ).all()
        alerts: list[AlertItem] = []
        for row in rows:
            if row.deadline is None or row.deadline > horizon:
                continue  # no stored date: nothing can be due about it
            remaining = days_until(self._today, row.deadline)
            quote_count = int(row.quote_count or 0)
            kind: AlertKind = "rfq_no_quotes" if quote_count == 0 else "rfq_due_soon"
            detail = (
                "no supplier quotation yet"
                if quote_count == 0
                else f"{quote_count} supplier quotation{'' if quote_count == 1 else 's'} received"
            )
            alerts.append(
                AlertItem(
                    id=f"{kind}:{row.id}",
                    kind=kind,
                    severity=due_severity(remaining),
                    entity_type="inquiry",
                    entity_id=row.id,
                    href=f"/rfqs/{row.id}",
                    reference=row.reference,
                    counterparty=None,
                    due_on=row.deadline,
                    days_remaining=remaining,
                    age_days=None,
                    amount=None,
                    currency=None,
                    message=(
                        f"{row.reference}: {detail}; line items are needed by "
                        f"{row.deadline.isoformat()} ({due_phrase(remaining)})."
                    )[:MESSAGE_MAX],
                )
            )
        return alerts

    async def _reviews_aging(self) -> list[AlertItem]:
        """Requests queued for category-manager review longer than the warning age."""
        rows = (
            await self._s.execute(
                select(
                    Inquiry.id,
                    Inquiry.reference,
                    Inquiry.review_status,
                    Inquiry.updated_at,
                ).where(
                    Inquiry.organization_id == self._org,
                    Inquiry.review_status.in_(AWAITING_REVIEW),
                )
            )
        ).all()
        alerts: list[AlertItem] = []
        for row in rows:
            age = days_since(self._today, row.updated_at)
            if age < REVIEW_WARNING_AGE_DAYS:
                continue
            status = str(row.review_status.value).replace("_", " ")
            alerts.append(
                AlertItem(
                    id=f"request_needs_review:{row.id}",
                    kind="request_needs_review",
                    severity=age_severity(
                        age,
                        warn_after=REVIEW_WARNING_AGE_DAYS,
                        critical_after=REVIEW_CRITICAL_AGE_DAYS,
                    ),
                    entity_type="inquiry",
                    entity_id=row.id,
                    href=f"/review/{row.id}",
                    reference=row.reference,
                    counterparty=None,
                    due_on=None,
                    days_remaining=None,
                    age_days=age,
                    amount=None,
                    currency=None,
                    message=(
                        f"{row.reference} has been {status} for {age} day{'' if age == 1 else 's'}."
                    )[:MESSAGE_MAX],
                )
            )
        return alerts

    # ----------------------------------------------------------- supplier quotations
    async def _supplier_quotes(self, horizon: date) -> list[AlertItem]:
        """The latest revision of each quotation, when its stored validity is running out."""
        latest = (
            select(
                QuoteRevision.quote_id.label("quote_id"),
                func.max(QuoteRevision.revision_number).label("revision_number"),
            )
            .where(QuoteRevision.organization_id == self._org)
            .group_by(QuoteRevision.quote_id)
            .subquery()
        )
        rows = (
            await self._s.execute(
                select(
                    QuoteRevision.quote_id,
                    QuoteRevision.valid_until,
                    QuoteRevision.total_amount,
                    QuoteRevision.currency,
                    Supplier.name.label("supplier_name"),
                    Inquiry.reference.label("reference"),
                )
                .join(
                    latest,
                    and_(
                        latest.c.quote_id == QuoteRevision.quote_id,
                        latest.c.revision_number == QuoteRevision.revision_number,
                    ),
                )
                .join(
                    Quote,
                    and_(
                        Quote.organization_id == QuoteRevision.organization_id,
                        Quote.id == QuoteRevision.quote_id,
                    ),
                )
                .join(
                    Supplier,
                    and_(
                        Supplier.organization_id == Quote.organization_id,
                        Supplier.id == Quote.supplier_id,
                    ),
                )
                .join(
                    Inquiry,
                    and_(
                        Inquiry.organization_id == Quote.organization_id,
                        Inquiry.id == Quote.inquiry_id,
                    ),
                )
                .where(
                    QuoteRevision.organization_id == self._org,
                    QuoteRevision.valid_until.is_not(None),
                    QuoteRevision.valid_until <= horizon,
                    Quote.status.in_(OPEN_QUOTE),
                    Inquiry.status.in_(ACTIVE_INQUIRY),
                )
            )
        ).all()
        alerts: list[AlertItem] = []
        for row in rows:
            remaining = days_until(self._today, row.valid_until)
            expired = remaining < 0
            kind: AlertKind = "supplier_quote_expired" if expired else "supplier_quote_expiring"
            when = (
                f"expired on {row.valid_until.isoformat()}"
                if expired
                else f"is valid until {row.valid_until.isoformat()} ({due_phrase(remaining)})"
            )
            alerts.append(
                AlertItem(
                    id=f"{kind}:{row.quote_id}",
                    kind=kind,
                    severity=due_severity(remaining),
                    entity_type="quote",
                    entity_id=row.quote_id,
                    href=f"/quotations/{row.quote_id}",
                    reference=row.reference,
                    counterparty=row.supplier_name,
                    due_on=row.valid_until,
                    days_remaining=remaining,
                    age_days=None,
                    amount=row.total_amount,
                    currency=row.currency,
                    message=(
                        f"{row.supplier_name} quotation for {row.reference} "
                        f"({row.currency} {_money(row.total_amount)}) {when}."
                    )[:MESSAGE_MAX],
                )
            )
        return alerts

    # ------------------------------------------------------------------------ approvals
    async def _approvals_aging(self) -> list[AlertItem]:
        rows = (
            await self._s.execute(
                select(
                    ApprovalRequest.id,
                    ApprovalRequest.created_at,
                    Inquiry.reference,
                )
                .join(
                    Comparison,
                    and_(
                        Comparison.organization_id == ApprovalRequest.organization_id,
                        Comparison.id == ApprovalRequest.comparison_id,
                    ),
                )
                .join(
                    Inquiry,
                    and_(
                        Inquiry.organization_id == Comparison.organization_id,
                        Inquiry.id == Comparison.inquiry_id,
                    ),
                )
                .where(
                    ApprovalRequest.organization_id == self._org,
                    ApprovalRequest.status == ApprovalRequestStatus.PENDING,
                )
            )
        ).all()
        alerts: list[AlertItem] = []
        for row in rows:
            age = days_since(self._today, row.created_at)
            if age < APPROVAL_WARNING_AGE_DAYS:
                continue
            alerts.append(
                AlertItem(
                    id=f"approval_aging:{row.id}",
                    kind="approval_aging",
                    severity=age_severity(
                        age,
                        warn_after=APPROVAL_WARNING_AGE_DAYS,
                        critical_after=APPROVAL_CRITICAL_AGE_DAYS,
                    ),
                    entity_type="approval",
                    entity_id=row.id,
                    href="/review",
                    reference=row.reference,
                    counterparty=None,
                    due_on=None,
                    days_remaining=None,
                    age_days=age,
                    amount=None,
                    currency=None,
                    message=(
                        f"The approval for {row.reference} has been pending for {age} "
                        f"day{'' if age == 1 else 's'}."
                    )[:MESSAGE_MAX],
                )
            )
        return alerts

    # ------------------------------------------------------------ customer quotations
    async def _customer_quotes(self, horizon: date) -> list[AlertItem]:
        """The latest revision of each customer quotation, when its validity is running out."""
        latest = (
            select(
                CustomerQuoteRevision.customer_quote_id.label("customer_quote_id"),
                func.max(CustomerQuoteRevision.revision_number).label("revision_number"),
            )
            .where(CustomerQuoteRevision.organization_id == self._org)
            .group_by(CustomerQuoteRevision.customer_quote_id)
            .subquery()
        )
        rows = (
            await self._s.execute(
                select(
                    CustomerQuoteRevision.customer_quote_id,
                    CustomerQuoteRevision.valid_until,
                    CustomerQuoteRevision.total_amount,
                    CustomerQuoteRevision.currency,
                    CustomerQuote.reference.label("quote_reference"),
                    SalesRequest.reference.label("request_reference"),
                    Customer.name.label("customer_name"),
                )
                .join(
                    latest,
                    and_(
                        latest.c.customer_quote_id == CustomerQuoteRevision.customer_quote_id,
                        latest.c.revision_number == CustomerQuoteRevision.revision_number,
                    ),
                )
                .join(
                    CustomerQuote,
                    and_(
                        CustomerQuote.organization_id == CustomerQuoteRevision.organization_id,
                        CustomerQuote.id == CustomerQuoteRevision.customer_quote_id,
                    ),
                )
                .join(
                    SalesRequest,
                    and_(
                        SalesRequest.organization_id == CustomerQuote.organization_id,
                        SalesRequest.id == CustomerQuote.sales_request_id,
                    ),
                )
                .join(
                    Customer,
                    and_(
                        Customer.organization_id == SalesRequest.organization_id,
                        Customer.id == SalesRequest.customer_id,
                    ),
                )
                .where(
                    CustomerQuoteRevision.organization_id == self._org,
                    CustomerQuoteRevision.valid_until.is_not(None),
                    CustomerQuoteRevision.valid_until <= horizon,
                    CustomerQuote.status.in_(LIVE_CUSTOMER_QUOTE),
                    SalesRequest.status.in_(OPEN_SALES_REQUEST),
                    self._visible_requests(),
                )
            )
        ).all()
        alerts: list[AlertItem] = []
        for row in rows:
            remaining = days_until(self._today, row.valid_until)
            expired = remaining < 0
            kind: AlertKind = "customer_quote_expired" if expired else "customer_quote_expiring"
            label = row.quote_reference or row.request_reference
            when = (
                f"expired on {row.valid_until.isoformat()}"
                if expired
                else f"is valid until {row.valid_until.isoformat()} ({due_phrase(remaining)})"
            )
            alerts.append(
                AlertItem(
                    id=f"{kind}:{row.customer_quote_id}",
                    kind=kind,
                    severity=due_severity(remaining),
                    entity_type="customer_quote",
                    entity_id=row.customer_quote_id,
                    href=f"/customer-quotes/{row.customer_quote_id}",
                    reference=label,
                    counterparty=row.customer_name,
                    due_on=row.valid_until,
                    days_remaining=remaining,
                    age_days=None,
                    amount=row.total_amount,
                    currency=row.currency,
                    message=(
                        f"Customer quotation {label} for {row.customer_name} "
                        f"({row.currency} {_money(row.total_amount)}) {when}."
                    )[:MESSAGE_MAX],
                )
            )
        return alerts
