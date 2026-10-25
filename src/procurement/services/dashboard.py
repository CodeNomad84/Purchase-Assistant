"""Dashboard read model. All arithmetic is deterministic Decimal code."""

import uuid
from collections import defaultdict
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from procurement.models import AuditLog, HistoricalQuote, Inquiry, Product, Supplier, User
from procurement.models.enums import InquiryReviewStatus, SupplierStatus
from procurement.schemas.dashboard import ActivityItem, DashboardOut, PriceSpread

ACTIVITY_LIMIT = 10
SPREAD_LIMIT = 5
_PERCENT_QUANT = Decimal("0.1")


@dataclass(frozen=True)
class QuotePoint:
    product_id: uuid.UUID
    product_name: str
    supplier_id: uuid.UUID
    currency: str
    unit_price: Decimal
    quoted_ordinal: int  # sortable recency (date ordinal; 0 when the quote is undated)


def compute_price_spreads(points: list[QuotePoint], limit: int = SPREAD_LIMIT) -> list[PriceSpread]:
    """Spread between the cheapest and dearest *latest quote per supplier*, per product+currency.

    Needs >= 2 suppliers in the same currency; otherwise the product is omitted (not guessed).
    """
    latest: dict[tuple[uuid.UUID, str, uuid.UUID], QuotePoint] = {}
    for p in points:
        key = (p.product_id, p.currency, p.supplier_id)
        if key not in latest or p.quoted_ordinal > latest[key].quoted_ordinal:
            latest[key] = p
    groups: dict[tuple[uuid.UUID, str], list[QuotePoint]] = defaultdict(list)
    for (product_id, currency, _), p in latest.items():
        groups[(product_id, currency)].append(p)

    spreads: list[PriceSpread] = []
    for (product_id, currency), items in groups.items():
        if len(items) < 2:
            continue
        low = min(i.unit_price for i in items)
        high = max(i.unit_price for i in items)
        if low <= 0:
            continue  # a zero price cannot anchor a percentage
        pct = ((high - low) / low * 100).quantize(_PERCENT_QUANT, rounding=ROUND_HALF_UP)
        spreads.append(
            PriceSpread(
                product_id=product_id,
                product_name=items[0].product_name,
                currency=currency,
                supplier_count=len(items),
                lowest=low,
                highest=high,
                spread_percent=pct,
            )
        )
    spreads.sort(key=lambda s: (-s.spread_percent, s.product_name, s.currency))
    return spreads[:limit]


def describe_activity(action: str, details: dict[str, object]) -> str:
    label = action.replace(".", " ").replace("_", " ")
    ref = details.get("reference")
    return f"{label} ({ref})" if ref else label


async def build_dashboard(session: AsyncSession, organization_id: uuid.UUID) -> DashboardOut:
    async def count(stmt_where: list[object], model: type) -> int:
        stmt = select(func.count()).select_from(model).where(*stmt_where)  # type: ignore[arg-type]
        return int((await session.execute(stmt)).scalar_one())

    org_inq = Inquiry.organization_id == organization_id
    total = await count([org_inq], Inquiry)
    pending = await count(
        [org_inq, Inquiry.review_status == InquiryReviewStatus.PENDING_REVIEW], Inquiry
    )
    awaiting = await count(
        [
            org_inq,
            Inquiry.review_status.in_(
                [InquiryReviewStatus.PENDING_REVIEW, InquiryReviewStatus.CLARIFICATION_REQUESTED]
            ),
        ],
        Inquiry,
    )
    candidates = await count(
        [Supplier.organization_id == organization_id, Supplier.status == SupplierStatus.CANDIDATE],
        Supplier,
    )
    products = await count([Product.organization_id == organization_id], Product)
    demo_flags = await session.execute(select(func.bool_or(Inquiry.is_demo)).where(org_inq))

    quote_rows = await session.execute(
        select(
            HistoricalQuote.product_id,
            Product.name,
            HistoricalQuote.supplier_id,
            HistoricalQuote.currency,
            HistoricalQuote.unit_price,
            HistoricalQuote.quoted_on,
        )
        .join(
            Product,
            (Product.organization_id == HistoricalQuote.organization_id)
            & (Product.id == HistoricalQuote.product_id),
        )
        .where(HistoricalQuote.organization_id == organization_id)
    )
    points = [
        QuotePoint(r[0], r[1], r[2], r[3], r[4], r[5].toordinal() if r[5] else 0)
        for r in quote_rows.all()
    ]

    activity_rows = await session.execute(
        select(AuditLog, User.display_name)
        .outerjoin(User, User.id == AuditLog.actor_user_id)
        .where(AuditLog.organization_id == organization_id)
        .order_by(AuditLog.created_at.desc(), AuditLog.id)
        .limit(ACTIVITY_LIMIT)
    )
    activity = [
        ActivityItem(
            id=log.id,
            action=log.action,
            entity_type=log.entity_type,
            entity_id=log.entity_id,
            actor_name=name,
            summary=describe_activity(log.action, log.details),
            created_at=log.created_at,
        )
        for log, name in activity_rows.all()
    ]
    return DashboardOut(
        is_demo_environment=bool(demo_flags.scalar_one()),
        total_requests=total,
        awaiting_review=awaiting,
        pending_approvals=pending,
        supplier_candidates=candidates,
        products=products,
        price_spreads=compute_price_spreads(points),
        recent_activity=activity,
    )
