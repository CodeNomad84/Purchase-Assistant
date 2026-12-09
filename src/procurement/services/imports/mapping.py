"""Column mapping for product / historical-quote spreadsheets.

Header recognition is deterministic (alias table). A header that matches several columns is
reported as ambiguous and left unmapped: the user chooses, we never guess.

Real documents label the same column in many ways (``Subject``, ``شرح کالا``, ``(Total) Qty``,
``Model — Specifications``), so the alias table carries the variants that appear in practice and
``_lookup`` also resolves two documented shapes: a parenthesised qualifier and a group prefix left
by a flattened two-row header.
"""

import re
from collections.abc import Iterable, Mapping
from typing import Final

from procurement.legacy.columns import normalize_header
from procurement.legacy.parsers.header import GROUP_JOIN

FIELD_LABELS: Final[dict[str, str]] = {
    "name": "Product name",
    "description": "Description",
    "product_code": "Product code / SKU",
    "manufacturer": "Manufacturer",
    "model": "Model",
    "category": "Category",
    "unit_of_measure": "Unit of measure",
    "supplier_name": "Supplier",
    "unit_price": "Unit price",
    "currency": "Currency",
    "quantity": "Quoted quantity",
    "moq": "Minimum order quantity",
    "lead_time_days": "Lead time (days)",
    "quoted_on": "Quote date",
}
REQUIRED_FIELDS: Final = ("name",)
FIELDS: Final = tuple(FIELD_LABELS)

_ALIASES: Final[dict[str, tuple[str, ...]]] = {
    "name": (
        "name",
        "product name",
        "product",
        "item name",
        "item",
        "article",
        "material name",
        "subject",
        "subject description",
        "نام",
        "نام کالا",
        "نام محصول",
        "کالا",
        "محصول",
        "شرح کالا",
        "موضوع",
    ),
    "description": (
        "description",
        "product description",
        "item description",
        "details",
        "spec",
        "specs",
        "specification",
        "specifications",
        "technical spec",
        "technical specification",
        "شرح",
        "توضیحات",
        "مشخصات",
        "مشخصات فنی",
        "شرح فنی",
    ),
    "product_code": (
        "product code",
        "code",
        "sku",
        "part number",
        "part no",
        "part",
        "part nr",
        "p/n",
        "item code",
        "item number",
        "article number",
        "mpn",
        "کد",
        "کد کالا",
        "کد محصول",
        "شماره قطعه",
        "کد فنی",
        "کد قطعه",
    ),
    "manufacturer": (
        "manufacturer",
        "brand",
        "brand name",
        "make",
        "maker",
        "maker brand",
        "producer",
        "mfr",
        "سازنده",
        "برند",
        "تولید کننده",
        "کارخانه",
        "ساخت",
    ),
    "model": ("model", "model number", "model no", "type", "مدل"),
    "category": (
        "category",
        "product category",
        "group",
        "product group",
        "family",
        "دسته",
        "دسته بندی",
        "گروه کالا",
        "گروه",
    ),
    "unit_of_measure": (
        "unit",
        "uom",
        "unit of measure",
        "unit of measurement",
        "unit measure",
        "واحد",
        "واحد سنجش",
        "واحد اندازه گیری",
    ),
    "supplier_name": (
        "supplier",
        "supplier name",
        "vendor",
        "vendor name",
        "تامین کننده",
        "تأمین کننده",
        "فروشنده",
    ),
    "unit_price": (
        "unit price",
        "price",
        "price per unit",
        "quoted price",
        "net price",
        "target price",
        "قیمت",
        "قیمت واحد",
        "قیمت هر واحد",
        "فی",
    ),
    "currency": ("currency", "curr", "ccy", "ارز", "واحد پول", "نوع ارز"),
    "quantity": (
        "quantity",
        "qty",
        "quoted quantity",
        "quote quantity",
        "total qty",
        "qty total",
        "total quantity",
        "تعداد",
        "مقدار",
        "تعداد کل",
        "مقدار کل",
    ),
    "moq": ("moq", "minimum order quantity", "min order qty", "minimum order", "حداقل سفارش"),
    "lead_time_days": (
        "lead time",
        "lead time days",
        "lead time (days)",
        "delivery days",
        "زمان تحویل",
        "مدت تحویل",
        "زمان تحویل (روز)",
    ),
    "quoted_on": (
        "quote date",
        "quoted on",
        "date",
        "quotation date",
        "price date",
        "تاریخ",
        "تاریخ قیمت",
        "تاریخ استعلام",
    ),
}
_ALIAS_TO_FIELD: Final = {
    normalize_header(alias): field for field, aliases in _ALIASES.items() for alias in aliases
}
_PARENTHESES = re.compile(r"[()\[\]]+")


class MappingError(ValueError):
    pass


def _lookup(header: str) -> str | None:
    """Canonical field for one header cell, or None.

    Tried in order: the alias table as printed, the same text with parentheses removed (``(Total)
    Qty`` -> ``total qty``), and the column name after a group prefix (``Specifications \u2014
    Model`` -> ``model``). Nothing else is fuzzed: an unrecognised header stays unmapped.
    """
    field = _ALIAS_TO_FIELD.get(normalize_header(header))
    if field is not None:
        return field
    field = _ALIAS_TO_FIELD.get(normalize_header(_PARENTHESES.sub(" ", header)))
    if field is not None:
        return field
    if GROUP_JOIN in header:
        return _ALIAS_TO_FIELD.get(normalize_header(header.rsplit(GROUP_JOIN, 1)[-1]))
    return None


def auto_map(headers: Iterable[str]) -> tuple[dict[str, str], dict[str, list[str]]]:
    """Returns (canonical field -> source header, ambiguous field -> candidate headers)."""
    found: dict[str, list[str]] = {}
    for header in headers:
        field = _lookup(header)
        if field is not None:
            found.setdefault(field, []).append(header)
    fields = {f: hs[0] for f, hs in found.items() if len(hs) == 1}
    ambiguous = {f: hs for f, hs in found.items() if len(hs) > 1}
    return fields, ambiguous


def validate_mapping(mapping: Mapping[str, str], headers: Iterable[str]) -> dict[str, str]:
    """User-supplied mapping must use known fields and real, distinct headers."""
    available = set(headers)
    cleaned: dict[str, str] = {}
    for field, header in mapping.items():
        if field not in FIELD_LABELS:
            raise MappingError(f"unknown field '{field}'")
        if not header:
            continue  # explicitly unmapped
        if header not in available:
            raise MappingError(f"column '{header}' does not exist in the file")
        cleaned[field] = header
    used = list(cleaned.values())
    if len(set(used)) != len(used):
        raise MappingError("a source column can be mapped to only one field")
    missing = [f for f in REQUIRED_FIELDS if f not in cleaned]
    if missing:
        raise MappingError(f"required field not mapped: {', '.join(missing)}")
    return cleaned


def header_score(headers: Iterable[str]) -> int:
    """How many headers of a candidate row are recognised (used to locate PDF table headers)."""
    fields, ambiguous = auto_map(headers)
    return len(fields) + len(ambiguous)
