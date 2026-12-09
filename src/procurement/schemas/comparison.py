"""Comparison payloads. Money and weights are Decimal; JSON carries them as strings."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from procurement.models.enums import ComparisonStatus, SupplierStatus
from procurement.schemas.common import InputModel

Weight = Annotated[
    Decimal, Field(ge=0, le=100, max_digits=6, decimal_places=2, allow_inf_nan=False)
]
Rationale = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
TitleText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
MAX_QUOTES = 50


class Flag(StrEnum):
    """Machine-readable findings; the UI renders them in the user's language."""

    MISSING_LEAD_TIME = "missing_lead_time"
    LEAD_TIME_NOT_PROVIDED = "lead_time_not_provided"  # informational: weight is 0
    QUOTE_EXPIRED = "quote_expired"
    SUPPLIER_NOT_APPROVED = "supplier_not_approved"
    SUPPLIER_BLOCKED = "supplier_blocked"
    PAYMENT_TERMS_NOT_PROVIDED = "payment_terms_not_provided"
    INCOTERMS_NOT_PROVIDED = "incoterms_not_provided"  # informational: who pays freight is unknown
    SUPERSEDED_REVISION = "superseded_revision"  # a newer revision exists than the one compared
    SINGLE_QUOTE_IN_CURRENCY = "single_quote_in_currency"
    # The quotation itemizes some RFQ lines but not all: its total is not comparable, so it gets
    # no score and cannot be recommended (never silently ranked as if it covered everything).
    PARTIAL_LINE_COVERAGE = "partial_line_coverage"
    QUANTITY_DIFFERS_FROM_REQUEST = "quantity_differs_from_request"  # informational
    UNIT_DIFFERS_FROM_REQUEST = "unit_differs_from_request"  # informational


class Criteria(InputModel):
    """Weighted criteria, in percent. Only criteria the data model carries are offered: total
    price and lead time. Weights must add up to exactly 100; nothing is rescaled silently."""

    price_weight: Weight = Decimal("100")
    lead_time_weight: Weight = Decimal("0")

    @model_validator(mode="after")
    def _sum_to_100(self) -> "Criteria":
        if self.price_weight + self.lead_time_weight != Decimal("100"):
            raise ValueError("criteria weights must add up to exactly 100")
        return self


class CreateComparison(InputModel):
    inquiry_id: uuid.UUID
    title: TitleText | None = None
    criteria: Criteria = Field(default_factory=Criteria)


class UpdateComparison(InputModel):
    expected_version: int = Field(ge=1)
    title: TitleText | None = None
    criteria: Criteria | None = None
    # Re-pin every quote to its CURRENT latest revision. Explicit, so values never drift silently.
    refresh_revisions: bool = False


class Recommend(InputModel):
    expected_version: int = Field(ge=1)
    quote_id: uuid.UUID
    rationale: Rationale


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SourceValues(_Out):
    """Exactly what the supplier quoted (from the immutable quote revision)."""

    currency: str
    total_amount: Decimal
    lead_time_days: int | None
    quoted_on: date | None = None
    valid_until: date | None
    payment_terms: str | None
    # The delivery rule the quotation itself names (EXW/FOB/CIF/DPU), canonicalised; None if it
    # names none. It is never borrowed from the supplier record: that is a separate column.
    incoterms: str | None = None


class SupplierTerms(_Out):
    """What this organization recorded about the supplier when it was onboarded.

    Copied here so the matrix shows vetting next to the numbers; the score never reads it.
    """

    is_trusted: bool = False
    credit_rating: str | None = None
    payment_terms: str | None = None
    incoterms: str | None = None


class LinePrice(_Out):
    line_number: int
    description: str
    quantity: Decimal
    unit: str | None
    unit_price: Decimal | None
    quoted_quantity: Decimal | None = None
    quoted_unit: str | None = None


class EntryResult(_Out):
    quote_id: uuid.UUID
    quote_revision_id: uuid.UUID
    revision_number: int
    supplier_id: uuid.UUID
    supplier_name: str
    supplier_status: SupplierStatus
    quotation_reference: str | None = None
    source: SourceValues
    supplier_terms: SupplierTerms = Field(default_factory=SupplierTerms)
    price_score: Decimal | None
    lead_time_score: Decimal | None
    weighted_score: Decimal | None
    rank: int | None
    complete: bool
    recommendable: bool
    flags: list[Flag]
    lines: list[LinePrice] | None  # None = no validated per-line data for this quotation


class CurrencyGroup(_Out):
    currency: str
    entries: list[EntryResult]
    ranked_count: int


class ComparisonResult(_Out):
    groups: list[CurrencyGroup]
    cross_currency: bool
    incomplete_count: int


class InquiryLine(_Out):
    line_number: int
    description: str
    quantity: Decimal
    unit: str | None


class RecommendationOut(_Out):
    quote_id: uuid.UUID
    quote_revision_id: uuid.UUID
    supplier_name: str
    rationale: str
    recommended_by_user_id: uuid.UUID
    recommended_at: datetime
    # A recommendation is NOT an approved purchasing decision; only an approval request is.
    is_approved_decision: bool = False


class ApprovalSummary(_Out):
    id: uuid.UUID
    status: str
    comparison_version: int
    is_current: bool
    created_at: datetime


class ComparisonOut(_Out):
    id: uuid.UUID
    inquiry_id: uuid.UUID
    inquiry_reference: str
    inquiry_title: str | None
    inquiry_review_status: str
    title: str | None
    status: ComparisonStatus
    version: int
    criteria: Criteria
    lines: list[InquiryLine]
    result: ComparisonResult
    recommendation: RecommendationOut | None
    approvals: list[ApprovalSummary]
    created_by_user_id: uuid.UUID
    created_at: datetime
    updated_at: datetime


class ComparisonListItem(_Out):
    id: uuid.UUID
    inquiry_reference: str
    title: str | None
    status: ComparisonStatus
    version: int
    quote_count: int
    has_recommendation: bool
    updated_at: datetime


class ComparableInquiry(_Out):
    inquiry_id: uuid.UUID
    reference: str
    title: str | None
    review_status: str
    quote_count: int
