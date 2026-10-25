"""Product identity, supplier relationships and historical quotations.

A product is an identity; a supplier's offer (``SupplierProduct``), a dated price observation
(``HistoricalQuote``) and a stock check (``AvailabilityCheck``) are separate concepts.
"""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from procurement.db.base import (
    MONEY_PRECISION,
    MONEY_SCALE,
    QUANTITY_SCALE,
    Base,
    created_at_col,
    updated_at_col,
    uuid_pk,
)
from procurement.models.catalog import CURRENCY_FORMAT


def _org() -> Mapped[uuid.UUID]:
    return mapped_column(ForeignKey("organizations.id", ondelete="RESTRICT"))


class Product(Base):
    __tablename__ = "products"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org()
    name: Mapped[str] = mapped_column(String(300))
    normalized_name: Mapped[str] = mapped_column(String(300))
    description: Mapped[str | None] = mapped_column(Text)
    product_code: Mapped[str | None] = mapped_column(String(100))
    manufacturer: Mapped[str | None] = mapped_column(String(200))
    model: Mapped[str | None] = mapped_column(String(200))
    category: Mapped[str | None] = mapped_column(String(100))
    unit_of_measure: Mapped[str | None] = mapped_column(String(32))
    needs_review: Mapped[bool] = mapped_column(default=False, server_default="false")
    review_reasons: Mapped[list[Any]] = mapped_column(JSONB, default=list, server_default="[]")
    source_document_id: Mapped[uuid.UUID | None]
    # Where this record came from: {import_job_id, sheet, row, raw_fields}. Null for seed data.
    provenance: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    is_demo: Mapped[bool] = mapped_column(default=False, server_default="false")
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "source_document_id"],
            ["source_documents.organization_id", "source_documents.id"],
        ),
        UniqueConstraint("organization_id", "id"),
        # Safe identity: the same (manufacturer, code) is the same product; never fuzzy-merged.
        Index(
            "uq_products_org_manufacturer_code",
            "organization_id",
            "manufacturer",
            "product_code",
            unique=True,
            postgresql_where="manufacturer IS NOT NULL AND product_code IS NOT NULL",
        ),
        Index("ix_products_org_normalized_name", "organization_id", "normalized_name"),
        Index("ix_products_org_code", "organization_id", "product_code"),
        CheckConstraint("length(trim(name)) > 0", name="name_not_blank"),
    )


class ProductAlias(Base):
    __tablename__ = "product_aliases"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org()
    product_id: Mapped[uuid.UUID]
    alias: Mapped[str] = mapped_column(String(300))
    normalized_alias: Mapped[str] = mapped_column(String(300))
    source_document_id: Mapped[uuid.UUID | None]
    created_at: Mapped[datetime] = created_at_col()

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "product_id"],
            ["products.organization_id", "products.id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "source_document_id"],
            ["source_documents.organization_id", "source_documents.id"],
        ),
        UniqueConstraint("organization_id", "product_id", "normalized_alias"),
        Index("ix_product_aliases_org_alias", "organization_id", "normalized_alias"),
    )


class SupplierProduct(Base):
    """A supplier is known to offer a product (relationship only; prices live in quotes)."""

    __tablename__ = "supplier_products"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org()
    supplier_id: Mapped[uuid.UUID]
    product_id: Mapped[uuid.UUID]
    supplier_sku: Mapped[str | None] = mapped_column(String(100))
    source_document_id: Mapped[uuid.UUID | None]
    is_demo: Mapped[bool] = mapped_column(default=False, server_default="false")
    created_at: Mapped[datetime] = created_at_col()

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "supplier_id"],
            ["suppliers.organization_id", "suppliers.id"],
        ),
        ForeignKeyConstraint(
            ["organization_id", "product_id"],
            ["products.organization_id", "products.id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "source_document_id"],
            ["source_documents.organization_id", "source_documents.id"],
        ),
        UniqueConstraint("organization_id", "supplier_id", "product_id"),
        Index("ix_supplier_products_org_product", "organization_id", "product_id"),
    )


class HistoricalQuote(Base):
    """One dated price observation from a past quotation. Immutable history, never overwritten."""

    __tablename__ = "historical_quotes"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org()
    product_id: Mapped[uuid.UUID]
    supplier_id: Mapped[uuid.UUID]
    source_document_id: Mapped[uuid.UUID | None]
    quote_reference: Mapped[str | None] = mapped_column(String(100))
    quoted_on: Mapped[date | None]
    unit_price: Mapped[Decimal] = mapped_column(Numeric(MONEY_PRECISION, MONEY_SCALE))
    currency: Mapped[str] = mapped_column(String(3))
    quantity: Mapped[Decimal | None] = mapped_column(Numeric(MONEY_PRECISION, QUANTITY_SCALE))
    unit_of_measure: Mapped[str | None] = mapped_column(String(32))
    moq: Mapped[Decimal | None] = mapped_column(Numeric(MONEY_PRECISION, QUANTITY_SCALE))
    lead_time_days: Mapped[int | None] = mapped_column(Integer)
    shipping_cost: Mapped[Decimal | None] = mapped_column(Numeric(MONEY_PRECISION, MONEY_SCALE))
    incoterm: Mapped[str | None] = mapped_column(String(11))
    raw_fields: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    is_demo: Mapped[bool] = mapped_column(default=False, server_default="false")
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "product_id"], ["products.organization_id", "products.id"]
        ),
        ForeignKeyConstraint(
            ["organization_id", "supplier_id"], ["suppliers.organization_id", "suppliers.id"]
        ),
        ForeignKeyConstraint(
            ["organization_id", "source_document_id"],
            ["source_documents.organization_id", "source_documents.id"],
        ),
        UniqueConstraint("organization_id", "id"),
        CheckConstraint("unit_price >= 0", name="price_non_negative"),
        CheckConstraint(f"currency {CURRENCY_FORMAT}", name="currency_format"),
        CheckConstraint("quantity IS NULL OR quantity > 0", name="quantity_positive"),
        CheckConstraint("moq IS NULL OR moq > 0", name="moq_positive"),
        CheckConstraint("lead_time_days IS NULL OR lead_time_days >= 0", name="lead_time"),
        Index("ix_historical_quotes_org_product", "organization_id", "product_id", "quoted_on"),
        Index("ix_historical_quotes_org_supplier", "organization_id", "supplier_id"),
    )
