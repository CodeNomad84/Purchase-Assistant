import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from procurement.db.base import Base, created_at_col, enum_type, uuid_pk
from procurement.models.enums import LedgerStatus, ReviewStatus


class LegacyImportRecord(Base):
    """Ledger of every legacy source record, imported *or quarantined*.

    ``idempotency_key`` is unique per organization, so re-importing a source never duplicates.
    Raw fields and provenance are preserved verbatim next to the normalized values.
    """

    __tablename__ = "legacy_import_records"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="RESTRICT")
    )
    source_document_id: Mapped[uuid.UUID]
    idempotency_key: Mapped[str] = mapped_column(String(64))
    locator: Mapped[dict[str, Any]] = mapped_column(JSONB)  # sheet/page/table + row
    ordinal: Mapped[int] = mapped_column(Integer)
    raw_fields: Mapped[dict[str, Any]] = mapped_column(JSONB)
    normalized: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    status: Mapped[LedgerStatus] = mapped_column(enum_type(LedgerStatus, "ledger_status"))
    issues: Mapped[list[Any]] = mapped_column(JSONB, default=list, server_default="[]")
    line_item_id: Mapped[uuid.UUID | None]
    created_at: Mapped[datetime] = created_at_col()

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "source_document_id"],
            ["source_documents.organization_id", "source_documents.id"],
        ),
        ForeignKeyConstraint(
            ["organization_id", "line_item_id"], ["line_items.organization_id", "line_items.id"]
        ),
        UniqueConstraint("organization_id", "id"),
        UniqueConstraint("organization_id", "idempotency_key"),
        CheckConstraint("idempotency_key ~ '^[0-9a-f]{64}$'", name="idempotency_key_format"),
        CheckConstraint(
            "(status = 'imported') = (line_item_id IS NOT NULL)", name="imported_has_line_item"
        ),
        Index("ix_legacy_import_records_org_document", "organization_id", "source_document_id"),
        Index("ix_legacy_import_records_org_status", "organization_id", "status"),
    )


class SupplierReviewCandidate(Base):
    """A supplier name seen in legacy data, queued for human review.

    ``suggested_supplier_ids`` are suggestions only; nothing is merged or created automatically.
    """

    __tablename__ = "supplier_review_candidates"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="RESTRICT")
    )
    legacy_import_record_id: Mapped[uuid.UUID]
    raw_name: Mapped[str] = mapped_column(String(300))
    normalized_name: Mapped[str] = mapped_column(String(300))
    suggested_supplier_ids: Mapped[list[Any]] = mapped_column(
        JSONB, default=list, server_default="[]"
    )
    status: Mapped[ReviewStatus] = mapped_column(
        enum_type(ReviewStatus, "review_status"), default=ReviewStatus.PENDING
    )
    created_at: Mapped[datetime] = created_at_col()

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "legacy_import_record_id"],
            ["legacy_import_records.organization_id", "legacy_import_records.id"],
        ),
        UniqueConstraint("organization_id", "normalized_name"),
    )
