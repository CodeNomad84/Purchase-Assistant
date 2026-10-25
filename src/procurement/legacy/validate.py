"""Stage 3: turn raw records into validated/normalized lines or quarantine entries.

Rules: required fields are never guessed; ambiguity is an error, not a coin flip; every
rejected record keeps its raw fields, provenance and issue list.
"""

from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Final

from pydantic import BaseModel, ConfigDict

from procurement.core.text import collapse_whitespace
from procurement.legacy import normalize as norm
from procurement.legacy.columns import HeaderMapping, map_headers
from procurement.legacy.models import Issue, NormalizedLine, RawRecord, ValidatedRecord

MAX_LENGTHS: Final = {
    "inquiry_ref": 100,
    "description": 5000,
    "unit": 32,
    "supplier_name": 300,
}
REQUIRED_MESSAGE: Final = "required field is missing or blank"


class ValidationOptions(BaseModel):
    model_config = ConfigDict(frozen=True)

    decimal_locale: norm.DecimalLocale = norm.DecimalLocale.AUTO
    date_order: norm.DateOrder | None = None
    unit_aliases: dict[str, str] | None = None  # None -> confirmed defaults


@dataclass
class _Draft:
    record: RawRecord
    issues: list[Issue]
    inquiry_ref: str | None = None
    line_number: int | None = None
    derived: bool = False
    description: str | None = None
    quantity: Decimal | None = None
    unit: str | None = None
    price: Decimal | None = None
    currency: str | None = None
    needed_by: date | None = None
    supplier: str | None = None


def _text(record: RawRecord, mapping: HeaderMapping, canonical: str) -> str | None:
    header = mapping.fields.get(canonical)
    if header is None:
        return None
    value = record.raw_fields.get(header)
    if value is None or not value.strip():
        return None
    return value.strip()


def _guard[T](issues: list[Issue], field: str, fn: Callable[[], T]) -> T | None:
    try:
        return fn()
    except norm.NormalizationError as exc:
        issues.append(Issue(code=exc.code, field=field, message=exc.message))
        return None


def _draft(
    record: RawRecord, options: ValidationOptions, cache: dict[tuple[str, ...], HeaderMapping]
) -> _Draft:
    issues = list(record.parse_issues)
    draft = _Draft(record=record, issues=issues)
    keys = tuple(k for k in record.raw_fields if not k.startswith("__extra_"))
    mapping = cache.get(keys) or cache.setdefault(keys, map_headers(keys))

    for canonical, headers in mapping.ambiguous.items():
        issues.append(
            Issue(
                code="AMBIGUOUS_COLUMN",
                field=canonical,
                message=f"columns {headers} all map to '{canonical}'; refusing to choose",
            )
        )

    def value(canonical: str) -> str | None:
        return _text(record, mapping, canonical)

    for canonical in ("inquiry_ref", "description", "quantity"):
        if value(canonical) is None and canonical not in mapping.ambiguous:
            issues.append(
                Issue(code="MISSING_REQUIRED_FIELD", field=canonical, message=REQUIRED_MESSAGE)
            )

    for canonical, limit in MAX_LENGTHS.items():
        text = value(canonical)
        if text is not None and len(collapse_whitespace(text)) > limit:
            issues.append(
                Issue(code="VALUE_TOO_LONG", field=canonical, message=f"exceeds {limit} characters")
            )

    if (ref := value("inquiry_ref")) is not None:
        draft.inquiry_ref = collapse_whitespace(ref)
    if (desc := value("description")) is not None:
        draft.description = collapse_whitespace(desc)
    if (raw_qty := value("quantity")) is not None:
        draft.quantity = _guard(
            issues, "quantity", lambda: norm.parse_quantity(raw_qty, locale=options.decimal_locale)
        )
    if (raw_ln := value("line_number")) is not None:
        draft.line_number = _guard(issues, "line_number", lambda: norm.parse_line_number(raw_ln))
    if (raw_unit := value("unit")) is not None:
        draft.unit = norm.normalize_unit(raw_unit, options.unit_aliases)
    if (raw_sup := value("supplier_name")) is not None:
        draft.supplier = collapse_whitespace(raw_sup)

    column_currency: str | None = None
    if (raw_cur := value("currency")) is not None:
        column_currency = _guard(issues, "currency", lambda: norm.parse_currency(raw_cur))
    if (raw_price := value("target_price")) is not None:
        parsed = _guard(
            issues,
            "target_price",
            lambda: norm.parse_price(raw_price, locale=options.decimal_locale),
        )
        if parsed is not None:
            draft.price, embedded = parsed
            if embedded and column_currency and embedded != column_currency:
                issues.append(
                    Issue(
                        code="CURRENCY_CONFLICT",
                        field="currency",
                        message=f"price text says {embedded}, "
                        f"currency column says {column_currency}",
                    )
                )
            draft.currency = embedded or column_currency
            if draft.currency is None and not any(i.field == "currency" for i in issues):
                issues.append(
                    Issue(
                        code="CURRENCY_MISSING",
                        field="currency",
                        message="price given without a currency; currency is never inferred",
                    )
                )
    else:
        draft.currency = column_currency

    if (raw_date := value("needed_by")) is not None:
        cell_type = record.cell_types.get(mapping.fields["needed_by"])
        draft.needed_by = _guard(
            issues,
            "needed_by",
            lambda: norm.parse_date(raw_date, cell_type=cell_type, order=options.date_order),
        )
    return draft


