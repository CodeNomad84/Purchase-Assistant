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
    Base,
    created_at_col,
    enum_type,
    updated_at_col,
    uuid_pk,
)
from procurement.models.catalog import CURRENCY_FORMAT
from procurement.models.enums import ApprovalDecision, PurchaseOrderStatus, QuoteStatus


def _org() -> Mapped[uuid.UUID]:
    return mapped_column(ForeignKey("organizations.id", ondelete="RESTRICT"))


class Quote(Base):
    """A supplier's quotation for an inquiry. Commercial content lives in immutable revisions."""

    __tablename__ = "quotes"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org()
    inquiry_id: Mapped[uuid.UUID]
    supplier_id: Mapped[uuid.UUID]
    status: Mapped[QuoteStatus] = mapped_column(
        enum_type(QuoteStatus, "quote_status"), default=QuoteStatus.RECEIVED
    )
    # The supplier's own quotation number. Set once at creation and never edited; NULL only for
    # rows that predate quotation management.
    quotation_reference: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "inquiry_id"], ["inquiries.organization_id", "inquiries.id"]
        ),
        ForeignKeyConstraint(
            ["organization_id", "supplier_id"], ["suppliers.organization_id", "suppliers.id"]
        ),
        UniqueConstraint("organization_id", "id"),
        UniqueConstraint("organization_id", "inquiry_id", "supplier_id"),
        Index("ix_quotes_org_supplier", "organization_id", "supplier_id"),
        Index(
            "uq_quotes_org_supplier_reference",
            "organization_id",
            "supplier_id",
            text("lower(quotation_reference)"),
            unique=True,
            postgresql_where=text("quotation_reference IS NOT NULL"),
        ),
        CheckConstraint(
            "quotation_reference IS NULL OR length(trim(quotation_reference)) > 0",
            name="quotation_reference_not_blank",
        ),
    )


class QuoteRevision(Base):
    """Immutable (DB trigger) snapshot of a quote; new terms create a new revision."""

    __tablename__ = "quote_revisions"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org()
    quote_id: Mapped[uuid.UUID]
    revision_number: Mapped[int] = mapped_column(Integer)
    source_document_id: Mapped[uuid.UUID | None]
    currency: Mapped[str] = mapped_column(String(3))
    total_amount: Mapped[Decimal] = mapped_column(Numeric(MONEY_PRECISION, MONEY_SCALE))
    lead_time_days: Mapped[int | None] = mapped_column(Integer)
    quoted_on: Mapped[date | None]  # the date printed on the supplier's quotation
    valid_until: Mapped[date | None]
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    created_at: Mapped[datetime] = created_at_col()

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "quote_id"],
            ["quotes.organization_id", "quotes.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["organization_id", "source_document_id"],
            ["source_documents.organization_id", "source_documents.id"],
        ),
        UniqueConstraint("organization_id", "id"),
        UniqueConstraint("organization_id", "quote_id", "revision_number"),
        CheckConstraint("revision_number >= 1", name="revision_positive"),
        CheckConstraint("total_amount >= 0", name="total_non_negative"),
        CheckConstraint(
            "lead_time_days IS NULL OR lead_time_days >= 0", name="lead_time_non_negative"
        ),
        CheckConstraint(f"currency {CURRENCY_FORMAT}", name="currency_format"),
        CheckConstraint(
            "quoted_on IS NULL OR valid_until IS NULL OR valid_until >= quoted_on",
            name="validity_not_before_quote_date",
        ),
    )


class PurchaseOrder(Base):
    __tablename__ = "purchase_orders"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org()
    po_number: Mapped[str] = mapped_column(String(64))
    supplier_id: Mapped[uuid.UUID]
    inquiry_id: Mapped[uuid.UUID | None]
    status: Mapped[PurchaseOrderStatus] = mapped_column(
        enum_type(PurchaseOrderStatus, "purchase_order_status"), default=PurchaseOrderStatus.DRAFT
    )
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "supplier_id"], ["suppliers.organization_id", "suppliers.id"]
        ),
        ForeignKeyConstraint(
            ["organization_id", "inquiry_id"], ["inquiries.organization_id", "inquiries.id"]
        ),
        UniqueConstraint("organization_id", "id"),
        UniqueConstraint("organization_id", "po_number"),
        Index("ix_purchase_orders_org_supplier", "organization_id", "supplier_id"),
    )


class PurchaseOrderRevision(Base):
    __tablename__ = "purchase_order_revisions"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org()
    purchase_order_id: Mapped[uuid.UUID]
    revision_number: Mapped[int] = mapped_column(Integer)
    source_quote_revision_id: Mapped[uuid.UUID | None]
    currency: Mapped[str] = mapped_column(String(3))
    total_amount: Mapped[Decimal] = mapped_column(Numeric(MONEY_PRECISION, MONEY_SCALE))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    created_at: Mapped[datetime] = created_at_col()

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "purchase_order_id"],
            ["purchase_orders.organization_id", "purchase_orders.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["organization_id", "source_quote_revision_id"],
            ["quote_revisions.organization_id", "quote_revisions.id"],
        ),
        UniqueConstraint("organization_id", "id"),
        UniqueConstraint("organization_id", "purchase_order_id", "revision_number"),
        CheckConstraint("revision_number >= 1", name="revision_positive"),
        CheckConstraint("total_amount >= 0", name="total_non_negative"),
        CheckConstraint(f"currency {CURRENCY_FORMAT}", name="currency_format"),
    )


class Approval(Base):
    """Immutable (DB trigger) decision on one exact revision, with the approved payload frozen."""

    __tablename__ = "approvals"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org()
    quote_revision_id: Mapped[uuid.UUID | None]
    purchase_order_revision_id: Mapped[uuid.UUID | None]
    decision: Mapped[ApprovalDecision] = mapped_column(
        enum_type(ApprovalDecision, "approval_decision")
    )
    rationale: Mapped[str] = mapped_column(Text)
    actor_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    approved_payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    payload_sha256: Mapped[str] = mapped_column(String(64))
    decided_at: Mapped[datetime] = created_at_col()

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "quote_revision_id"],
            ["quote_revisions.organization_id", "quote_revisions.id"],
        ),
        ForeignKeyConstraint(
            ["organization_id", "purchase_order_revision_id"],
            ["purchase_order_revisions.organization_id", "purchase_order_revisions.id"],
        ),
        UniqueConstraint("organization_id", "id"),
        CheckConstraint(
            "(quote_revision_id IS NOT NULL)::int "
            "+ (purchase_order_revision_id IS NOT NULL)::int = 1",
            name="exactly_one_subject",
        ),
        CheckConstraint("length(trim(rationale)) > 0", name="rationale_not_blank"),
        CheckConstraint("payload_sha256 ~ '^[0-9a-f]{64}$'", name="payload_sha256_format"),
        Index("ix_approvals_org_quote_revision", "organization_id", "quote_revision_id"),
        Index("ix_approvals_org_po_revision", "organization_id", "purchase_order_revision_id"),
    )
