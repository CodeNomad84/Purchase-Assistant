"""Deterministic commercial math for customer quotations.

Totals are always recomputed from lines here - never trusted from the client - and stored at the
schema's money scale. Payload lines keep JSON-native strings so they round-trip through JSONB.
"""

from collections.abc import Sequence
from decimal import ROUND_HALF_UP, Decimal

from procurement.schemas.sales import CustomerQuoteRevisionCreate, QuoteLineIn

MONEY_QUANTUM = Decimal("0.0001")


def line_total(quantity: Decimal, unit_price: Decimal) -> Decimal:
    return (quantity * unit_price).quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP)


def compute_lines(lines: Sequence[QuoteLineIn]) -> tuple[list[dict[str, str]], Decimal]:
    rows: list[dict[str, str]] = []
    total = Decimal("0")
    for number, ln in enumerate(lines, start=1):
        ln_total = line_total(ln.quantity, ln.unit_price)
        total += ln_total
        rows.append(
            {
                "line_number": str(number),
                "description": ln.description,
                "quantity": str(ln.quantity),
                "unit": ln.unit,
                "unit_price": str(ln.unit_price),
                "line_total": str(ln_total),
            }
        )
    return rows, total.quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP)


def revision_payload(data: CustomerQuoteRevisionCreate) -> tuple[dict[str, object], Decimal]:
    lines, total = compute_lines(data.lines)
    payload: dict[str, object] = {"lines": lines}
    if data.terms:
        payload["terms"] = data.terms
    if data.notes:
        payload["notes"] = data.notes
    return payload, total
