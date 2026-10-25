"""Read model for the product catalog (organization-scoped)."""

import uuid
from typing import Any

from sqlalchemy import ColumnElement, and_, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from procurement.core.errors import AppError, ErrorCode
from procurement.core.text import fold_persian_letters
from procurement.models import (
    HistoricalQuote,
    Product,
    ProductAlias,
    SourceDocument,
    Supplier,
    SupplierProduct,
)
from procurement.schemas.products import (
    CurrencyPriceRange,
    ProductDetail,
    ProductListItem,
    ProductPage,
    QuoteOut,
    ReviewReasonOut,
    SupplierLinkOut,
)

MAX_PAGE_SIZE = 100
MAX_QUERY_TOKENS = 8
DEMO_SEED_REF = "demo-seed"
SORTS: dict[str, ColumnElement[Any]] = {
    "name": Product.normalized_name.asc(),
    "updated": Product.updated_at.desc(),
}


def _escape_like(token: str) -> str:
    return token.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def source_label(origin_ref: str | None) -> str | None:
    if origin_ref is None:
        return None
    return "Demo seed data" if origin_ref == DEMO_SEED_REF else origin_ref


class CatalogService:
    def __init__(self, session: AsyncSession, organization_id: uuid.UUID) -> None:
        self._s = session
        self._org = organization_id

    def filters(self, q: str | None, category: str | None, needs_review: bool | None) -> list[Any]:
        conditions: list[Any] = [Product.organization_id == self._org]
        for token in fold_persian_letters(q or "", joiners=False).split()[:MAX_QUERY_TOKENS]:
            pattern = f"%{_escape_like(token)}%"
            conditions.append(
                or_(
                    *(
                        col.ilike(pattern, escape="\\")
                        for col in (
                            Product.name,
                            Product.product_code,
                            Product.manufacturer,
                            Product.model,
                            Product.description,
                            Product.category,
                        )
                    ),
                    exists().where(
                        ProductAlias.organization_id == Product.organization_id,
                        ProductAlias.product_id == Product.id,
                        ProductAlias.alias.ilike(pattern, escape="\\"),
                    ),
                )
            )
        if category:
            conditions.append(Product.category == category)
        if needs_review is not None:
            conditions.append(Product.needs_review.is_(needs_review))
        return conditions

    async def categories(self) -> list[str]:
        rows = await self._s.execute(
            select(Product.category)
            .where(Product.organization_id == self._org, Product.category.is_not(None))
            .distinct()
            .order_by(Product.category)
        )
        return [str(r[0]) for r in rows.all()]

    async def search(
        self,
        *,
        q: str | None,
        category: str | None,
        needs_review: bool | None,
        sort: str,
        page: int,
        page_size: int,
    ) -> ProductPage:
        page_size = max(1, min(page_size, MAX_PAGE_SIZE))
        page = max(1, page)
        where = self.filters(q, category, needs_review)
        total = (
            await self._s.execute(select(func.count()).select_from(Product).where(*where))
        ).scalar_one()
        rows = (
            await self._s.execute(
                select(Product, SourceDocument.origin_ref)
                .outerjoin(
                    SourceDocument,
                    and_(
                        SourceDocument.organization_id == Product.organization_id,
                        SourceDocument.id == Product.source_document_id,
                    ),
                )
                .where(*where)
                .order_by(SORTS.get(sort, SORTS["name"]), Product.id)
                .limit(page_size)
                .offset((page - 1) * page_size)
            )
        ).all()
        items = await self.summarize([(p, src) for p, src in rows])
        return ProductPage(items=items, total=total, page=page, page_size=page_size)

    async def summarize(self, rows: list[tuple[Product, str | None]]) -> list[ProductListItem]:
        ids = [p.id for p, _ in rows]
        counts: dict[uuid.UUID, int] = {}
        ranges: dict[uuid.UUID, list[CurrencyPriceRange]] = {}
        if ids:
            for pid, n in (
                await self._s.execute(
                    select(SupplierProduct.product_id, func.count())
                    .where(
                        SupplierProduct.organization_id == self._org,
                        SupplierProduct.product_id.in_(ids),
                    )
                    .group_by(SupplierProduct.product_id)
                )
            ).all():
                counts[pid] = n
            for pid, cur, lo, hi, n in (
                await self._s.execute(
                    select(
                        HistoricalQuote.product_id,
                        HistoricalQuote.currency,
                        func.min(HistoricalQuote.unit_price),
                        func.max(HistoricalQuote.unit_price),
                        func.count(),
                    )
                    .where(
                        HistoricalQuote.organization_id == self._org,
                        HistoricalQuote.product_id.in_(ids),
                    )
                    .group_by(HistoricalQuote.product_id, HistoricalQuote.currency)
                    .order_by(HistoricalQuote.currency)
                )
            ).all():
                ranges.setdefault(pid, []).append(
                    CurrencyPriceRange(currency=cur, lowest=lo, highest=hi, quotes=n)
                )
        return [
            ProductListItem(
                id=p.id,
                name=p.name,
                description=p.description,
                product_code=p.product_code,
                manufacturer=p.manufacturer,
                model=p.model,
                category=p.category,
                unit_of_measure=p.unit_of_measure,
                needs_review=p.needs_review,
                review_codes=[r.get("code", "") for r in p.review_reasons],
                is_demo=p.is_demo,
                source_name=source_label(src),
                updated_at=p.updated_at,
                supplier_count=counts.get(p.id, 0),
                price_ranges=ranges.get(p.id, []),
            )
            for p, src in rows
        ]

    async def detail(self, product_id: uuid.UUID) -> ProductDetail:
        row = (
            await self._s.execute(
                select(Product, SourceDocument.origin_ref)
                .outerjoin(
                    SourceDocument,
                    and_(
                        SourceDocument.organization_id == Product.organization_id,
                        SourceDocument.id == Product.source_document_id,
                    ),
                )
                .where(Product.organization_id == self._org, Product.id == product_id)
            )
        ).first()
        if row is None:
            raise AppError(ErrorCode.NOT_FOUND, "Product not found.")
        product, src = row
        [item] = await self.summarize([(product, src)])
        aliases = (
            await self._s.execute(
                select(ProductAlias.alias)
                .where(
                    ProductAlias.organization_id == self._org,
                    ProductAlias.product_id == product_id,
                )
                .order_by(ProductAlias.alias)
            )
        ).scalars()
        suppliers = (
            await self._s.execute(
                select(Supplier)
                .join(
                    SupplierProduct,
                    and_(
                        SupplierProduct.organization_id == Supplier.organization_id,
                        SupplierProduct.supplier_id == Supplier.id,
                    ),
                )
                .where(
                    SupplierProduct.organization_id == self._org,
                    SupplierProduct.product_id == product_id,
                )
                .order_by(Supplier.name)
            )
        ).scalars()
        quote_rows = (
            await self._s.execute(
                select(HistoricalQuote, Supplier, SourceDocument.origin_ref)
                .join(
                    Supplier,
                    and_(
                        Supplier.organization_id == HistoricalQuote.organization_id,
                        Supplier.id == HistoricalQuote.supplier_id,
                    ),
                )
                .outerjoin(
                    SourceDocument,
                    and_(
                        SourceDocument.organization_id == HistoricalQuote.organization_id,
                        SourceDocument.id == HistoricalQuote.source_document_id,
                    ),
                )
                .where(
                    HistoricalQuote.organization_id == self._org,
                    HistoricalQuote.product_id == product_id,
                )
                .order_by(HistoricalQuote.quoted_on.desc().nulls_last(), HistoricalQuote.id)
            )
        ).all()
        reasons: list[ReviewReasonOut] = []
        for r in product.review_reasons:
            cand_ids = [uuid.UUID(c) for c in r.get("candidate_product_ids", [])]
            names: list[str] = []
            if cand_ids:
                names = list(
                    (
                        await self._s.execute(
                            select(Product.name).where(
                                Product.organization_id == self._org, Product.id.in_(cand_ids)
                            )
                        )
                    ).scalars()
                )
            reasons.append(ReviewReasonOut(code=r.get("code", ""), candidate_products=names))
        return ProductDetail(
            product=item,
            aliases=list(aliases),
            suppliers=[
                SupplierLinkOut(
                    supplier_id=s.id,
                    name=s.name,
                    status=s.status.value,
                    country_code=s.country_code,
                    is_demo=s.is_demo,
                )
                for s in suppliers
            ],
            quotes=[
                QuoteOut(
                    id=q.id,
                    supplier_id=s.id,
                    supplier_name=s.name,
                    supplier_status=s.status.value,
                    unit_price=q.unit_price,
                    currency=q.currency,
                    quantity=q.quantity,
                    unit_of_measure=q.unit_of_measure,
                    moq=q.moq,
                    lead_time_days=q.lead_time_days,
                    quoted_on=q.quoted_on,
                    source_name=source_label(sn),
                    is_demo=q.is_demo,
                )
                for q, s, sn in quote_rows
            ],
            review_reasons=reasons,
            provenance=product.provenance,
        )
