"""Comparison and review/approval workflow tables.

A comparison pins specific, immutable quote revisions and carries the evaluation criteria and the
buyer's recommendation. A recommendation is NOT a purchasing decision: only a completed approval
request is. Approval decisions are append-only (database trigger) and each is bound to the SHA-256
of the exact payload the approver saw.
"""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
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

from procurement.db.base import Base, created_at_col, enum_type, updated_at_col, uuid_pk
from procurement.models.enums import (
    ApprovalRequestStatus,
    ApprovalStepStatus,
    ComparisonStatus,
    StepDecision,
)

WEIGHT = Numeric(6, 2)


def _org() -> Mapped[uuid.UUID]:
    return mapped_column(ForeignKey("organizations.id", ondelete="RESTRICT"))


class Comparison(Base):
    __tablename__ = "comparisons"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org()
    inquiry_id: Mapped[uuid.UUID]
    title: Mapped[str | None] = mapped_column(String(300))
    status: Mapped[ComparisonStatus] = mapped_column(
        enum_type(ComparisonStatus, "comparison_status"), default=ComparisonStatus.DRAFT
    )
    # Bumped by every change that can alter the outcome or the recommendation. Approval requests
    # bind to a version; a newer version supersedes pending requests but never edits history.
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    price_weight: Mapped[Decimal] = mapped_column(WEIGHT)
    lead_time_weight: Mapped[Decimal] = mapped_column(WEIGHT)
    recommended_quote_id: Mapped[uuid.UUID | None]
    recommended_quote_revision_id: Mapped[uuid.UUID | None]
    recommendation_rationale: Mapped[str | None] = mapped_column(Text)
    recommended_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    recommended_at: Mapped[datetime | None]
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "inquiry_id"], ["inquiries.organization_id", "inquiries.id"]
        ),
        ForeignKeyConstraint(
            ["organization_id", "recommended_quote_id"], ["quotes.organization_id", "quotes.id"]
        ),
        ForeignKeyConstraint(
            ["organization_id", "recommended_quote_revision_id"],
            ["quote_revisions.organization_id", "quote_revisions.id"],
        ),
        UniqueConstraint("organization_id", "id"),
        CheckConstraint("price_weight + lead_time_weight = 100", name="weights_sum_100"),
        CheckConstraint("price_weight >= 0 AND lead_time_weight >= 0", name="weights_non_negative"),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint(
            "(recommended_quote_id IS NULL) = (recommended_quote_revision_id IS NULL) "
            "AND (recommended_quote_id IS NULL) = (recommendation_rationale IS NULL) "
            "AND (recommended_quote_id IS NULL) = (recommended_by_user_id IS NULL) "
            "AND (recommended_quote_id IS NULL) = (recommended_at IS NULL)",
            name="recommendation_all_or_nothing",
        ),
        CheckConstraint(
            "recommendation_rationale IS NULL OR length(trim(recommendation_rationale)) > 0",
            name="rationale_not_blank",
        ),
        Index("ix_comparisons_org_inquiry", "organization_id", "inquiry_id"),
    )


class ComparisonEntry(Base):
    """One quotation pinned (by immutable revision) into a comparison."""

    __tablename__ = "comparison_entries"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org()
    comparison_id: Mapped[uuid.UUID]
    quote_id: Mapped[uuid.UUID]
    quote_revision_id: Mapped[uuid.UUID]

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "comparison_id"],
            ["comparisons.organization_id", "comparisons.id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "quote_id"], ["quotes.organization_id", "quotes.id"]
        ),
        ForeignKeyConstraint(
            ["organization_id", "quote_revision_id"],
            ["quote_revisions.organization_id", "quote_revisions.id"],
        ),
        UniqueConstraint("organization_id", "comparison_id", "quote_id"),
    )


class ApprovalPolicy(Base):
    """The organization's review route. ``steps`` is validated by ``schemas.approval.PolicyStep``:
    stages run in order, steps sharing a stage run in parallel, each step names a role (and an
    optional department) and how many distinct approvals it needs. Not a workflow engine."""

    __tablename__ = "approval_policies"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org()
    name: Mapped[str] = mapped_column(String(200))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    block_self_approval: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true")
    )
    steps: Mapped[list[Any]] = mapped_column(JSONB)
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    updated_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()

    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        Index(
            "uq_approval_policies_one_active",
            "organization_id",
            unique=True,
            postgresql_where=text("is_active"),
        ),
    )


