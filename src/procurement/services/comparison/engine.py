"""Deterministic comparison of supplier quotations. Pure functions: no I/O, no AI, no clock.

Rules (all enforced here, never by the UI or a model):
* Quotations in different currencies are NEVER compared: each currency is its own group and ranks
  independently. No exchange rate is assumed or applied.
* Scores are min-max normalized within one currency group over the quotations that are complete.
  100 = best offer on that criterion, 0 = worst; if every offer is equal, all score 100.
* Weights are used exactly as configured. A quotation missing a value for a criterion that carries
  weight is INCOMPLETE: it gets no weighted score and no rank, and the remaining weights are NOT
  redistributed.
* Source values are copied from the quote revision unchanged.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError, condecimal

from procurement.models.enums import SupplierStatus
from procurement.schemas.comparison import (
    ComparisonResult,
    Criteria,
    CurrencyGroup,
    EntryResult,
    Flag,
    LinePrice,
    SourceValues,
)

HUNDRED = Decimal(100)
SCORE_QUANTUM = Decimal("0.0001")
MAX_PAYMENT_TERMS = 500


@dataclass(frozen=True)
class QuoteInput:
    quote_id: uuid.UUID
    quote_revision_id: uuid.UUID
    revision_number: int
    has_newer_revision: bool
    supplier_id: uuid.UUID
    supplier_name: str
    supplier_status: SupplierStatus
    currency: str
    total_amount: Decimal
    lead_time_days: int | None
    valid_until: date | None
    payload: dict[str, Any]


@dataclass(frozen=True)
class InquiryLineInput:
    line_number: int
    description: str
    quantity: Decimal
    unit: str | None


class _PayloadLine(BaseModel):
    model_config = ConfigDict(extra="forbid")
    line_number: int
    unit_price: condecimal(ge=0, max_digits=18, decimal_places=4)  # type: ignore[valid-type]


class _PayloadLines(BaseModel):
    model_config = ConfigDict(extra="allow")
    lines: list[_PayloadLine]


def payment_terms(payload: dict[str, Any]) -> str | None:
    """Payment terms exactly as the supplier stated them, or None. Never inferred."""
    value = payload.get("payment_terms")
    if isinstance(value, str) and value.strip() and len(value) <= MAX_PAYMENT_TERMS:
        return value.strip()
    return None


def line_prices(
    payload: dict[str, Any], inquiry_lines: Sequence[InquiryLineInput]
) -> list[LinePrice] | None:
    """Per-line unit prices ONLY when the payload validates strictly against the inquiry lines
    (known, unique line numbers). Anything else yields None: no partial or guessed detail."""
    if "lines" not in payload:
        return None
    try:
        parsed = _PayloadLines.model_validate(payload)
    except ValidationError:
        return None
    by_number = {line.line_number: line for line in inquiry_lines}
    numbers = [p.line_number for p in parsed.lines]
    if len(set(numbers)) != len(numbers) or not set(numbers) <= set(by_number):
        return None
    priced = {p.line_number: Decimal(p.unit_price) for p in parsed.lines}
    return [
        LinePrice(
            line_number=line.line_number,
            description=line.description,
            quantity=line.quantity,
            unit=line.unit,
            unit_price=priced.get(line.line_number),
        )
        for line in sorted(inquiry_lines, key=lambda x: x.line_number)
    ]


def _normalize(value: Decimal, best: Decimal, worst: Decimal) -> Decimal:
    """Lower is better. 100 at ``best`` (the minimum), 0 at ``worst`` (the maximum)."""
    if worst == best:
        return HUNDRED
    return ((worst - value) / (worst - best) * HUNDRED).quantize(SCORE_QUANTUM, ROUND_HALF_EVEN)


def evaluate(
    quotes: Sequence[QuoteInput],
    criteria: Criteria,
    inquiry_lines: Sequence[InquiryLineInput],
    today: date,
) -> ComparisonResult:
    by_currency: dict[str, list[QuoteInput]] = {}
    for q in quotes:
        by_currency.setdefault(q.currency, []).append(q)

    groups: list[CurrencyGroup] = []
    incomplete = 0
    for currency in sorted(by_currency):
        members = by_currency[currency]
        needs_lead = criteria.lead_time_weight > 0
        complete = [m for m in members if not needs_lead or m.lead_time_days is not None]
        prices = [m.total_amount for m in complete]
        leads = [Decimal(m.lead_time_days) for m in complete if m.lead_time_days is not None]
        p_best, p_worst = (min(prices), max(prices)) if prices else (Decimal(0), Decimal(0))
        l_best, l_worst = (min(leads), max(leads)) if leads else (Decimal(0), Decimal(0))

        scored: list[tuple[QuoteInput, Decimal | None, Decimal | None, Decimal | None]] = []
        for m in members:
            is_complete = not needs_lead or m.lead_time_days is not None
            if not is_complete:
                scored.append((m, None, None, None))
                continue
            p_score = _normalize(m.total_amount, p_best, p_worst)
            l_score = (
                _normalize(Decimal(m.lead_time_days), l_best, l_worst)
                if m.lead_time_days is not None
                else None
            )
            total = criteria.price_weight * p_score
            if needs_lead and l_score is not None:
                total += criteria.lead_time_weight * l_score
            scored.append((m, p_score, l_score, (total / HUNDRED).quantize(SCORE_QUANTUM)))

        ranked = sorted(
            (s for s in scored if s[3] is not None),
            key=lambda s: (
                -(s[3] or Decimal(0)),
                s[0].total_amount,
                s[0].supplier_name,
                str(s[0].quote_id),
            ),
        )
        ranks: dict[uuid.UUID, int] = {}
        previous: Decimal | None = None
        position = 0
        for index, s in enumerate(ranked, start=1):
            if s[3] != previous:
                position = index
                previous = s[3]
            ranks[s[0].quote_id] = position

        entries: list[EntryResult] = []
        for q, ps, ls, weighted in sorted(
            scored,
            key=lambda s: (ranks.get(s[0].quote_id, 10**9), s[0].supplier_name, str(s[0].quote_id)),
        ):
            flags: list[Flag] = []
            is_complete = weighted is not None
            if not is_complete:
                flags.append(Flag.MISSING_LEAD_TIME)
                incomplete += 1
            elif q.lead_time_days is None:
                flags.append(Flag.LEAD_TIME_NOT_PROVIDED)
            expired = q.valid_until is not None and q.valid_until < today
            if expired:
                flags.append(Flag.QUOTE_EXPIRED)
            if q.supplier_status is SupplierStatus.BLOCKED:
                flags.append(Flag.SUPPLIER_BLOCKED)
            elif q.supplier_status is not SupplierStatus.APPROVED:
                flags.append(Flag.SUPPLIER_NOT_APPROVED)
            terms = payment_terms(q.payload)
            if terms is None:
                flags.append(Flag.PAYMENT_TERMS_NOT_PROVIDED)
            if q.has_newer_revision:
                flags.append(Flag.SUPERSEDED_REVISION)
            if len(members) == 1:
                flags.append(Flag.SINGLE_QUOTE_IN_CURRENCY)
            entries.append(
                EntryResult(
                    quote_id=q.quote_id,
                    quote_revision_id=q.quote_revision_id,
                    revision_number=q.revision_number,
                    supplier_id=q.supplier_id,
                    supplier_name=q.supplier_name,
                    supplier_status=q.supplier_status,
                    source=SourceValues(
                        currency=q.currency,
                        total_amount=q.total_amount,
                        lead_time_days=q.lead_time_days,
                        valid_until=q.valid_until,
                        payment_terms=terms,
                    ),
                    price_score=ps,
                    lead_time_score=ls,
                    weighted_score=weighted,
                    rank=ranks.get(q.quote_id),
                    complete=is_complete,
                    recommendable=(
                        is_complete
                        and not expired
                        and q.supplier_status is not SupplierStatus.BLOCKED
                    ),
                    flags=flags,
                    lines=line_prices(q.payload, inquiry_lines),
                )
            )
        groups.append(CurrencyGroup(currency=currency, entries=entries, ranked_count=len(ranked)))
    return ComparisonResult(
        groups=groups, cross_currency=len(groups) > 1, incomplete_count=incomplete
    )
