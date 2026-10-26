"""Row-level normalization for quotation imports. Pure and deterministic.

Nothing is guessed (CLAUDE.md section 5): a critical problem rejects the row, an absent optional
value stays absent. Money is parsed with Decimal and never rounded; more precision than the schema
holds is an error. A price without an explicit currency is an error: no default currency exists.
"""

import re
from collections.abc import Callable, Mapping
from datetime import date
from decimal import Decimal
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict

from procurement.core.text import collapse_whitespace, normalize_name
from procurement.legacy.models import Issue, RawRecord
from procurement.legacy.normalize import (
    NormalizationError,
    normalize_unit,
    parse_currency,
    parse_date,
    parse_decimal,
    parse_line_number,
    parse_price,
    parse_quantity,
)
from procurement.schemas.quotation import MAX_LEAD_TIME_DAYS, MAX_PAYMENT_TERMS

MAX_TEXT: Final = 100
_TRAILING_ZEROS = re.compile(r"(.*[.,]\d*?)0+")


def _without_display_zeros[T](parse: Callable[[str], T], raw: str) -> T:
    """Parse ``raw``; when the ONLY problem is extra precision, retry once with insignificant
    trailing zeros dropped (0.12340 -> 0.1234; a spreadsheet's display format is not extra
    precision). Significant digits are never rounded: they stay an error."""
    try:
        return parse(raw)
    except NormalizationError as exc:
        match = _TRAILING_ZEROS.fullmatch(raw.strip())
        if exc.code != "PRECISION_EXCEEDED" or match is None:
            raise
        return parse(match.group(1).rstrip(".,"))


