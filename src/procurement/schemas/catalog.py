import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import StringConstraints

from procurement.models.enums import (
    CandidateStatus,
    DocumentStatus,
    ExtractionRunStatus,
    InquiryStatus,
    SourcingRunStatus,
    SupplierStatus,
    ValidationOutcome,
)
from procurement.schemas.common import (
    CurrencyCode,
    InputModel,
    Money,
    NonBlank,
    OutputModel,
    Quantity,
    TimestampedOutput,
)

# The commercial vocabulary a buyer records. Kept as plain literals (not a DB enum) so it evolves
# with a migration, and mirrored by a CHECK constraint on ``suppliers``.
CREDIT_RATINGS: tuple[str, ...] = ("A+", "A", "B", "C")
INCOTERMS: tuple[str, ...] = ("EXW", "FOB", "CIF", "DPU")
CreditRating = Literal["A+", "A", "B", "C"]
Incoterms = Literal["EXW", "FOB", "CIF", "DPU"]
PaymentTermsText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
]


class SupplierCreate(InputModel):
    """No ``status``: new suppliers are always PENDING_REVIEW; approval is a separate workflow.

    Standing and terms are optional and recorded by the buyer - nothing here can be set from a
    search result or a model suggestion.
    """

    name: NonBlank
    email: str | None = None
    country_code: str | None = None
    tax_id: str | None = None
    is_trusted: bool = False
    credit_rating: CreditRating | None = None
    payment_terms: PaymentTermsText | None = None
    incoterms: Incoterms | None = None


class SupplierRead(TimestampedOutput):
    name: str
    normalized_name: str
    status: SupplierStatus
    is_trusted: bool = False
    credit_rating: str | None = None
    payment_terms: str | None = None
    incoterms: str | None = None


class InquiryCreate(InputModel):
    reference: NonBlank
    title: str | None = None


class InquiryRead(TimestampedOutput):
    reference: str
    title: str | None
    status: InquiryStatus


class LineItemCreate(InputModel):
    line_number: int
    description: NonBlank
    quantity: Quantity
    unit: str | None = None
    target_unit_price: Money | None = None
    currency: CurrencyCode | None = None
    needed_by: date | None = None


class LineItemRead(TimestampedOutput):
    inquiry_id: uuid.UUID
    source_document_id: uuid.UUID | None
    line_number: int
    description: str
    quantity: Decimal
    unit: str | None
    target_unit_price: Decimal | None
    currency: str | None
    needed_by: date | None
    raw_fields: dict[str, Any]
    evidence: dict[str, Any]


class SourceDocumentRead(TimestampedOutput):
    origin_ref: str
    media_type: str
    sha256: str
    size_bytes: int
    status: DocumentStatus
    parser_name: str | None
    parser_version: str | None
    processing_errors: list[Any]


class ExtractionRunRead(OutputModel):
    source_document_id: uuid.UUID
    status: ExtractionRunStatus
    extractor_name: str
    extractor_version: str
    model_provider: str | None
    model_name: str | None
    prompt_version: str | None
    schema_version: str
    validation_outcome: ValidationOutcome
    validation_errors: list[Any]
    started_at: datetime | None
    finished_at: datetime | None


class SourcingRunRead(OutputModel):
    inquiry_id: uuid.UUID
    status: SourcingRunStatus
    created_at: datetime


class SourcingCandidateRead(OutputModel):
    sourcing_run_id: uuid.UUID
    supplier_id: uuid.UUID | None
    name: str
    source_url: str | None
    status: CandidateStatus
