"""Import jobs (preview/confirm) and inquiry review decisions."""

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
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from procurement.db.base import Base, created_at_col, enum_type, updated_at_col, uuid_pk
from procurement.models.enums import ImportJobStatus, ReviewDecision


def _org() -> Mapped[uuid.UUID]:
    return mapped_column(ForeignKey("organizations.id", ondelete="RESTRICT"))


class ImportJob(Base):
    """A user-initiated import: parsed and validated into ``preview``, committed on confirm."""

    __tablename__ = "import_jobs"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org()
    source_document_id: Mapped[uuid.UUID]
    status: Mapped[ImportJobStatus] = mapped_column(
        enum_type(ImportJobStatus, "import_job_status"), default=ImportJobStatus.PREVIEW
    )
    target: Mapped[str] = mapped_column(String(32))  # products | quotes | inquiry
    column_mapping: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    preview: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    summary: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    confirmed_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "source_document_id"],
            ["source_documents.organization_id", "source_documents.id"],
        ),
        UniqueConstraint("organization_id", "id"),
        Index("ix_import_jobs_org_created", "organization_id", "created_at"),
    )


class InquiryApproval(Base):
    """Immutable (DB trigger) review decision, bound to the exact inquiry version it covered."""

    __tablename__ = "inquiry_approvals"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org()
    inquiry_id: Mapped[uuid.UUID]
    inquiry_version: Mapped[int] = mapped_column(Integer)
    decision: Mapped[ReviewDecision] = mapped_column(enum_type(ReviewDecision, "review_decision"))
    rationale: Mapped[str | None] = mapped_column(Text)
    actor_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    reviewed_payload: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    payload_sha256: Mapped[str] = mapped_column(String(64))
    is_demo: Mapped[bool] = mapped_column(default=False, server_default="false")
    decided_at: Mapped[datetime] = created_at_col()

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "inquiry_id"], ["inquiries.organization_id", "inquiries.id"]
        ),
        CheckConstraint(
            "decision = 'approved' OR length(trim(coalesce(rationale, ''))) > 0",
            name="rationale_required_unless_approved",
        ),
        CheckConstraint("payload_sha256 ~ '^[0-9a-f]{64}$'", name="payload_sha256_format"),
        Index("ix_inquiry_approvals_org_inquiry", "organization_id", "inquiry_id", "decided_at"),
    )
