"""Committing the rows a human approved on screen.

``detect`` can read a file no deterministic parser can see (a scan, a photo) and the reviewer may
correct any value it produced. Those rows arrive as text typed into a form, so this module turns
them back into the same ``ParseResult`` shape every parser produces. Normalisation, money parsing,
currency checks, supplier matching, planning and provenance are then the *same code* a CSV import
runs: there is no second, "edited" write path that could disagree with the reviewed one.

Two rules make the reviewed values trustworthy:

* money is recomputed - ``total_price`` is quantity x unit price in ``Decimal``, and a printed total
  that disagrees is reported as an issue instead of being stored;
* nothing is guessed - an empty cell stays empty, so the normaliser rejects a row without a product
  name exactly as it would reject it from a spreadsheet.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Final

from procurement.legacy.models import FileStatus, Issue
from procurement.legacy.normalize import NormalizationError, parse_price, parse_quantity
from procurement.legacy.parsers.base import TEXT_SAMPLE_CHARS, ParseResult, build_record
from procurement.schemas.imports import DetectionLineIn

PARSER_NAME: Final = "reviewed-items"
PARSER_VERSION: Final = "1.0.0"
# One synthetic table: the reviewed rows are the only rows, and its header is row 1.
TABLE: Final = "reviewed"
SAMPLE_ROWS: Final = 8
MONEY_QUANTUM: Final = Decimal("0.0001")  # the pipeline's money scale (4 places)

# The document's own vocabulary, in print order. These are the column names of the synthetic table;
# they are *not* canonical import fields (see ``REVIEWED_MAPPING``), so a reviewer's cell text is
# kept verbatim in ``raw_fields`` even when it is not importable.
HEADERS: Final = (
    "product_name",
    "technical_spec",
    "maker_brand",
    "part_number",
    "supplier_name",
    "unit",
    "quantity",
    "unit_price",
    "total_price",
    "currency",
)

# Canonical field -> reviewed column. ``total_price`` is deliberately unmapped: it is a document
# value kept for provenance, not a field of an imported product or quotation.
REVIEWED_MAPPING: Final[dict[str, str]] = {
    "name": "product_name",
    "description": "technical_spec",
    "manufacturer": "maker_brand",
    "product_code": "part_number",
    "supplier_name": "supplier_name",
    "unit_of_measure": "unit",
    "quantity": "quantity",
    "unit_price": "unit_price",
    "currency": "currency",
}


@dataclass(frozen=True)
class ReconciledTotal:
    """The line total after recomputation, plus what the document itself printed."""

    amount: Decimal | None
    printed: Decimal | None
    note: str | None


def read_money(text: str | None) -> Decimal | None:
    """A displayed amount as ``Decimal``, or None when it is not readable money."""
    if not text:
        return None
    try:
        amount, _ = parse_price(text, allow_toman=True)
    except (NormalizationError, InvalidOperation):
        return None
    return amount.quantize(MONEY_QUANTUM)


def line_total(quantity: str | None, unit_price: str | None) -> Decimal | None:
    """quantity x unit price, or None when either side is not readable.

    ``parse_quantity``/``parse_price`` are the row pipeline's own parsers, so a value they reject
    would be rejected there too; returning None keeps the printed total instead of inventing one.
    """
    if not quantity or not unit_price:
        return None
    try:
        qty = parse_quantity(quantity)
        price, _ = parse_price(unit_price, allow_toman=True)
    except NormalizationError:
        return None
    return (qty * price).quantize(MONEY_QUANTUM)


def reconcile_total(
    quantity: str | None, unit_price: str | None, printed_total: str | None
) -> ReconciledTotal:
    """Recompute the line total and say whether the document agrees.

    The recomputed amount always wins when it can be computed: a printed total is a second reading
    of the same two numbers and can be wrong (or a rounded/aggregated figure). When the inputs are
    unreadable the printed total is kept - the row is then rejected or reviewed by the normaliser.
    """
    computed = line_total(quantity, unit_price)
    printed = read_money(printed_total)
    if computed is None:
        return ReconciledTotal(printed, printed, None)
    if printed is not None and printed != computed:
        return ReconciledTotal(
            computed,
            printed,
            f"the document prints {printed:f} but {quantity} x {unit_price} is {computed:f}",
        )
    return ReconciledTotal(computed, printed, None)


def format_money(amount: Decimal | None) -> str | None:
    return None if amount is None else f"{amount:f}"


def _sample_row(row: int, values: dict[str, str | None]) -> str:
    cells = [values.get(header) or "" for header in HEADERS]
    return f"[{TABLE} r{row}] " + " | ".join(cell for cell in cells if cell)


def reviewed_cells(line: DetectionLineIn, total: Decimal | None) -> dict[str, str | None]:
    """The reviewed row as the document's own columns, with the recomputed total."""
    return {
        "product_name": line.product_name,
        "technical_spec": line.technical_spec,
        "maker_brand": line.maker_brand,
        "part_number": line.part_number,
        "supplier_name": line.supplier_name,
        "unit": line.unit,
        "quantity": line.quantity,
        "unit_price": line.unit_price,
        "total_price": format_money(total) if total is not None else line.total_price,
        "currency": line.currency,
    }


def parse_reviewed(
    lines: Sequence[DetectionLineIn], *, file_sha256: str, source_path: str
) -> ParseResult:
    """One record per approved row, in the order the reviewer saw them."""
    result = ParseResult(PARSER_NAME, PARSER_VERSION, FileStatus.PARSED)
    result.header_rows[TABLE] = 1
    sample = [_sample_row(1, dict.fromkeys(HEADERS))]
    warned = False
    for ordinal, line in enumerate(lines, start=1):
        row = ordinal + 1  # row 1 is the synthetic header, as in every parsed table
        total = reconcile_total(line.quantity, line.unit_price, line.total_price)
        values = reviewed_cells(line, total.amount)
        issues = []
        if total.note is not None:
            warned = True
            issues.append(
                Issue(
                    code="TOTAL_MISMATCH",
                    severity="warning",
                    field="total_price",
                    message=f"row {ordinal}: {total.note}; the recomputed total is stored",
                )
            )
        result.records.append(
            build_record(
                file_sha256=file_sha256,
                source_path=source_path,
                table=TABLE,
                row=row,
                ordinal=ordinal,
                headers=list(HEADERS),
                cells=[values[header] for header in HEADERS],
                extra_issues=issues,
            )
        )
        if ordinal <= SAMPLE_ROWS:
            sample.append(_sample_row(row, values))
    result.text_sample = "\n".join(sample)[:TEXT_SAMPLE_CHARS]
    if warned or result.errors:
        result.status = FileStatus.PARSED_WITH_ERRORS
    return result