class QuotationRow(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    inquiry_reference: str
    supplier_name: str
    quotation_reference: str
    quoted_on: date | None
    valid_until: date | None
    currency: str | None  # header-level: may be given on the first row of a quotation only
    payment_terms: str | None
    lead_time_days: int | None
    total_amount: Decimal | None
    line_number: int
    quantity: Decimal
    unit: str | None
    unit_price: Decimal
    line_total: Decimal | None


class QuotationRowResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    row: int
    sheet: str
    status: Literal["ok", "rejected"]
    # (request, supplier, quotation reference) normalized, whenever all three are readable - even
    # for a rejected row - so one bad line poisons exactly its own quotation and no other.
    key: tuple[str, str, str] | None
    key_text: tuple[str, str, str] | None  # the same three values as read, for display
    normalized: QuotationRow | None
    issues: list[Issue]
    raw_fields: dict[str, str | None]


def _err(issues: list[Issue], code: str, message: str, field: str) -> None:
    issues.append(Issue(code=code, message=message, field=field))


def normalize_quotation_row(
    record: RawRecord, mapping: Mapping[str, str], unit_aliases: Mapping[str, str] | None = None
) -> QuotationRowResult:
    raw = record.raw_fields
    issues: list[Issue] = list(record.parse_issues)

    def get(field: str) -> str | None:
        header = mapping.get(field)
        value = raw.get(header) if header else None
        cleaned = collapse_whitespace(value) if value is not None else ""
        return cleaned or None

    def required_text(field: str, label: str, limit: int = MAX_TEXT) -> str | None:
        value = get(field)
        if value is None:
            _err(issues, "MISSING_REQUIRED_FIELD", f"{label} is required", field)
        elif len(value) > limit:
            _err(issues, "VALUE_TOO_LONG", f"{label} exceeds {limit} characters", field)
            return None
        return value

    inquiry_reference = required_text("inquiry_reference", "request reference")
    supplier_name = required_text("supplier_name", "supplier", 300)
    quotation_reference = required_text("quotation_reference", "quotation reference")

    line_number: int | None = None
    if (raw_line := get("line_number")) is None:
        _err(issues, "MISSING_REQUIRED_FIELD", "line number is required", "line_number")
    else:
        try:
            line_number = parse_line_number(raw_line)
        except NormalizationError as exc:
            _err(issues, exc.code, exc.message, "line_number")

    quantity: Decimal | None = None
    if (raw_qty := get("quantity")) is None:
        _err(issues, "MISSING_REQUIRED_FIELD", "quantity is required", "quantity")
    else:
        try:
            quantity = _without_display_zeros(parse_quantity, raw_qty)
        except NormalizationError as exc:
            _err(issues, exc.code, exc.message, "quantity")

    price: Decimal | None = None
    embedded: str | None = None
    if (raw_price := get("unit_price")) is None:
        _err(issues, "MISSING_REQUIRED_FIELD", "unit price is required", "unit_price")
    else:
        try:
            price, embedded = _without_display_zeros(parse_price, raw_price)
        except NormalizationError as exc:
            _err(issues, exc.code, exc.message, "unit_price")

    currency: str | None = None
    if (raw_currency := get("currency")) is not None:
        try:
            currency = parse_currency(raw_currency)
        except NormalizationError as exc:
            _err(issues, exc.code, exc.message, "currency")
    if embedded and currency and embedded != currency:
        _err(issues, "CURRENCY_CONFLICT", "price text and currency column disagree", "currency")
    currency = currency or embedded

    unit = get("unit")
    unit = normalize_unit(unit, unit_aliases) if unit else None

    line_total = _money(get("line_total"), "line_total", issues)
    total_amount = _money(get("total_amount"), "total_amount", issues)

    quoted_on = _date(get("quoted_on"), "quoted_on", record, mapping, issues)
    valid_until = _date(get("valid_until"), "valid_until", record, mapping, issues)

    lead: int | None = None
    if (raw_lead := get("lead_time_days")) is not None:
        try:
            value = parse_decimal(raw_lead)
            if value < 0 or value != value.to_integral_value() or value > MAX_LEAD_TIME_DAYS:
                raise NormalizationError("INVALID_LEAD_TIME", "lead time must be whole days")
            lead = int(value)
        except NormalizationError as exc:
            _err(issues, exc.code, exc.message, "lead_time_days")

    terms = get("payment_terms")
    if terms is not None and len(terms) > MAX_PAYMENT_TERMS:
        _err(issues, "VALUE_TOO_LONG", "payment terms are too long", "payment_terms")
        terms = None

    rejected = any(i.severity == "error" for i in issues)
    normalized: QuotationRow | None = None
    if (
        not rejected
        and inquiry_reference is not None
        and supplier_name is not None
        and quotation_reference is not None
        and line_number is not None
        and quantity is not None
        and price is not None
    ):
        normalized = QuotationRow(
            inquiry_reference=inquiry_reference,
            supplier_name=supplier_name,
            quotation_reference=quotation_reference,
            quoted_on=quoted_on,
            valid_until=valid_until,
            currency=currency,
            payment_terms=terms,
            lead_time_days=lead,
            total_amount=total_amount,
            line_number=line_number,
            quantity=quantity,
            unit=unit,
            unit_price=price,
            line_total=line_total,
        )
    key = (
        (
            normalize_name(inquiry_reference),
            normalize_name(supplier_name),
            normalize_name(quotation_reference),
        )
        if inquiry_reference and supplier_name and quotation_reference
        else None
    )
    return QuotationRowResult(
        row=record.row,
        sheet=record.table,
        status="rejected" if rejected else "ok",
        key=key,
        key_text=(inquiry_reference, supplier_name, quotation_reference) if key else None,
        normalized=normalized,
        issues=issues,
        raw_fields=dict(raw),
    )


def _money(raw: str | None, field: str, issues: list[Issue]) -> Decimal | None:
    if raw is None:
        return None
    try:
        amount, _ = _without_display_zeros(parse_price, raw)
    except NormalizationError as exc:
        _err(issues, exc.code, exc.message, field)
        return None
    return amount


def _date(
    raw: str | None,
    field: str,
    record: RawRecord,
    mapping: Mapping[str, str],
    issues: list[Issue],
) -> date | None:
    if raw is None:
        return None
    try:
        return parse_date(raw, cell_type=record.cell_types.get(mapping[field]))
    except NormalizationError as exc:
        _err(issues, exc.code, exc.message, field)
        return None
