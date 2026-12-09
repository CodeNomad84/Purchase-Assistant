"""Customer-facing sales: customers, sales requests and the quotations we send to customers.

Mirrors the buy-side (``inquiries`` / ``quotes`` / ``quote_revisions``): a customer is an identity,
a sales request is the customer's ask, and a customer quotation carries its commercial content in
immutable revisions. Nothing here sends anything: sending is a manual, audited action.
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
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from procurement.db.base import (
    MONEY_PRECISION,
    MONEY_SCALE,
    QUANTITY_SCALE,
    Base,
    created_at_col,
    enum_type,
    updated_at_col,
    uuid_pk,
)
from procurement.models.catalog import CURRENCY_FORMAT
from procurement.models.enums import (
    CustomerQuoteStatus,
    SalesRequestOrigin,
    SalesRequestStatus,
)


def _org() -> Mapped[uuid.UUID]:
    return mapped_column(ForeignKey("organizations.id", ondelete="RESTRICT"))


class Customer(Base):
    __tablename__ = "customers"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org()
    name: Mapped[str] = mapped_column(String(300))
    normalized_name: Mapped[str] = mapped_column(String(300))
    contact_name: Mapped[str | None] = mapped_column(String(200))
    email: Mapped[str | None] = mapped_column(String(320))
    phone: Mapped[str | None] = mapped_column(String(64))
    country_code: Mapped[str | None] = mapped_column(String(2))
    # Presentation hint only: never used to infer a quote's currency.
    currency: Mapped[str | None] = mapped_column(String(3))
    notes: Mapped[str | None] = mapped_column(Text)
    is_demo: Mapped[bool] = mapped_column(default=False, server_default="false")
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()

    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        Index("ix_customers_org_normalized_name", "organization_id", "normalized_name"),
        Index("ix_customers_org_email", "organization_id", "email"),
        CheckConstraint("length(trim(name)) > 0", name="name_not_blank"),
        CheckConstraint("country_code IS NULL OR country_code ~ '^[A-Z]{2}$'", name="country_code"),
        CheckConstraint(f"currency IS NULL OR currency {CURRENCY_FORMAT}", name="currency_format"),
    )


class SalesRequest(Base):
    __tablename__ = "sales_requests"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org()
    customer_id: Mapped[uuid.UUID]
    reference: Mapped[str] = mapped_column(String(100))
    title: Mapped[str | None] = mapped_column(String(300))
    description: Mapped[str | None] = mapped_column(Text)
    origin: Mapped[SalesRequestOrigin] = mapped_column(
        enum_type(SalesRequestOrigin, "sales_request_origin"), default=SalesRequestOrigin.MANUAL
    )
    status: Mapped[SalesRequestStatus] = mapped_column(
        enum_type(SalesRequestStatus, "sales_request_status"), default=SalesRequestStatus.DRAFT
    )
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    currency: Mapped[str | None] = mapped_column(String(3))
    # Confidential: visible to the member who created it and to the executive level
    # (``confidential.read_all``) only. Never a substitute for an authorization check.
    is_private: Mapped[bool] = mapped_column(default=False, server_default="false")
    is_demo: Mapped[bool] = mapped_column(default=False, server_default="false")
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "customer_id"], ["customers.organization_id", "customers.id"]
        ),
        UniqueConstraint("organization_id", "id"),
        UniqueConstraint("organization_id", "reference"),
        CheckConstraint("length(trim(reference)) > 0", name="reference_not_blank"),
        CheckConstraint(f"currency IS NULL OR currency {CURRENCY_FORMAT}", name="currency_format"),
        CheckConstraint("version >= 1", name="version_positive"),
        Index("ix_sales_requests_org_customer", "organization_id", "customer_id"),
    )


class CustomerQuote(Base):
    __tablename__ = "customer_quotes"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org()
    sales_request_id: Mapped[uuid.UUID]
    status: Mapped[CustomerQuoteStatus] = mapped_column(
        enum_type(CustomerQuoteStatus, "customer_quote_status"), default=CustomerQuoteStatus.DRAFT
    )
    # Our own quotation number; set once at creation and never edited.
    reference: Mapped[str | None] = mapped_column(String(100))
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "sales_request_id"],
            ["sales_requests.organization_id", "sales_requests.id"],
        ),
        UniqueConstraint("organization_id", "id"),
        CheckConstraint(
            "reference IS NULL OR length(trim(reference)) > 0", name="reference_not_blank"
        ),
        CheckConstraint("version >= 1", name="version_positive"),
        Index(
            "uq_customer_quotes_org_request_reference",
            "organization_id",
            "sales_request_id",
            text("lower(reference)"),
            unique=True,
            postgresql_where=text("reference IS NOT NULL"),
        ),
        Index("ix_customer_quotes_org_sales_request", "organization_id", "sales_request_id"),
    )


class CustomerQuoteRevision(Base):
    """Immutable (DB trigger) snapshot of a customer quotation; new terms create a new revision."""

    __tablename__ = "customer_quote_revisions"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org()
    customer_quote_id: Mapped[uuid.UUID]
    revision_number: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(3))
    total_amount: Mapped[Decimal] = mapped_column(Numeric(MONEY_PRECISION, MONEY_SCALE))
    quoted_on: Mapped[date | None]
    valid_until: Mapped[date | None]
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    created_at: Mapped[datetime] = created_at_col()

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "customer_quote_id"],
            ["customer_quotes.organization_id", "customer_quotes.id"],
            ondelete="RESTRICT",
        ),
        UniqueConstraint("organization_id", "id"),
        UniqueConstraint("organization_id", "customer_quote_id", "revision_number"),
        CheckConstraint("revision_number >= 1", name="revision_positive"),
        CheckConstraint("total_amount >= 0", name="total_non_negative"),
        CheckConstraint(f"currency {CURRENCY_FORMAT}", name="currency_format"),
        CheckConstraint(
            "valid_until IS NULL OR quoted_on IS NULL OR valid_until >= quoted_on",
            name="validity_order",
        ),
        Index("ix_customer_quote_revisions_org_quote", "organization_id", "customer_quote_id"),
    )


class SalesRequestItem(Base):
    """One line of the customer's ask, extracted from an uploaded request document.

    Extraction is deterministic (the same CSV/XLSX parsers as supplier imports) and never infers a
    quantity, unit or price that is not present in the file.
    """

    __tablename__ = "sales_request_items"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org()
    sales_request_id: Mapped[uuid.UUID]
    source_document_id: Mapped[uuid.UUID | None]
    line_number: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(300))
    normalized_name: Mapped[str] = mapped_column(String(300))
    product_code: Mapped[str | None] = mapped_column(String(100))
    manufacturer: Mapped[str | None] = mapped_column(String(200))
    model: Mapped[str | None] = mapped_column(String(200))
    quantity: Mapped[Decimal | None] = mapped_column(Numeric(MONEY_PRECISION, QUANTITY_SCALE))
    unit: Mapped[str | None] = mapped_column(String(32))
    # Outcome of the supplier search this line triggered: the stored (immutable) search run, when
    # it completed, and the error code when it did not. A NULL ``searched_at`` means "not searched
    # yet"; it never means "no suppliers exist".
    search_cache_id: Mapped[uuid.UUID | None]
    searched_at: Mapped[datetime | None]
    search_error: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = created_at_col()

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "sales_request_id"],
            ["sales_requests.organization_id", "sales_requests.id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "search_cache_id"],
            ["search_caches.organization_id", "search_caches.id"],
        ),
        ForeignKeyConstraint(
            ["organization_id", "source_document_id"],
            ["source_documents.organization_id", "source_documents.id"],
        ),
        UniqueConstraint("organization_id", "id"),
        UniqueConstraint("organization_id", "sales_request_id", "line_number"),
        CheckConstraint("length(trim(name)) > 0", name="name_not_blank"),
        CheckConstraint("line_number >= 1", name="line_number_positive"),
        CheckConstraint("quantity IS NULL OR quantity > 0", name="quantity_positive"),
        Index("ix_sales_request_items_org_request", "organization_id", "sales_request_id"),
    )


class SalesRequestItemCandidate(Base):
    """A discovered supplier candidate linked to one requested line.

    The observation itself lives in the immutable search cache; this row only records which stored
    result was linked to which requested line, so nothing is copied or re-computed here.
    """

    __tablename__ = "sales_request_item_candidates"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org()
    sales_request_item_id: Mapped[uuid.UUID]
    search_cache_id: Mapped[uuid.UUID]
    search_cache_result_id: Mapped[uuid.UUID]
    rank: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    created_at: Mapped[datetime] = created_at_col()

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "sales_request_item_id"],
            ["sales_request_items.organization_id", "sales_request_items.id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "search_cache_id"],
            ["search_caches.organization_id", "search_caches.id"],
        ),
        ForeignKeyConstraint(
            ["organization_id", "search_cache_result_id"],
            ["search_cache_results.organization_id", "search_cache_results.id"],
            ondelete="CASCADE",
        ),
        UniqueConstraint("organization_id", "id"),
        UniqueConstraint("organization_id", "sales_request_item_id", "search_cache_result_id"),
        CheckConstraint("rank >= 1", name="rank_positive"),
        Index(
            "ix_sales_request_item_candidates_org_item",
            "organization_id",
            "sales_request_item_id",
        ),
    )
