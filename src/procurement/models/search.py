"""Persistent search cache, parsed observations, and availability evidence."""

import uuid
from datetime import datetime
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
    enum_type,
    uuid_pk,
)
from procurement.models.catalog import CURRENCY_FORMAT
from procurement.models.enums import AvailabilityStatus, SearchKind, SearchStatus


def _org() -> Mapped[uuid.UUID]:
    return mapped_column(ForeignKey("organizations.id", ondelete="RESTRICT"))


class SearchCache(Base):
    """One execution of a search. Executions are kept as history; the newest fresh one is reused."""

    __tablename__ = "search_caches"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org()
    cache_key: Mapped[str] = mapped_column(String(64))  # sha256 of normalized inputs
    kind: Mapped[SearchKind] = mapped_column(enum_type(SearchKind, "search_kind"))
    query: Mapped[str] = mapped_column(Text)
    normalized_query: Mapped[str] = mapped_column(Text)
    parameters: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    provider: Mapped[str] = mapped_column(String(50))
    is_demo: Mapped[bool] = mapped_column(default=False, server_default="false")
    # Confidential: visible to the member who ran it and to the executive level
    # (``confidential.read_all``) only. Enforced wherever cache rows are read back.
    is_private: Mapped[bool] = mapped_column(default=False, server_default="false")
    status: Mapped[SearchStatus] = mapped_column(enum_type(SearchStatus, "search_status"))
    retrieved_at: Mapped[datetime]
    refresh_after: Mapped[datetime]
    source_urls: Mapped[list[Any]] = mapped_column(JSONB, default=list, server_default="[]")
    errors: Mapped[list[Any]] = mapped_column(JSONB, default=list, server_default="[]")
    schema_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    forced_refresh: Mapped[bool] = mapped_column(default=False, server_default="false")
    requested_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    created_at: Mapped[datetime] = created_at_col()

    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        Index("ix_search_caches_org_key", "organization_id", "cache_key", "retrieved_at"),
        Index("ix_search_caches_org_created", "organization_id", "created_at"),
    )


class SearchCacheResult(Base):
    __tablename__ = "search_cache_results"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org()
    search_cache_id: Mapped[uuid.UUID]
    supplier_name: Mapped[str | None] = mapped_column(String(300))
    source_url: Mapped[str] = mapped_column(String(2048))
    title: Mapped[str | None] = mapped_column(String(500))
    snippet: Mapped[str | None] = mapped_column(Text)
    reported_price: Mapped[Decimal | None] = mapped_column(Numeric(MONEY_PRECISION, MONEY_SCALE))
    currency: Mapped[str | None] = mapped_column(String(3))
    moq: Mapped[Decimal | None] = mapped_column(Numeric(MONEY_PRECISION, QUANTITY_SCALE))
    lead_time_days: Mapped[int | None] = mapped_column(Integer)
    observed_at: Mapped[datetime]
    raw: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "search_cache_id"],
            ["search_caches.organization_id", "search_caches.id"],
            ondelete="CASCADE",
        ),
        UniqueConstraint("organization_id", "id"),
        CheckConstraint(f"currency IS NULL OR currency {CURRENCY_FORMAT}", name="currency_format"),
        CheckConstraint(
            "reported_price IS NULL OR currency IS NOT NULL", name="price_requires_currency"
        ),
        Index("ix_search_cache_results_org_cache", "organization_id", "search_cache_id"),
    )


class AvailabilityCheck(Base):
    """An availability observation for a product at a source. Never inferred from a listing."""

    __tablename__ = "availability_checks"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org()
    search_cache_id: Mapped[uuid.UUID | None]
    product_id: Mapped[uuid.UUID | None]
    supplier_name: Mapped[str | None] = mapped_column(String(300))
    source_url: Mapped[str | None] = mapped_column(String(2048))
    status: Mapped[AvailabilityStatus] = mapped_column(
        enum_type(AvailabilityStatus, "availability_status")
    )
    evidence: Mapped[str | None] = mapped_column(Text)
    checked_at: Mapped[datetime]
    valid_until: Mapped[datetime | None]
    is_demo: Mapped[bool] = mapped_column(default=False, server_default="false")
    created_at: Mapped[datetime] = created_at_col()

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "search_cache_id"],
            ["search_caches.organization_id", "search_caches.id"],
        ),
        ForeignKeyConstraint(
            ["organization_id", "product_id"], ["products.organization_id", "products.id"]
        ),
        Index("ix_availability_checks_org_product", "organization_id", "product_id", "checked_at"),
    )
