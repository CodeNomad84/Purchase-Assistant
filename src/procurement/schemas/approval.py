"""Review & approval payloads."""

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from procurement.models.enums import StepDecision
from procurement.schemas.common import InputModel

Comment = Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
MAX_STEPS = 10


class PolicyStep(InputModel):
    """Stages run in order; steps with the same ``stage`` run in parallel. A step needs
    ``required_approvals`` distinct reviewers who hold ``role_id`` (and match ``department``)."""

    name: Name
    stage: int = Field(ge=1, le=MAX_STEPS)
    role_id: uuid.UUID
    department: Name | None = None
    required_approvals: int = Field(default=1, ge=1, le=20)


class PolicyIn(InputModel):
    name: Name = "Standard approval route"
    block_self_approval: bool = True
    steps: list[PolicyStep] = Field(min_length=1, max_length=MAX_STEPS)
    # None creates the first policy; otherwise the version being replaced (optimistic concurrency).
    expected_version: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def _stages_are_contiguous(self) -> Self:
        stages = sorted({s.stage for s in self.steps})
        if stages != list(range(1, len(stages) + 1)):
            raise ValueError("stages must be numbered 1, 2, 3 ... without gaps")
        return self


class SubmitForApproval(InputModel):
    comparison_id: uuid.UUID
    expected_version: int = Field(ge=1)  # the comparison version being submitted
    note: Comment | None = None


class DecideStep(InputModel):
    decision: StepDecision
    comment: Comment | None = None
    # SHA-256 of the payload the reviewer was shown; refused if it is not the request's payload.
    payload_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def _comment_required_unless_approved(self) -> Self:
        if self.decision is not StepDecision.APPROVED and not (self.comment or "").strip():
            raise ValueError("a comment is required to reject or request changes")
        return self


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PolicyStepOut(_Out):
    name: str
    stage: int
    role_id: uuid.UUID
    role_name: str
    department: str | None
    required_approvals: int
    eligible_reviewers: int


class ReviewerRole(_Out):
    id: uuid.UUID
    name: str


class PolicyOut(_Out):
    reviewer_roles: list[ReviewerRole]  # roles usable in a route (they carry approval.review)
    configured: bool  # False: the built-in default route is shown (not yet saved)
    name: str
    version: int | None
    block_self_approval: bool
    steps: list[PolicyStepOut]


class DecisionOut(_Out):
    id: uuid.UUID
    actor_user_id: uuid.UUID
    actor_name: str
    decision: StepDecision
    comment: str | None
    payload_sha256: str
    decided_at: datetime


class StepOut(_Out):
    id: uuid.UUID
    stage: int
    name: str
    role_name: str
    department: str | None
    required_approvals: int
    status: str
    approvals: int
    decisions: list[DecisionOut]
    can_decide: bool  # for the requesting user, right now


class HistoryEvent(_Out):
    at: datetime
    kind: Literal["submitted", "decision", "superseded", "completed"]
    actor_name: str | None
    detail: dict[str, Any]


class ApprovalOut(_Out):
    id: uuid.UUID
    comparison_id: uuid.UUID
    comparison_version: int
    comparison_is_current: bool
    inquiry_reference: str
    status: str
    requested_by_user_id: uuid.UUID
    requested_by_name: str
    note: str | None
    payload: dict[str, Any]
    payload_sha256: str
    block_self_approval: bool
    steps: list[StepOut]
    history: list[HistoryEvent]
    created_at: datetime
    completed_at: datetime | None
    # An approved request approves THIS recommendation only. It creates no purchase order.
    creates_purchase_order: bool = False


class ApprovalListItem(_Out):
    id: uuid.UUID
    comparison_id: uuid.UUID
    inquiry_reference: str
    title: str | None
    supplier_name: str | None
    status: str
    requested_by_name: str
    created_at: datetime
    active_steps: list[str]
    can_act: bool
