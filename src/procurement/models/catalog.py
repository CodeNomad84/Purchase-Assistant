import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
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
    updated_at_col,
    uuid_pk,
)
from procurement.models.enums import (
    CandidateStatus,
    DocumentStatus,
    ExtractionRunStatus,
    InquiryReviewStatus,
    InquiryStatus,
    SourcingRunStatus,
    SupplierStatus,
    ValidationOutcome,
)

CURRENCY_FORMAT = "~ '^[A-Z]{3}$'"


def _org() -> Mapped[uuid.UUID]:
    return mapped_column(ForeignKey("organizations.id", ondelete="RESTRICT"))


class Supplier(Base):
    __tablename__ = "suppliers"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org()
    name: Mapped[str] = mapped_column(String(300))
    normalized_name: Mapped[str] = mapped_column(String(300))
    status: Mapped[SupplierStatus] = mapped_column(
        enum_type(SupplierStatus, "supplier_status"), default=SupplierStatus.PENDING_REVIEW
    )
    email: Mapped[str | None] = mapped_column(String(320))
    country_code: Mapped[str | None] = mapped_column(String(2))
    tax_id: Mapped[str | None] = mapped_column(String(64))
    # Standing this organization recorded. Never inferred from a search result or a model: an AI
    # suggestion cannot mark a supplier trusted, and an unknown rating stays NULL.
    is_trusted: Mapped[bool] = mapped_column(default=False, server_default="false")
    credit_rating: Mapped[str | None] = mapped_column(String(2))
    payment_terms: Mapped[str | None] = mapped_column(String(200))
    incoterms: Mapped[str | None] = mapped_column(String(3))
    is_demo: Mapped[bool] = mapped_column(default=False, server_default="false")
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()

    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        Index("ix_suppliers_org_normalized_name", "organization_id", "normalized_name"),
        Index(
            "uq_suppliers_org_tax_id",
            "organization_id",
            "tax_id",
            unique=True,
            postgresql_where="tax_id IS NOT NULL",
        ),
        CheckConstraint("country_code IS NULL OR country_code ~ '^[A-Z]{2}$'", name="country_code"),
        CheckConstraint(
            "credit_rating IS NULL OR credit_rating IN ('A+', 'A', 'B', 'C')", name="credit_rating"
        ),
        CheckConstraint(
            "incoterms IS NULL OR incoterms IN ('EXW', 'FOB', 'CIF', 'DPU')", name="incoterms"
        ),
    )


class Inquiry(Base):
    __tablename__ = "inquiries"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org()
    reference: Mapped[str] = mapped_column(String(100))
    title: Mapped[str | None] = mapped_column(String(300))
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[InquiryStatus] = mapped_column(
        enum_type(InquiryStatus, "inquiry_status"), default=InquiryStatus.DRAFT
    )
    review_status: Mapped[InquiryReviewStatus] = mapped_column(
        enum_type(InquiryReviewStatus, "inquiry_review_status"),
        default=InquiryReviewStatus.NOT_READY,
        server_default=InquiryReviewStatus.NOT_READY.value,
    )
    # Bumped on every change to the commercial content under review; approvals bind to it.
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    is_demo: Mapped[bool] = mapped_column(default=False, server_default="false")
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()

    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        UniqueConstraint("organization_id", "reference"),
        CheckConstraint("length(trim(reference)) > 0", name="reference_not_blank"),
    )


class SourceDocument(Base):
    """A registered input file. ``sha256`` is unique per organization (duplicate-file guard)."""

    __tablename__ = "source_documents"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org()
    inquiry_id: Mapped[uuid.UUID | None]
    origin_ref: Mapped[str] = mapped_column(String(1024))  # stable source path / identifier
    storage_uri: Mapped[str | None] = mapped_column(String(1024))  # object-store key, if stored
    media_type: Mapped[str] = mapped_column(String(100))
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[DocumentStatus] = mapped_column(
        enum_type(DocumentStatus, "document_status"), default=DocumentStatus.REGISTERED
    )
    parser_name: Mapped[str | None] = mapped_column(String(100))
    parser_version: Mapped[str | None] = mapped_column(String(50))
    processing_errors: Mapped[list[Any]] = mapped_column(JSONB, default=list, server_default="[]")
    is_demo: Mapped[bool] = mapped_column(default=False, server_default="false")
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "inquiry_id"], ["inquiries.organization_id", "inquiries.id"]
        ),
        UniqueConstraint("organization_id", "id"),
        UniqueConstraint("organization_id", "sha256"),
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256_format"),
        CheckConstraint("size_bytes >= 0", name="size_non_negative"),
        Index("ix_source_documents_org_inquiry", "organization_id", "inquiry_id"),
    )


