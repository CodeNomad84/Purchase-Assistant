import uuid
from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CurrencyPriceRange(_Out):
    """Observed historical prices in ONE currency (display only; no conversion)."""

    currency: str
    lowest: Decimal
    highest: Decimal
    quotes: int


class ProductListItem(_Out):
    id: uuid.UUID
    name: str
    description: str | None
    product_code: str | None
    manufacturer: str | None
    model: str | None
    category: str | None
    unit_of_measure: str | None
    needs_review: bool
    review_codes: list[str]
    is_demo: bool
    source_name: str | None
    updated_at: datetime
    supplier_count: int
    price_ranges: list[CurrencyPriceRange]


class ProductPage(_Out):
    items: list[ProductListItem]
    total: int
    page: int
    page_size: int


class QuoteOut(_Out):
    id: uuid.UUID
    supplier_id: uuid.UUID
    supplier_name: str
    supplier_status: str
    unit_price: Decimal
    currency: str
    quantity: Decimal | None
    unit_of_measure: str | None
    moq: Decimal | None
    lead_time_days: int | None
    quoted_on: date | None
    source_name: str | None
    is_demo: bool


class SupplierLinkOut(_Out):
    supplier_id: uuid.UUID
    name: str
    status: str
    country_code: str | None
    is_demo: bool


class ReviewReasonOut(_Out):
    code: str
    candidate_products: list[str]


class ProductDetail(_Out):
    product: ProductListItem
    aliases: list[str]
    suppliers: list[SupplierLinkOut]
    quotes: list[QuoteOut]
    review_reasons: list[ReviewReasonOut]
    provenance: dict[str, object] | None
