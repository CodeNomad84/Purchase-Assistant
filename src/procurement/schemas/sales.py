"""Customer-facing sales payloads.

Quantities and money are Decimal; JSON carries them as strings.
"""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from procurement.core.clock import utcnow
from procurement.models.enums import CustomerQuoteStatus, SalesRequestOrigin, SalesRequestStatus
from procurement.schemas.common import CurrencyCode, InputModel, Money, Quantity
from procurement.schemas.imports import IssueOut

MAX_LINES = 200
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
LongText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)]
LineDescription = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)
]
Unit = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32)]
Reference = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
ContactName = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]
Email = Annotated[str, StringConstraints(strip_whitespace=True, max_length=320)]
Phone = Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)]
CountryCode = Annotated[str, StringConstraints(pattern=r"^[A-Z]{2}$")]


def _blank_is_none(value: str | None) -> str | None:
    return value or None


class CustomerCreate(InputModel):
    name: Name
    contact_name: ContactName | None = None
    email: Email | None = None
    phone: Phone | None = None
    country_code: CountryCode | None = None
    currency: CurrencyCode | None = None
    notes: LongText | None = None

    _blank_contact = field_validator("contact_name")(_blank_is_none)
    _blank_email = field_validator("email")(_blank_is_none)
    _blank_phone = field_validator("phone")(_blank_is_none)
    _blank_notes = field_validator("notes")(_blank_is_none)


class CustomerUpdate(InputModel):
    contact_name: ContactName | None = None
    email: Email | None = None
    phone: Phone | None = None
    country_code: CountryCode | None = None
    currency: CurrencyCode | None = None
    notes: LongText | None = None

    _blank_contact = field_validator("contact_name")(_blank_is_none)
    _blank_email = field_validator("email")(_blank_is_none)
    _blank_phone = field_validator("phone")(_blank_is_none)
    _blank_notes = field_validator("notes")(_blank_is_none)


class SalesRequestCreate(InputModel):
    customer_id: uuid.UUID
    reference: Reference | None = None  # generated (SR-<year>-<n>) when omitted
    title: Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)] | None = None
    description: LongText | None = None
    origin: SalesRequestOrigin = SalesRequestOrigin.MANUAL
    currency: CurrencyCode | None = None
    is_private: bool = False  # confidential: creator + executive level only

    _blank_title = field_validator("title")(_blank_is_none)
    _blank_description = field_validator("description")(_blank_is_none)


class SalesRequestUpdate(InputModel):
    title: Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)] | None = None
    description: LongText | None = None
    currency: CurrencyCode | None = None
    is_private: bool | None = None  # None keeps the current confidentiality
    expected_version: int = Field(ge=1)

    _blank_title = field_validator("title")(_blank_is_none)
    _blank_description = field_validator("description")(_blank_is_none)


class SalesRequestTransition(InputModel):
    expected_version: int = Field(ge=1)
    reason: Reason | None = None

    _blank_reason = field_validator("reason")(_blank_is_none)


class QuoteLineIn(InputModel):
    description: LineDescription
    quantity: Quantity
    unit: Unit
    unit_price: Money


class CustomerQuoteRevisionCreate(InputModel):
    currency: CurrencyCode
    valid_until: date
    quoted_on: date | None = None
    lines: list[QuoteLineIn] = Field(min_length=1, max_length=MAX_LINES)
    terms: LongText | None = None
    notes: LongText | None = None

    _blank_terms = field_validator("terms")(_blank_is_none)
    _blank_notes = field_validator("notes")(_blank_is_none)

    @model_validator(mode="after")
    def _validity_window(self) -> "CustomerQuoteRevisionCreate":
        # New commercial terms must still be usable. A revision with a validity date in the past
        # could never be sent, so it is rejected here; the service additionally refuses to mark a
        # quotation READY (or record that it was sent) once its latest revision has expired.
        if self.quoted_on is not None and self.valid_until < self.quoted_on:
            raise ValueError("valid_until cannot be before quoted_on")
        if self.valid_until < utcnow().date():
            raise ValueError("valid_until cannot be in the past")
        return self


class CustomerQuoteCreate(InputModel):
    sales_request_id: uuid.UUID
    reference: Reference | None = None  # set once, never edited
    first_revision: CustomerQuoteRevisionCreate


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CustomerOut(_Out):
    id: uuid.UUID
    organization_id: uuid.UUID
    name: str
    contact_name: str | None
    email: str | None
    phone: str | None
    country_code: str | None
    currency: str | None
    notes: str | None
    is_demo: bool
    created_at: datetime
    updated_at: datetime


class CustomerListItem(_Out):
    id: uuid.UUID
    name: str
    contact_name: str | None
    email: str | None
    country_code: str | None
    currency: str | None
    created_at: datetime


class CustomerPage(_Out):
    items: list[CustomerListItem]
    total: int


class CustomerQuoteLink(_Out):
    id: uuid.UUID
    reference: str | None
    status: CustomerQuoteStatus
    currency: str
    total_amount: Decimal
    revision_count: int


class SalesRequestListItem(_Out):
    id: uuid.UUID
    reference: str
    title: str | None
    customer_name: str
    status: SalesRequestStatus
    origin: SalesRequestOrigin
    is_private: bool
    created_at: datetime
    updated_at: datetime


class SalesRequestPage(_Out):
    items: list[SalesRequestListItem]
    total: int


class SalesRequestOut(_Out):
    id: uuid.UUID
    customer_id: uuid.UUID
    customer_name: str
    reference: str
    title: str | None
    description: str | None
    origin: SalesRequestOrigin
    status: SalesRequestStatus
    version: int
    currency: str | None
    is_private: bool
    quotes: list[CustomerQuoteLink]
    can_edit: bool
    allowed_actions: list[str]
    created_at: datetime
    updated_at: datetime


class QuoteLineOut(_Out):
    line_number: int
    description: str
    quantity: Decimal
    unit: str | None
    unit_price: Decimal
    line_total: Decimal


class CustomerQuoteRevisionOut(_Out):
    revision_number: int
    currency: str
    total_amount: Decimal
    quoted_on: date | None
    valid_until: date | None
    lines: list[QuoteLineOut]
    terms: str | None
    notes: str | None
    created_at: datetime


class CustomerQuoteOut(_Out):
    id: uuid.UUID
    sales_request_id: uuid.UUID
    reference: str | None
    status: CustomerQuoteStatus
    version: int
    revisions: list[CustomerQuoteRevisionOut]
    created_at: datetime
    updated_at: datetime


class RequestItemCandidateOut(_Out):
    """A discovered supplier for one requested line. The observation stays in the search cache."""

    result_id: uuid.UUID
    rank: int
    supplier_name: str | None
    source_url: str
    title: str | None
    reported_price: Decimal | None
    currency: str | None
    observed_at: datetime


class RequestItemOut(_Out):
    id: uuid.UUID
    line_number: int
    name: str
    product_code: str | None
    manufacturer: str | None
    model: str | None
    quantity: Decimal | None
    unit: str | None
    # NULL searched_at means "not searched yet"; it never means "no suppliers were found".
    searched_at: datetime | None
    search_error: str | None
    candidates: list[RequestItemCandidateOut]


class RequestItemsOut(_Out):
    request_id: uuid.UUID
    source_document_id: uuid.UUID | None
    duplicate: bool  # the identical file had already produced these lines
    items: list[RequestItemOut]
    issues: list[IssueOut]  # rows that could not be read; nothing was invented for them


class RequestItemsSearchOut(_Out):
    request_id: uuid.UUID
    queued: int  # line items handed to the background supplier search