class LineItem(Base):
    """Normalized line item. ``raw_fields`` keeps the source observation; ``evidence`` its span."""

    __tablename__ = "line_items"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org()
    inquiry_id: Mapped[uuid.UUID]
    source_document_id: Mapped[uuid.UUID | None]
    line_number: Mapped[int] = mapped_column(Integer)
    product_id: Mapped[uuid.UUID | None]
    description: Mapped[str] = mapped_column(Text)
    specification: Mapped[str | None] = mapped_column(Text)  # required technical specification
    quantity: Mapped[Decimal] = mapped_column(Numeric(MONEY_PRECISION, QUANTITY_SCALE))
    unit: Mapped[str | None] = mapped_column(String(32))
    target_unit_price: Mapped[Decimal | None] = mapped_column(Numeric(MONEY_PRECISION, MONEY_SCALE))
    currency: Mapped[str | None] = mapped_column(String(3))
    needed_by: Mapped[date | None]
    raw_fields: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "inquiry_id"],
            ["inquiries.organization_id", "inquiries.id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "source_document_id"],
            ["source_documents.organization_id", "source_documents.id"],
        ),
        ForeignKeyConstraint(
            ["organization_id", "product_id"], ["products.organization_id", "products.id"]
        ),
        UniqueConstraint("organization_id", "id"),
        UniqueConstraint("organization_id", "inquiry_id", "line_number"),
        CheckConstraint("quantity > 0", name="quantity_positive"),
        CheckConstraint("line_number > 0", name="line_number_positive"),
        CheckConstraint(
            "target_unit_price IS NULL OR target_unit_price >= 0", name="price_non_negative"
        ),
        CheckConstraint(f"currency IS NULL OR currency {CURRENCY_FORMAT}", name="currency_format"),
        CheckConstraint(
            "target_unit_price IS NULL OR currency IS NOT NULL", name="price_requires_currency"
        ),
        Index("ix_line_items_org_source_document", "organization_id", "source_document_id"),
    )


class ExtractionRun(Base):
    """Provenance of one extraction attempt over a source document."""

    __tablename__ = "extraction_runs"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org()
    source_document_id: Mapped[uuid.UUID]
    status: Mapped[ExtractionRunStatus] = mapped_column(
        enum_type(ExtractionRunStatus, "extraction_run_status"),
        default=ExtractionRunStatus.PENDING,
    )
    extractor_name: Mapped[str] = mapped_column(String(100))
    extractor_version: Mapped[str] = mapped_column(String(50))
    model_provider: Mapped[str | None] = mapped_column(String(100))
    model_name: Mapped[str | None] = mapped_column(String(100))
    prompt_version: Mapped[str | None] = mapped_column(String(50))
    schema_version: Mapped[str] = mapped_column(String(50))
    validation_outcome: Mapped[ValidationOutcome] = mapped_column(
        enum_type(ValidationOutcome, "validation_outcome"), default=ValidationOutcome.NOT_VALIDATED
    )
    validation_errors: Mapped[list[Any]] = mapped_column(JSONB, default=list, server_default="[]")
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = created_at_col()

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "source_document_id"],
            ["source_documents.organization_id", "source_documents.id"],
        ),
        UniqueConstraint("organization_id", "id"),
        Index("ix_extraction_runs_org_source_document", "organization_id", "source_document_id"),
    )


class SourcingRun(Base):
    __tablename__ = "sourcing_runs"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org()
    inquiry_id: Mapped[uuid.UUID]
    status: Mapped[SourcingRunStatus] = mapped_column(
        enum_type(SourcingRunStatus, "sourcing_run_status"), default=SourcingRunStatus.PENDING
    )
    started_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    created_at: Mapped[datetime] = created_at_col()
    finished_at: Mapped[datetime | None]

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "inquiry_id"], ["inquiries.organization_id", "inquiries.id"]
        ),
        UniqueConstraint("organization_id", "id"),
        Index("ix_sourcing_runs_org_inquiry", "organization_id", "inquiry_id"),
    )


class SourcingCandidate(Base):
    """A discovered potential supplier. Discovery never grants approved-supplier status."""

    __tablename__ = "sourcing_candidates"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org()
    sourcing_run_id: Mapped[uuid.UUID]
    supplier_id: Mapped[uuid.UUID | None]
    name: Mapped[str] = mapped_column(String(300))
    source_url: Mapped[str | None] = mapped_column(String(2048))
    status: Mapped[CandidateStatus] = mapped_column(
        enum_type(CandidateStatus, "candidate_status"), default=CandidateStatus.DISCOVERED
    )
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    created_at: Mapped[datetime] = created_at_col()

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "sourcing_run_id"],
            ["sourcing_runs.organization_id", "sourcing_runs.id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "supplier_id"], ["suppliers.organization_id", "suppliers.id"]
        ),
        UniqueConstraint("organization_id", "id"),
        Index("ix_sourcing_candidates_org_run", "organization_id", "sourcing_run_id"),
    )
