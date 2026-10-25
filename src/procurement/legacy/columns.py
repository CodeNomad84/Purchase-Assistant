"""Deterministic mapping from legacy column headers to canonical field names."""

import re
from collections.abc import Sequence
from typing import Final

from procurement.core.text import ascii_digits, fold_persian_letters

REQUIRED_FIELDS: Final = ("inquiry_ref", "description", "quantity")

_ALIASES: Final[dict[str, frozenset[str]]] = {
    "inquiry_ref": frozenset(
        {
            "inquiry",
            "inquiry ref",
            "inquiry reference",
            "inquiry no",
            "inquiry number",
            "rfq",
            "rfq no",
            "rfq number",
            "rfq ref",
            "reference",
            "ref",
        }
    ),
    "line_number": frozenset(
        {"line", "line no", "line number", "item no", "item number", "pos", "position", "line item"}
    ),
    "description": frozenset(
        {
            "description",
            "item description",
            "product",
            "product description",
            "material",
            "article",
            "item",
        }
    ),
    "quantity": frozenset({"quantity", "qty", "order quantity", "required quantity"}),
    "unit": frozenset({"unit", "uom", "unit of measure"}),
    "target_price": frozenset(
        {"target price", "unit price", "price", "price per unit", "target unit price"}
    ),
    "currency": frozenset({"currency", "curr", "ccy"}),
    "needed_by": frozenset(
        {"needed by", "required date", "required by", "delivery date", "due date", "date required"}
    ),
    "supplier_name": frozenset({"supplier", "supplier name", "vendor", "vendor name"}),
}
_ALIAS_TO_FIELD: Final = {a: f for f, aliases in _ALIASES.items() for a in aliases}
_SEPARATORS = re.compile(r"[_.\-/]+")
_WS = re.compile(r"\s+")


def normalize_header(header: str) -> str:
    folded = ascii_digits(fold_persian_letters(header))
    return _WS.sub(" ", _SEPARATORS.sub(" ", folded)).strip().casefold()


class HeaderMapping:
    """``fields`` maps canonical name -> source header; ``ambiguous`` lists canonical names that
    matched more than one column (we refuse to choose between them)."""

    def __init__(self, fields: dict[str, str], ambiguous: dict[str, list[str]]) -> None:
        self.fields = fields
        self.ambiguous = ambiguous

    @property
    def recognized_count(self) -> int:
        return len(self.fields) + len(self.ambiguous)


def map_headers(headers: Sequence[str]) -> HeaderMapping:
    found: dict[str, list[str]] = {}
    for header in headers:
        canonical = _ALIAS_TO_FIELD.get(normalize_header(header))
        if canonical is not None:
            found.setdefault(canonical, []).append(header)
    fields = {f: hs[0] for f, hs in found.items() if len(hs) == 1}
    ambiguous = {f: hs for f, hs in found.items() if len(hs) > 1}
    return HeaderMapping(fields, ambiguous)


def unique_headers(raw_headers: Sequence[str | None]) -> list[str]:
    """Make header cells usable as dict keys without losing or merging columns."""
    seen: dict[str, int] = {}
    result: list[str] = []
    for index, raw in enumerate(raw_headers, start=1):
        name = _WS.sub(" ", raw).strip() if raw else ""
        name = name or f"column_{index}"
        seen[name] = seen.get(name, 0) + 1
        result.append(name if seen[name] == 1 else f"{name}__{seen[name]}")
    return result