class ApprovalRequest(Base):
    __tablename__ = "approval_requests"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org()
    comparison_id: Mapped[uuid.UUID]
    comparison_version: Mapped[int] = mapped_column(Integer)
    status: Mapped[ApprovalRequestStatus] = mapped_column(
        enum_type(ApprovalRequestStatus, "approval_request_status"),
        default=ApprovalRequestStatus.PENDING,
    )
    # Exactly what reviewers were shown (comparison result + recommendation), frozen at submission.
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    payload_sha256: Mapped[str] = mapped_column(String(64))
    policy_version: Mapped[int] = mapped_column(Integer)
    block_self_approval: Mapped[bool] = mapped_column(Boolean)
    requested_by_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    note: Mapped[str | None] = mapped_column(Text)
    idempotency_key: Mapped[str | None] = mapped_column(String(100))
    completed_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "comparison_id"],
            ["comparisons.organization_id", "comparisons.id"],
        ),
        UniqueConstraint("organization_id", "id"),
        CheckConstraint("payload_sha256 ~ '^[0-9a-f]{64}$'", name="payload_sha256_format"),
        # At most one open request per comparison: a repeated submission cannot create a second.
        Index(
            "uq_approval_requests_one_pending",
            "organization_id",
            "comparison_id",
            unique=True,
            postgresql_where=text("status = 'pending'"),
        ),
        Index(
            "uq_approval_requests_idempotency",
            "organization_id",
            "idempotency_key",
            unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL"),
        ),
        Index("ix_approval_requests_org_status", "organization_id", "status"),
    )


class ApprovalStep(Base):
    __tablename__ = "approval_steps"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org()
    request_id: Mapped[uuid.UUID]
    position: Mapped[int] = mapped_column(Integer)
    stage: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(200))
    role_id: Mapped[uuid.UUID]
    department: Mapped[str | None] = mapped_column(String(200))
    required_approvals: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    status: Mapped[ApprovalStepStatus] = mapped_column(
        enum_type(ApprovalStepStatus, "approval_step_status"),
        default=ApprovalStepStatus.WAITING,
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "request_id"],
            ["approval_requests.organization_id", "approval_requests.id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(["organization_id", "role_id"], ["roles.organization_id", "roles.id"]),
        UniqueConstraint("organization_id", "id"),
        UniqueConstraint("organization_id", "request_id", "position"),
        CheckConstraint("required_approvals >= 1", name="required_positive"),
        CheckConstraint("stage >= 1", name="stage_positive"),
    )


class ApprovalStepDecision(Base):
    """Immutable (DB trigger). One decision per reviewer per step."""

    __tablename__ = "approval_step_decisions"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org()
    request_id: Mapped[uuid.UUID]
    step_id: Mapped[uuid.UUID]
    actor_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    decision: Mapped[StepDecision] = mapped_column(enum_type(StepDecision, "step_decision"))
    comment: Mapped[str | None] = mapped_column(Text)
    # The exact payload version the reviewer decided on.
    payload_sha256: Mapped[str] = mapped_column(String(64))
    decided_at: Mapped[datetime] = created_at_col()

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "request_id"],
            ["approval_requests.organization_id", "approval_requests.id"],
        ),
        ForeignKeyConstraint(
            ["organization_id", "step_id"],
            ["approval_steps.organization_id", "approval_steps.id"],
        ),
        UniqueConstraint("organization_id", "step_id", "actor_user_id"),
        CheckConstraint(
            "decision = 'approved' OR length(trim(coalesce(comment, ''))) > 0",
            name="comment_required_unless_approved",
        ),
        CheckConstraint("payload_sha256 ~ '^[0-9a-f]{64}$'", name="payload_sha256_format"),
        Index(
            "ix_approval_step_decisions_org_request", "organization_id", "request_id", "decided_at"
        ),
    )
