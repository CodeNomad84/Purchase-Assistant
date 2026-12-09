"""Requested line items: the customer's ask, read from an uploaded file. Pure and deterministic.

Nothing is guessed (CLAUDE.md section 5): a column is mapped only when its header matches one of the
known aliases, a line exists only when it has a name, and a quantity is kept only when the file
states a valid positive number. Rows that cannot be read are reported back to the user as issues
rather than being dropped silently or filled in. No price is ever read here - a request is what the
customer wants, not what it costs.
"""

from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Final

from pydantic import BaseModel, ConfigDict

from procurement.core.errors import AppError, ErrorCode
from procurement.core.text import collapse_whitespace, normalize_name
from procurement.legacy.models import Issue, RawRecord
from procurement.legacy.normalize import NormalizationError, normalize_unit, parse_quantity

MAX_ITEMS: Final = 200
MAX_NAME_LENGTH: Final = 300

# Normalized header -> field. Aliases cover the wording seen in customer request sheets in both
# languages; a header that matches nothing is ignored (never guessed at).
HEADER_ALIASES: Final[Mapping[str, tuple[str, ...]]] = {
    "name": (
        "name",
        "product",
        "product name",
        "item",
        "item name",
        "description",
        "requested item",
        "نام کالا",
        "شرح کالا",
        "کالا",
        "شرح",
    ),
    "product_code": ("code", "product code", "part number", "part no", "sku", "کد کالا", "کد"),
    "manufacturer": ("manufacturer", "brand", "maker", "سازنده", "برند", "تولیدکننده"),
    "model": ("model", "model number", "مدل", "شماره مدل"),
    "quantity": ("quantity", "qty", "amount", "تعداد", "مقدار"),
    "unit": ("unit", "uom", "unit of measure", "واحد", "واحد اندازه گیری"),
}

_NORMALIZED_ALIASES: Final[Mapping[str, str]] = {
    normalize_name(alias): field for field, aliases in HEADER_ALIASES.items() for alias in aliases
}


class RequestedItem(BaseModel):
    """One accepted line. ``line_number`` is the position in the accepted set, not the file row."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    line_number: int
    row: int
    sheet: str
    name: str
    normalized_name: str
    product_code: str | None
    manufacturer: str | None
    model: str | None
    quantity: Decimal | None
    unit: str | None


class ItemExtraction(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    items: list[RequestedItem]
    issues: list[Issue]
    column_mapping: dict[str, str]  # field -> header as it appears in the file

    @property
    def accepted(self) -> int:
        return len(self.items)


def map_headers(headers: Sequence[str]) -> dict[str, str]:
    """Field -> header, resolved by exact (normalized) alias match only.

    A name column is mandatory: without one there is nothing to search for, so the file is rejected
    with an explicit error instead of importing meaningless rows.
    """
    mapping: dict[str, str] = {}
    for header in headers:
        field = _NORMALIZED_ALIASES.get(normalize_name(header))
        if field is not None and field not in mapping:
            mapping[field] = header
    if "name" not in mapping:
        raise AppError(
            ErrorCode.VALIDATION_FAILED,
            "The file needs a product-name column (for example 'Name' or 'نام کالا').",
        )
    return mapping


def _value(raw: Mapping[str, str | None], header: str | None) -> str | None:
    if header is None:
        return None
    value = raw.get(header)
    if value is None:
        return None
    cleaned = collapse_whitespace(value)
    return cleaned or None


def extract_items(
    records: Sequence[RawRecord],
    mapping: Mapping[str, str],
    unit_aliases: Mapping[str, str] | None = None,
) -> ItemExtraction:
    """Accepted lines plus one issue per row that could not be read (never a silent drop)."""
    items: list[RequestedItem] = []
    issues: list[Issue] = []

    def reject(code: str, message: str, record: RawRecord, field: str | None = None) -> None:
        issues.append(
            Issue(
                code=code,
                message=f"row {record.row} ({record.table}): {message}",
                field=field,
                severity="error",
            )
        )

    for record in records:
        raw = record.raw_fields
        name = _value(raw, mapping.get("name"))
        if name is None:
            reject("MISSING_NAME", "no product name", record, "name")
            continue
        if len(name) > MAX_NAME_LENGTH:
            reject(
                "VALUE_TOO_LONG",
                f"name exceeds {MAX_NAME_LENGTH} characters",
                record,
                "name",
            )
            continue
        quantity: Decimal | None = None
        raw_quantity = _value(raw, mapping.get("quantity"))
        if raw_quantity is not None:
            try:
                quantity = parse_quantity(raw_quantity)
            except NormalizationError as exc:
                reject(exc.code, exc.message, record, "quantity")
                continue
        unit = _value(raw, mapping.get("unit"))
        items.append(
            RequestedItem(
                line_number=len(items) + 1,
                row=record.row,
                sheet=record.table,
                name=name,
                normalized_name=normalize_name(name),
                product_code=_value(raw, mapping.get("product_code")),
                manufacturer=_value(raw, mapping.get("manufacturer")),
                model=_value(raw, mapping.get("model")),
                quantity=quantity,
                unit=normalize_unit(unit, unit_aliases) if unit else None,
            )
        )
        if len(items) >= MAX_ITEMS:
            issues.append(
                Issue(
                    code="ITEM_LIMIT_REACHED",
                    message=f"only the first {MAX_ITEMS} lines were read; the rest of the file was "
                    "not imported",
                    severity="error",
                )
            )
            break

    if not items and not issues:
        issues.append(
            Issue(code="NO_ROWS", message="the file contains no data rows below its header")
        )
    return ItemExtraction(items=items, issues=issues, column_mapping=dict(mapping))


__all__ = [
    "HEADER_ALIASES",
    "MAX_ITEMS",
    "ItemExtraction",
    "RequestedItem",
    "extract_items",
    "map_headers",
]
