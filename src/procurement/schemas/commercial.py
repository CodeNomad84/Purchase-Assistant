import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pydantic import Field, model_validator

from procurement.models.enums import ApprovalDecision, PurchaseOrderStatus, QuoteStatus
from procurement.schemas.common import (
    CurrencyCode,
    InputModel,
    Money,
    NonBlank,
    OutputModel,
    TimestampedOutput,
)


class QuoteRevisionCreate(InputModel):
    """A new revision never edits an earlier one; ``revision_number`` is assigned by the server."""

    currency: CurrencyCode
    total_amount: Money
    lead_time_days: int | None = None
    quoted_on: date | None = None
    valid_until: date | None = None
    source_document_id: uuid.UUID | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


class QuoteCreate(InputModel):
    inquiry_id: uuid.UUID
    supplier_id: uuid.UUID
    quotation_reference: str | None = None
    first_revision: QuoteRevisionCreate


class QuoteRead(TimestampedOutput):
    inquiry_id: uuid.UUID
    supplier_id: uuid.UUID
    quotation_reference: str | None
    status: QuoteStatus


class QuoteRevisionRead(TimestampedOutput):
    quote_id: uuid.UUID
    revision_number: int
    currency: str
    total_amount: Decimal
    lead_time_days: int | None
    quoted_on: date | None
    valid_until: date | None
    payload: dict[str, Any]


class ApprovalCreate(InputModel):
    """Exactly one subject revision. The actor, organization and frozen payload are server-set."""

    quote_revision_id: uuid.UUID | None = None
    purchase_order_revision_id: uuid.UUID | None = None
    decision: ApprovalDecision
    rationale: NonBlank

    @model_validator(mode="after")
    def _exactly_one_subject(self) -> "ApprovalCreate":
        if (self.quote_revision_id is None) == (self.purchase_order_revision_id is None):
            raise ValueError("exactly one of quote_revision_id / purchase_order_revision_id")
        return self


class ApprovalRead(OutputModel):
    quote_revision_id: uuid.UUID | None
    purchase_order_revision_id: uuid.UUID | None
    decision: ApprovalDecision
    rationale: str
    actor_user_id: uuid.UUID
    payload_sha256: str
    decided_at: datetime


class PurchaseOrderRevisionCreate(InputModel):
    currency: CurrencyCode
    total_amount: Money
    source_quote_revision_id: uuid.UUID | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


class PurchaseOrderCreate(InputModel):
    po_number: NonBlank
    supplier_id: uuid.UUID
    inquiry_id: uuid.UUID | None = None
    first_revision: PurchaseOrderRevisionCreate


class PurchaseOrderRead(TimestampedOutput):
    po_number: str
    supplier_id: uuid.UUID
    inquiry_id: uuid.UUID | None
    status: PurchaseOrderStatus


class PurchaseOrderRevisionRead(TimestampedOutput):
    purchase_order_id: uuid.UUID
    revision_number: int
    currency: str
    total_amount: Decimal
    source_quote_revision_id: uuid.UUID | None
    payload: dict[str, Any]
