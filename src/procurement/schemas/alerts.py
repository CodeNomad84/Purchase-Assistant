"""Follow-up and expiry alerts: read-only, derived from stored dates only.

An alert is never a prediction. It names a stored row (a request, a quotation, an approval) and the
stored date that makes it worth attention, so a user can click through and check the source.
"""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

AlertKind = Literal[
    "rfq_no_quotes",
    "rfq_due_soon",
    "supplier_quote_expiring",
    "supplier_quote_expired",
    "approval_aging",
    "request_needs_review",
    "customer_quote_expiring",
    "customer_quote_expired",
]
AlertSeverity = Literal["critical", "warning", "info"]
AlertEntity = Literal["inquiry", "quote", "approval", "sales_request", "customer_quote"]


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AlertItem(_Out):
    """One actionable row. ``message`` is English (it is also what the assistant may read)."""

    id: str  # stable for React keys and for citing: "{kind}:{entity_id}"
    kind: AlertKind
    severity: AlertSeverity
    entity_type: AlertEntity
    entity_id: uuid.UUID
    href: str  # the page where the user can act
    reference: str
    counterparty: str | None  # supplier or customer name, when the row has one
    due_on: date | None  # the stored date the alert is about (None for ageing-only alerts)
    days_remaining: int | None
    age_days: int | None
    amount: Decimal | None  # stored total of the quotation, never a recomputation
    currency: str | None
    message: str


class AlertCounts(_Out):
    critical: int
    warning: int
    info: int


class AlertsOut(_Out):
    generated_at: datetime
    within_days: int
    total: int
    counts: AlertCounts
    items: list[AlertItem] = Field(max_length=200)
