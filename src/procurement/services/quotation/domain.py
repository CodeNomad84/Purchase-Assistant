"""Deterministic quotation rules. Pure functions: no I/O, no clock, no AI.

Both manual entry and file import build their revision through ``build_revision`` so a row that
previews as valid is valid for persistence and vice versa.

Totals: a line total is quantity x unit price rounded half-even to the money scale (4 places); the
quotation total is the exact sum of rounded line totals. A supplied total that differs is rejected,
never "corrected". No currency conversion and no defaulting of any commercial field happens here.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any, Final

from procurement.repositories.commercial import payload_digest
from procurement.schemas.quotation import PAYLOAD_SCHEMA, QuotationContent

MONEY_QUANTUM: Final = Decimal("0.0001")
FUTURE_DATE_TOLERANCE: Final = timedelta(days=1)  # timezone slack for "dated today"


class QuotationRuleError(ValueError):
    def __init__(self, code: str, message: str, field: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.field = field


@dataclass(frozen=True)
class InquiryLineRef:
    line_number: int
    quantity: Decimal
    unit: str | None


@dataclass(frozen=True)
class RevisionDraft:
    currency: str
    total_amount: Decimal
    lead_time_days: int | None
    quoted_on: date | None
    valid_until: date | None
    payload: dict[str, Any]

    def fingerprint(self) -> str:
        """Identity of the commercial content only (provenance and revision reason excluded), so
        re-importing the same quotation is recognised as unchanged."""
        lines = [
            [
                ln["line_number"],
                _canonical(ln["quantity"]),
                (ln.get("unit") or "").casefold(),
                _canonical(ln["unit_price"]),
                _canonical(ln["line_total"]),
            ]
            for ln in self.payload.get("lines") or []
        ]
        return payload_digest(
            {
                "currency": self.currency,
                "total": _canonical(self.total_amount),
                "lead": self.lead_time_days,
                "quoted_on": self.quoted_on,
                "valid_until": self.valid_until,
                "payment_terms": self.payload.get("payment_terms"),
                "lines": lines,
            }
        )


def _canonical(value: Decimal | str) -> str:
    """'100', '100.0' and '100.000000' are the same quantity."""
    return format(Decimal(value).normalize(), "f")


def line_total(quantity: Decimal, unit_price: Decimal) -> Decimal:
    return (quantity * unit_price).quantize(MONEY_QUANTUM, ROUND_HALF_EVEN)


def build_revision(
    content: QuotationContent,
    inquiry_lines: Sequence[InquiryLineRef],
    *,
    today: date,
    source: dict[str, Any],
    revision_reason: str | None = None,
) -> RevisionDraft:
    known = {line.line_number for line in inquiry_lines}
    unknown = sorted({ln.line_number for ln in content.lines} - known)
    if unknown:
        raise QuotationRuleError(
            "UNKNOWN_LINE",
            f"line(s) {', '.join(map(str, unknown))} do not exist on this request",
            "lines",
        )
    if content.quoted_on and content.quoted_on > today + FUTURE_DATE_TOLERANCE:
        raise QuotationRuleError("QUOTE_DATE_IN_FUTURE", "quoted_on is in the future", "quoted_on")

    payload_lines: list[dict[str, str | int | None]] = []
    computed = Decimal(0)
    for ln in sorted(content.lines, key=lambda x: x.line_number):
        total = line_total(ln.quantity, ln.unit_price)
        computed += total
        payload_lines.append(
            {
                "line_number": ln.line_number,
                "quantity": str(ln.quantity),
                "unit": ln.unit,
                "unit_price": str(ln.unit_price),
                "line_total": str(total),
            }
        )

    if content.lines:
        if content.total_amount is not None and content.total_amount != computed:
            raise QuotationRuleError(
                "TOTAL_MISMATCH",
                f"total {content.total_amount} does not equal the sum of the lines {computed}",
                "total_amount",
            )
        total_amount = computed
    else:
        assert content.total_amount is not None  # guaranteed by QuotationContent
        total_amount = content.total_amount

    payload: dict[str, Any] = {"schema": PAYLOAD_SCHEMA, "source": source}
    if payload_lines:
        payload["lines"] = payload_lines
    if content.payment_terms is not None:
        payload["payment_terms"] = content.payment_terms
    if revision_reason is not None:
        payload["revision_reason"] = revision_reason
    return RevisionDraft(
        currency=content.currency,
        total_amount=total_amount,
        lead_time_days=content.lead_time_days,
        quoted_on=content.quoted_on,
        valid_until=content.valid_until,
        payload=payload,
    )


def missing_lines(
    quoted_numbers: Sequence[int], inquiry_lines: Sequence[InquiryLineRef]
) -> list[int]:
    covered = set(quoted_numbers)
    return sorted(ln.line_number for ln in inquiry_lines if ln.line_number not in covered)
