from collections.abc import Sequence
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Any

from openpyxl import load_workbook

from procurement.legacy.models import FileStatus, Issue, ParseOptions
from procurement.legacy.parsers.base import (
    TEXT_SAMPLE_CHARS,
    ParseResult,
    build_record,
)
from procurement.legacy.parsers.header import (
    DEFAULT_SCAN_ROWS,
    HeaderScore,
    RowBuffer,
    SourceRow,
)

PARSER_NAME = "legacy-xlsx"
PARSER_VERSION = "1.1.0"
EXCEL_ERRORS = frozenset({"#DIV/0!", "#N/A", "#NAME?", "#NULL!", "#NUM!", "#REF!", "#VALUE!"})
SAMPLE_ROWS_PER_SHEET = 12


def _cell(value: Any) -> tuple[str | None, str]:
    """Return (text, type) for one cell. Floats go through repr() -> Decimal so no binary-float
    artefacts (0.1 + 0.2 style) reach the text; plain notation is forced."""
    if value is None:
        return None, "empty"
    if isinstance(value, bool):
        return ("TRUE" if value else "FALSE"), "bool"
    if isinstance(value, int):
        return str(value), "int"
    if isinstance(value, float):
        return format(Decimal(repr(value)), "f"), "float"
    if isinstance(value, datetime):
        return value.isoformat(), "datetime"
    if isinstance(value, date):
        return value.isoformat(), "datetime"
    if isinstance(value, time):
        return value.isoformat(), "time"
    return str(value), "str"


class XlsxParser:
    """Reads visible sheets using cached values (data_only), one table per sheet.

    With ``header_score`` the header row of each sheet is detected within the first ``scan_rows``
    non-empty rows, so title/address blocks above the table do not become the header; without it
    the first non-empty row of the sheet is its header, as before.
    """

    def __init__(
        self, header_score: HeaderScore | None = None, scan_rows: int = DEFAULT_SCAN_ROWS
    ) -> None:
        self._header_score = header_score
        self._scan_rows = scan_rows

    def parse(
        self, path: Path, *, file_sha256: str, source_path: str, options: ParseOptions
    ) -> ParseResult:
        result = ParseResult(PARSER_NAME, PARSER_VERSION, FileStatus.PARSED)
        try:
            workbook = load_workbook(path, read_only=True, data_only=True)
        except Exception as exc:
            result.status = FileStatus.FAILED
            result.errors.append(
                Issue(
                    code="XLSX_UNREADABLE", message=f"cannot open workbook ({type(exc).__name__})"
                )
            )
            return result
        ordinal = 0
        sample: list[str] = []

        def emit(table: str, header: list[str], row: SourceRow) -> None:
            nonlocal ordinal
            ordinal += 1
            cells = _fit_width(row.cells, len(header))
            result.records.append(
                build_record(
                    file_sha256=file_sha256,
                    source_path=source_path,
                    table=table,
                    row=row.row,
                    ordinal=ordinal,
                    headers=header,
                    cells=cells,
                    cell_types={
                        header[i]: kind
                        for i, kind in enumerate(row.kinds)
                        if i < len(header) and kind not in ("empty", "str")
                    },
                    extra_issues=[
                        Issue(
                            code="CELL_ERROR",
                            field=header[i] if i < len(header) else None,
                            message=f"spreadsheet error value {cells[i]}",
                        )
                        for i in range(len(cells))
                        if cells[i] in EXCEL_ERRORS
                    ],
                )
            )

        try:
            for sheet in workbook.worksheets:
                if sheet.sheet_state != "visible":
                    result.errors.append(
                        Issue(
                            code="SHEET_NOT_PROCESSED",
                            severity="warning",
                            message=f"sheet '{sheet.title}' is {sheet.sheet_state}; skipped",
                        )
                    )
                    continue
                sheet.reset_dimensions()
                buffer = RowBuffer(self._header_score, self._scan_rows)
                for row_number, values in enumerate(sheet.iter_rows(values_only=True), start=1):
                    typed = [_cell(v) for v in values]
                    cells = [t for t, _ in typed]
                    if not any(c is not None and c.strip() for c in cells):
                        result.blank_rows_skipped += 1
                        continue
                    _sample(sample, sheet.title, row_number, cells)
                    for row in buffer.feed(SourceRow(row_number, cells, [k for _, k in typed])):
                        if buffer.header is not None:
                            emit(sheet.title, buffer.header, row)
                for row in buffer.remaining():
                    if buffer.header is not None:
                        emit(sheet.title, buffer.header, row)
                if buffer.header is None:
                    result.errors.append(
                        Issue(
                            code="EMPTY_SHEET",
                            severity="warning",
                            message=f"sheet '{sheet.title}' has no content",
                        )
                    )
                else:
                    result.preamble_rows_skipped += buffer.preamble_rows
                    if buffer.header_row is not None:
                        result.header_rows[sheet.title] = buffer.header_row
                    if not buffer.recognised:
                        result.errors.append(
                            Issue(
                                code="HEADER_NOT_RECOGNIZED",
                                severity="warning",
                                message=f"sheet '{sheet.title}' has no recognised column header; "
                                "the first non-empty row was used as the header.",
                                field=sheet.title,
                            )
                        )
        finally:
            workbook.close()
        result.text_sample = "\n".join(sample)[:TEXT_SAMPLE_CHARS]
        if result.errors:
            result.status = FileStatus.PARSED_WITH_ERRORS
        return result


def _sample(sample: list[str], sheet: str, row_number: int, cells: list[str | None]) -> None:
    """Keep a bounded layout-preserving excerpt: rows above the header (titles, totals, addresses)
    are exactly the context a document-level extractor needs."""
    if len(sample) >= SAMPLE_ROWS_PER_SHEET or sum(map(len, sample)) >= TEXT_SAMPLE_CHARS:
        return
    sample.append(f"[{sheet} r{row_number}] " + " | ".join(c for c in cells if c))



def _fit_width(cells: Sequence[str | None], width: int) -> list[str | None]:
    """Spreadsheet rows are ragged: trailing empty cells may be absent or padded to the sheet's
    used width. Equalise those, but keep populated surplus cells so they surface as a width
    mismatch instead of being dropped."""
    fitted = list(cells)
    while len(fitted) > width and fitted[-1] is None:
        fitted.pop()
    fitted.extend([None] * (width - len(fitted)))
    return fitted
