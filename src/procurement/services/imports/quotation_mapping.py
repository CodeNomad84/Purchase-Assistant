"""Column mapping and the canonical template for quotation spreadsheets.

One row = one quoted line. Rows sharing (inquiry reference, supplier, quotation reference) form one
quotation. Header recognition is deterministic (alias table); a header matching several columns is
reported as ambiguous and left unmapped: the user chooses, we never guess. Supplier-specific
layouts are added as further alias entries or, later, as separate mapping profiles; the canonical
fields below are the stable contract every profile maps onto.
"""

from collections.abc import Iterable, Mapping
from typing import Final

from procurement.legacy.columns import normalize_header

FIELD_LABELS: Final[dict[str, str]] = {
    "inquiry_reference": "Request (RFQ) reference",
    "supplier_name": "Supplier",
    "quotation_reference": "Quotation reference",
    "quoted_on": "Quotation date",
    "valid_until": "Valid until",
    "currency": "Currency",
    "payment_terms": "Payment terms",
    "lead_time_days": "Lead time (days)",
    "total_amount": "Quotation total (cross-check)",
    "line_number": "RFQ line number",
    "quantity": "Quoted quantity",
    "unit": "Unit",
    "unit_price": "Unit price",
    "line_total": "Line total (cross-check)",
}
REQUIRED_FIELDS: Final = (
    "inquiry_reference",
    "supplier_name",
    "quotation_reference",
    "currency",
    "line_number",
    "quantity",
    "unit_price",
)
# Header-level fields may be filled on the first row of a quotation only; non-empty values within
# one quotation must agree.
GROUP_FIELDS: Final = (
    "quoted_on",
    "valid_until",
    "currency",
    "payment_terms",
    "lead_time_days",
    "total_amount",
)

TEMPLATE_COLUMNS: Final = (
    "inquiry_reference",
    "supplier_name",
    "quotation_reference",
    "quotation_date",
    "valid_until",
    "currency",
    "payment_terms",
    "lead_time_days",
    "total_amount",
    "line_number",
    "quantity",
    "unit",
    "unit_price",
    "line_total",
)
# Invented example values only (RFQ-EXAMPLE does not exist; supplier must already exist).
TEMPLATE_EXAMPLE_ROWS: Final = (
    (
        "RFQ-EXAMPLE",
        "Example Supplier Ltd",
        "Q-2026-001",
        "2026-03-01",
        "2026-04-01",
        "EUR",
        "Net 30",
        "14",
        "",
        "1",
        "100",
        "pcs",
        "0.1234",
        "",
    ),
    (
        "RFQ-EXAMPLE",
        "Example Supplier Ltd",
        "Q-2026-001",
        "",
        "",
        "",
        "",
        "",
        "",
        "2",
        "50",
        "m",
        "1.5",
        "",
    ),
)

_ALIASES: Final[dict[str, tuple[str, ...]]] = {
    "inquiry_reference": (
        "inquiry reference",
        "rfq",
        "rfq reference",
        "rfq number",
        "rfq no",
        "request reference",
        "request",
        "inquiry",
        "inquiry number",
        "شماره استعلام",
        "استعلام",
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
    "quotation_reference": (
        "quotation reference",
        "quote reference",
        "quotation number",
        "quotation no",
        "quote number",
        "quote no",
        "quote id",
        "offer number",
        "offer no",
        "offer id",
        "offer reference",
        "شماره پیشنهاد",
        "شماره پیش فاکتور",
    ),
    "quoted_on": (
        "quotation date",
        "quote date",
        "quoted on",
        "offer date",
        "date",
        "تاریخ پیشنهاد",
        "تاریخ پیش فاکتور",
        "تاریخ",
    ),
    "valid_until": (
        "valid until",
        "validity",
        "valid to",
        "offer valid until",
        "expiry date",
        "expires",
        "اعتبار تا",
        "تاریخ اعتبار",
    ),
    "currency": ("currency", "curr", "ccy", "ارز", "واحد پول", "نوع ارز"),
    "payment_terms": ("payment terms", "payment", "terms of payment", "شرایط پرداخت"),
    "lead_time_days": (
        "lead time",
        "lead time days",
        "lead time (days)",
        "delivery days",
        "delivery time",
        "زمان تحویل",
        "مدت تحویل",
    ),
    "total_amount": ("total", "total amount", "quotation total", "quote total", "جمع کل"),
    "line_number": ("line number", "line no", "line", "item no", "pos", "position", "ردیف"),
    "quantity": ("quantity", "qty", "quoted quantity", "تعداد", "مقدار"),
    "unit": ("unit", "uom", "unit of measure", "واحد", "واحد سنجش"),
    "unit_price": (
        "unit price",
        "price",
        "price per unit",
        "net price",
        "قیمت واحد",
        "قیمت",
        "فی",
    ),
    "line_total": ("line total", "amount", "extended price", "قیمت کل ردیف", "مبلغ"),
}
_ALIAS_TO_FIELD: Final = {
    normalize_header(alias): field for field, aliases in _ALIASES.items() for alias in aliases
}


class MappingError(ValueError):
    pass


def auto_map(headers: Iterable[str]) -> tuple[dict[str, str], dict[str, list[str]]]:
    """Returns (canonical field -> source header, ambiguous field -> candidate headers)."""
    found: dict[str, list[str]] = {}
    for header in headers:
        field = _ALIAS_TO_FIELD.get(normalize_header(header))
        if field is not None:
            found.setdefault(field, []).append(header)
    return (
        {f: hs[0] for f, hs in found.items() if len(hs) == 1},
        {f: hs for f, hs in found.items() if len(hs) > 1},
    )


def validate_mapping(mapping: Mapping[str, str], headers: Iterable[str]) -> dict[str, str]:
    """User-supplied mapping must use known fields and real, distinct headers. Required fields
    may be left unmapped here (the preview then reports them); confirmation refuses."""
    available = set(headers)
    cleaned: dict[str, str] = {}
    for field, header in mapping.items():
        if field not in FIELD_LABELS:
            raise MappingError(f"unknown field '{field}'")
        if not header:
            continue
        if header not in available:
            raise MappingError(f"column '{header}' does not exist in the file")
        cleaned[field] = header
    used = list(cleaned.values())
    if len(set(used)) != len(used):
        raise MappingError("a source column can be mapped to only one field")
    return cleaned


def missing_required(mapping: Mapping[str, str]) -> list[str]:
    return [f for f in REQUIRED_FIELDS if f not in mapping]


def template_csv() -> str:
    def row(values: Iterable[str]) -> str:
        return ",".join(values)

    return "\r\n".join([row(TEMPLATE_COLUMNS), *(row(r) for r in TEMPLATE_EXAMPLE_ROWS)]) + "\r\n"
