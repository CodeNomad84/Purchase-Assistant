"""RFQ (purchase request) payloads. Quantities are Decimal; JSON carries them as strings."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from procurement.models.enums import InquiryStatus
from procurement.schemas.common import InputModel, Quantity

MAX_LINES = 200
Reference = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
LongText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)]
LineDescription = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)
]
Unit = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class RfqLineIn(InputModel):
    """One requested item. Line numbers are assigned by position (1, 2, 3, ...)."""

    description: LineDescription
    specification: LongText | None = None
    quantity: Quantity
    unit: Unit
    needed_by: date | None = None

    @field_validator("specification")
    @classmethod
    def _blank_is_none(cls, value: str | None) -> str | None:
        return value or None


class RfqContent(InputModel):
    title: Title
    description: LongText | None = None
    lines: list[RfqLineIn] = Field(default_factory=list, max_length=MAX_LINES)

    @field_validator("description")
    @classmethod
    def _blank_is_none(cls, value: str | None) -> str | None:
        return value or None


class RfqCreate(RfqContent):
    # Optional: generated (RFQ-<year>-<number>) when omitted.
    reference: Reference | None = None


class RfqUpdate(RfqContent):
    expected_version: int = Field(ge=1)


class RfqTransition(InputModel):
    expected_version: int = Field(ge=1)
    reason: Reason | None = None


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RfqLineOut(_Out):
    line_number: int
    description: str
    specification: str | None
    quantity: Decimal
    unit: str | None
    needed_by: date | None


class RfqListItem(_Out):
    id: uuid.UUID
    reference: str
    title: str | None
    status: InquiryStatus
    requester_name: str | None
    line_count: int
    quote_count: int
    created_at: datetime
    updated_at: datetime


class RfqPage(_Out):
    items: list[RfqListItem]
    total: int


class RfqQuoteLink(_Out):
    id: uuid.UUID
    supplier_name: str
    quotation_reference: str | None
    status: str
    currency: str
    total_amount: Decimal
    revision_count: int


class RfqComparisonLink(_Out):
    id: uuid.UUID
    title: str | None
    status: str
    version: int
    has_recommendation: bool


class RfqApprovalLink(_Out):
    id: uuid.UUID
    comparison_id: uuid.UUID
    status: str
    created_at: datetime


class RfqEvent(_Out):
    action: str
    actor_name: str | None
    from_status: str | None
    to_status: str | None
    trigger: str | None
    reason: str | None
    created_at: datetime


class RfqOut(_Out):
    id: uuid.UUID
    reference: str
    title: str | None
    description: str | None
    status: InquiryStatus
    version: int
    requester_id: uuid.UUID | None
    requester_name: str | None
    lines: list[RfqLineOut]
    quotes: list[RfqQuoteLink]
    comparisons: list[RfqComparisonLink]
    approvals: list[RfqApprovalLink]
    history: list[RfqEvent]
    can_edit: bool  # the caller may edit this draft
    allowed_actions: list[str]  # lifecycle actions the caller may take now (submit/cancel/close)
    created_at: datetime
    updated_at: datetime