def validate_records(
    records: Iterable[RawRecord], options: ValidationOptions | None = None
) -> list[ValidatedRecord]:
    options = options or ValidationOptions()
    cache: dict[tuple[str, ...], HeaderMapping] = {}
    drafts = [_draft(r, options, cache) for r in records]

    # Derive missing line numbers from source order (per file + inquiry). This is a deterministic
    # positional rule, flagged on the result - not a guess about business meaning.
    counters: Counter[tuple[str, str]] = Counter()
    for d in drafts:
        if d.inquiry_ref is None:
            continue
        counters[(d.record.file_sha256, d.inquiry_ref)] += 1
        if d.line_number is None and not any(i.field == "line_number" for i in d.issues):
            d.line_number, d.derived = counters[(d.record.file_sha256, d.inquiry_ref)], True

    clean = [d for d in drafts if not any(i.severity == "error" for i in d.issues)]
    groups: dict[tuple[str, int], list[_Draft]] = defaultdict(list)
    for d in clean:
        assert d.inquiry_ref is not None and d.line_number is not None
        groups[(d.inquiry_ref, d.line_number)].append(d)
    for (ref, number), members in groups.items():
        if len(members) > 1:
            for d in members:
                d.issues.append(
                    Issue(
                        code="DUPLICATE_LINE_NUMBER",
                        field="line_number",
                        message=f"{len(members)} source rows claim line {number} of inquiry "
                        f"'{ref}'; cannot tell which is authoritative",
                    )
                )

    results: list[ValidatedRecord] = []
    for d in drafts:
        if any(i.severity == "error" for i in d.issues):
            results.append(
                ValidatedRecord(
                    record=d.record, status="quarantined", normalized=None, issues=d.issues
                )
            )
            continue
        assert d.inquiry_ref and d.description and d.quantity is not None and d.line_number
        results.append(
            ValidatedRecord(
                record=d.record,
                status="valid",
                normalized=NormalizedLine(
                    inquiry_reference=d.inquiry_ref,
                    line_number=d.line_number,
                    line_number_derived=d.derived,
                    description=d.description,
                    quantity=d.quantity,
                    unit=d.unit,
                    target_unit_price=d.price,
                    currency=d.currency,
                    needed_by=d.needed_by,
                    supplier_name=d.supplier,
                ),
                issues=d.issues,
            )
        )
    return results
