"""Quotation payloads. Money and quantities are Decimal; JSON carries them as strings.

``QuotationContent`` is the single commercial shape shared by manual entry, revisions and file
import, so every path is validated by the same rules (see services/quotation/domain.py).
"""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from procurement.models.enums import QuoteStatus, SupplierStatus
from procurement.schemas.common import CurrencyCode, InputModel, Money, Quantity

MAX_LINES = 500
MAX_LEAD_TIME_DAYS = 3650
MAX_PAYMENT_TERMS = 500
PAYLOAD_SCHEMA = "quotation.v1"

Reference = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
UnitText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32)]
PaymentTerms = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_PAYMENT_TERMS)
]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class QuotationLineIn(InputModel):
    """What the supplier quoted for one RFQ line. Nothing is defaulted from the RFQ."""

    line_number: int = Field(ge=1)
    quantity: Quantity
    unit: UnitText | None = None
    unit_price: Money


class QuotationContent(InputModel):
    currency: CurrencyCode
    quoted_on: date | None = None
    valid_until: date | None = None
    lead_time_days: int | None = Field(default=None, ge=0, le=MAX_LEAD_TIME_DAYS)
    payment_terms: PaymentTerms | None = None
    lines: list[QuotationLineIn] = Field(default_factory=list, max_length=MAX_LINES)
    # Optional when lines are given (then it must equal their sum); required otherwise.
    total_amount: Money | None = None

    @model_validator(mode="after")
    def _shape(self) -> "QuotationContent":
        numbers = [line.line_number for line in self.lines]
        if len(set(numbers)) != len(numbers):
            raise ValueError("duplicate line_number in quotation lines")
        if not self.lines and self.total_amount is None:
            raise ValueError("a quotation needs either lines or an explicit total_amount")
        if self.quoted_on and self.valid_until and self.valid_until < self.quoted_on:
            raise ValueError("valid_until cannot be before quoted_on")
        return self


class QuotationCreate(QuotationContent):
    inquiry_id: uuid.UUID
    supplier_id: uuid.UUID
    quotation_reference: Reference


class QuotationRevise(QuotationContent):
    """A change to terms. ``expected_revision`` is the revision the editor was looking at."""

    expected_revision: int = Field(ge=1)
    reason: Reason


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class QuotationLineOut(_Out):
    line_number: int
    description: str
    requested_quantity: Decimal
    requested_unit: str | None
    quantity: Decimal
    unit: str | None
    unit_price: Decimal
    line_total: Decimal
    quantity_differs: bool
    unit_differs: bool


class QuotationRevisionOut(_Out):
    id: uuid.UUID
    revision_number: int
    currency: str
    total_amount: Decimal
    lead_time_days: int | None
    quoted_on: date | None
    valid_until: date | None
    payment_terms: str | None
    lines: list[QuotationLineOut] | None  # None = total-only quotation
    lines_missing: list[int]  # RFQ line numbers not covered (only for itemized quotations)
    is_expired: bool
    revision_reason: str | None
    source_kind: str  # manual | import | unknown
    source_document_id: uuid.UUID | None
    created_at: datetime


class QuotationListItem(_Out):
    id: uuid.UUID
    inquiry_id: uuid.UUID
    inquiry_reference: str
    supplier_id: uuid.UUID
    supplier_name: str
    supplier_status: SupplierStatus
    quotation_reference: str | None
    status: QuoteStatus
    revision_count: int
    currency: str
    total_amount: Decimal
    valid_until: date | None
    is_expired: bool
    updated_at: datetime


class QuotationOut(_Out):
    id: uuid.UUID
    inquiry_id: uuid.UUID
    inquiry_reference: str
    supplier_id: uuid.UUID
    supplier_name: str
    supplier_status: SupplierStatus
    quotation_reference: str | None
    status: QuoteStatus
    revisions: list[QuotationRevisionOut]  # oldest first; the last one is current
    warnings: list[str] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class QuotationInquiryLine(_Out):
    line_number: int
    description: str
    quantity: Decimal
    unit: str | None


class QuotationInquiryOption(_Out):
    id: uuid.UUID
    reference: str
    title: str | None
    status: str
    lines: list[QuotationInquiryLine]


class QuotationSupplierOption(_Out):
    id: uuid.UUID
    name: str
    status: SupplierStatus
    eligible: bool


class QuotationOptions(_Out):
    inquiries: list[QuotationInquiryOption]
    suppliers: list[QuotationSupplierOption]
