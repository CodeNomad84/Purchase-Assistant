"""Row-level normalization and validation for product/quote imports. Pure and deterministic.

Rules (CLAUDE.md section 5): nothing is guessed. A critical problem rejects the row; optional
gaps are recorded as ``review_reasons`` so the catalog shows the record as incomplete.
"""

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict

from procurement.core.text import collapse_whitespace, normalize_name
from procurement.legacy.models import Issue, RawRecord
from procurement.legacy.normalize import (
    TOMAN_LABEL,
    TOMAN_TO_RIAL,
    NormalizationError,
    normalize_unit,
    parse_currency,
    parse_date,
    parse_decimal,
    parse_price,
    parse_quantity,
)

MAX_NAME_LENGTH: Final = 300
MAX_LEAD_TIME_DAYS: Final = 3650


class NormalizedRow(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    description: str | None
    product_code: str | None
    manufacturer: str | None
    model: str | None
    category: str | None
    unit_of_measure: str | None
    supplier_name: str | None
    unit_price: Decimal | None
    currency: str | None
    quantity: Decimal | None
    moq: Decimal | None
    lead_time_days: int | None
    quoted_on: date | None

    @property
    def has_quote(self) -> bool:
        return self.unit_price is not None


class RowResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    row: int
    sheet: str
    status: Literal["ok", "rejected"]
    normalized: NormalizedRow | None
    issues: list[Issue]
    raw_fields: dict[str, str | None]


def _text(raw: Mapping[str, str | None], mapping: Mapping[str, str], field: str) -> str | None:
    header = mapping.get(field)
    if header is None:
        return None
    value = raw.get(header)
    if value is None:
        return None
    cleaned = collapse_whitespace(value)
    return cleaned or None


def _err(issues: list[Issue], code: str, message: str, field: str) -> None:
    issues.append(Issue(code=code, message=message, field=field))


def normalize_row(
    record: RawRecord, mapping: Mapping[str, str], unit_aliases: Mapping[str, str] | None = None
) -> RowResult:
    raw = record.raw_fields
    issues: list[Issue] = list(record.parse_issues)
    cell_types = record.cell_types

    def get(field: str) -> str | None:
        return _text(raw, mapping, field)

    name = get("name")
    if name is None:
        _err(issues, "MISSING_REQUIRED_FIELD", "product name is required", "name")
    elif len(name) > MAX_NAME_LENGTH:
        _err(issues, "VALUE_TOO_LONG", f"name exceeds {MAX_NAME_LENGTH} characters", "name")

    unit = get("unit_of_measure")
    unit = normalize_unit(unit, unit_aliases) if unit else None

    price: Decimal | None = None
    embedded_currency: str | None = None
    if (raw_price := get("unit_price")) is not None:
        try:
            price, embedded_currency = parse_price(raw_price, allow_toman=True)
        except NormalizationError as exc:
            _err(issues, exc.code, exc.message, "unit_price")

    currency: str | None = None
    if (raw_currency := get("currency")) is not None:
        try:
            currency = parse_currency(raw_currency, allow_toman=True)
        except NormalizationError as exc:
            _err(issues, exc.code, exc.message, "currency")
    if embedded_currency and currency and embedded_currency != currency:
        _err(issues, "CURRENCY_CONFLICT", "price text and currency column disagree", "currency")
    currency = currency or embedded_currency
    if currency == TOMAN_LABEL:
        # Explicitly labelled Toman: exact 10:1 denomination of IRR. The original text and label
        # stay in raw_fields; nothing about the amount is guessed.
        currency = "IRR"
        if price is not None:
            original = price
            price = price * TOMAN_TO_RIAL
            issues.append(
                Issue(
                    code="TOMAN_CONVERTED",
                    severity="warning",
                    field="unit_price",
                    message=f"labelled Toman: {original:f} Toman stored as {price:f} IRR "
                    "(1 Toman = 10 Rial)",
                )
            )

    quantity = _number(get("quantity"), "quantity", issues)
    moq = _number(get("moq"), "moq", issues)

    lead: int | None = None
    if (raw_lead := get("lead_time_days")) is not None:
        try:
            value = parse_decimal(raw_lead)
            if value < 0 or value != value.to_integral_value() or value > MAX_LEAD_TIME_DAYS:
                raise NormalizationError("INVALID_LEAD_TIME", "lead time must be whole days")
            lead = int(value)
        except NormalizationError as exc:
            _err(issues, exc.code, exc.message, "lead_time_days")

    quoted_on: date | None = None
    if (raw_date := get("quoted_on")) is not None:
        header = mapping["quoted_on"]
        try:
            quoted_on = parse_date(raw_date, cell_type=cell_types.get(header))
        except NormalizationError as exc:
            _err(issues, exc.code, exc.message, "quoted_on")

    supplier = get("supplier_name")
    if price is not None:
        if currency is None:
            _err(issues, "CURRENCY_MISSING", "a price requires an explicit currency", "currency")
        if supplier is None:
            _err(issues, "SUPPLIER_MISSING", "a price requires a supplier", "supplier_name")
    elif currency is not None or quantity is not None or moq is not None or lead is not None:
        issues.append(
            Issue(
                code="QUOTE_DETAILS_WITHOUT_PRICE",
                severity="warning",
                message="currency/quantity/MOQ/lead time ignored because there is no price",
            )
        )

    rejected = any(i.severity == "error" for i in issues)
    normalized: NormalizedRow | None = None
    if not rejected and name is not None:
        has_price = price is not None
        normalized = NormalizedRow(
            name=name,
            description=get("description"),
            product_code=get("product_code"),
            manufacturer=get("manufacturer"),
            model=get("model"),
            category=get("category"),
            unit_of_measure=unit,
            supplier_name=supplier,
            unit_price=price,
            currency=currency if has_price else None,
            quantity=quantity if has_price else None,
            moq=moq if has_price else None,
            lead_time_days=lead if has_price else None,
            quoted_on=quoted_on if has_price else None,
        )
    return RowResult(
        row=record.row,
        sheet=record.table,
        status="rejected" if rejected else "ok",
        normalized=normalized,
        issues=issues,
        raw_fields=dict(raw),
    )


def _number(raw: str | None, field: str, issues: list[Issue]) -> Decimal | None:
    if raw is None:
        return None
    try:
        return parse_quantity(raw)
    except NormalizationError as exc:
        _err(issues, exc.code, exc.message, field)
        return None


def identity_codes(row: NormalizedRow) -> tuple[str | None, str | None, str]:
    """(normalized manufacturer, normalized code, normalized name) used for matching."""
    return (
        normalize_name(row.manufacturer) if row.manufacturer else None,
        normalize_name(row.product_code) if row.product_code else None,
        normalize_name(row.name),
    )


def incomplete_reasons(row: NormalizedRow) -> list[str]:
    reasons = []
    if row.product_code is None:
        reasons.append("MISSING_PRODUCT_CODE")
    if row.manufacturer is None:
        reasons.append("MISSING_MANUFACTURER")
    if row.unit_of_measure is None:
        reasons.append("MISSING_UNIT")
    if row.category is None:
        reasons.append("MISSING_CATEGORY")
    return reasons
