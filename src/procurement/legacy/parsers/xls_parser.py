"""Legacy binary Excel (BIFF, ``.xls``) reader.

``.xls`` still arrives from suppliers, but openpyxl cannot open it, so xlrd (read-only since 2.0)
is used here. Values are converted exactly like the ``.xlsx`` parser's: numbers keep their plain
decimal notation and dates become ISO-8601 strings, so both spreadsheet flavours normalise alike.
"""

from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

import xlrd

from procurement.legacy.models import FileStatus, Issue, ParseOptions
from procurement.legacy.parsers.base import TEXT_SAMPLE_CHARS, ParseResult, build_record
from procurement.legacy.parsers.header import (
    DEFAULT_SCAN_ROWS,
    HeaderScore,
    RowBuffer,
    SourceRow,
)

PARSER_NAME = "legacy-xls"
PARSER_VERSION = "1.0.0"
SAMPLE_ROWS_PER_SHEET = 12
SHEET_VISIBLE = 0


def _text(book: Any, cell_type: int, value: Any) -> tuple[str | None, str]:
    """Return (text, kind) for one xlrd cell."""
    if cell_type in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
        return None, "empty"
    if cell_type == xlrd.XL_CELL_BOOLEAN:
        return ("TRUE" if value else "FALSE"), "bool"
    if cell_type == xlrd.XL_CELL_NUMBER:
        number = Decimal(repr(float(value)))
        if number == number.to_integral_value():
            return str(int(number)), "int"
        return format(number, "f"), "float"
    if cell_type == xlrd.XL_CELL_DATE:
        try:
            return xlrd.xldate_as_datetime(float(value), book.datemode).isoformat(), "datetime"
        except (ValueError, OverflowError, xlrd.XLDateError):
            return repr(value), "float"
    if cell_type == xlrd.XL_CELL_ERROR:
        return f"#ERR{int(value)}", "str"
    return str(value), "str"


class XlsParser:
    """Reads visible sheets of a legacy workbook, one table per sheet.

    ``header_score`` behaves exactly as in :class:`XlsxParser`: when given, the header row is
    detected inside the first ``scan_rows`` non-empty rows of each sheet.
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
            book = xlrd.open_workbook(str(path), on_demand=True)
        except Exception as exc:
            result.status = FileStatus.FAILED
            result.errors.append(
                Issue(code="XLS_UNREADABLE", message=f"cannot open workbook ({type(exc).__name__})")
            )
            return result
        ordinal = 0
        sample: list[str] = []

        def emit(table: str, header: list[str], row: SourceRow) -> None:
            nonlocal ordinal
            ordinal += 1
            result.records.append(
                build_record(
                    file_sha256=file_sha256,
                    source_path=source_path,
                    table=table,
                    row=row.row,
                    ordinal=ordinal,
                    headers=header,
                    cells=_fit(row.cells, len(header)),
                    cell_types={
                        header[i]: kind
                        for i, kind in enumerate(row.kinds)
                        if i < len(header) and kind not in ("empty", "str")
                    },
                )
            )

        try:
            for sheet in book.sheets():
                if sheet.visibility != SHEET_VISIBLE:
                    result.errors.append(
                        Issue(
                            code="SHEET_NOT_PROCESSED",
                            severity="warning",
                            message=f"sheet '{sheet.name}' is hidden; skipped",
                        )
                    )
                    continue
                buffer = RowBuffer(self._header_score, self._scan_rows)
                for row_index in range(sheet.nrows):
                    typed = [
                        _text(
                            book,
                            sheet.cell_type(row_index, col),
                            sheet.cell_value(row_index, col),
                        )
                        for col in range(sheet.ncols)
                    ]
                    cells = [text for text, _ in typed]
                    if not any(c is not None and c.strip() for c in cells):
                        result.blank_rows_skipped += 1
                        continue
                    row_number = row_index + 1
                    if len(sample) < SAMPLE_ROWS_PER_SHEET:
                        sample.append(
                            f"[{sheet.name} r{row_number}] " + " | ".join(c for c in cells if c)
                        )
                    for row in buffer.feed(SourceRow(row_number, cells, [k for _, k in typed])):
                        if buffer.header is not None:
                            emit(sheet.name, buffer.header, row)
                for row in buffer.remaining():
                    if buffer.header is not None:
                        emit(sheet.name, buffer.header, row)
                if buffer.header is None:
                    result.errors.append(
                        Issue(
                            code="EMPTY_SHEET",
                            severity="warning",
                            message=f"sheet '{sheet.name}' has no content",
                        )
                    )
                else:
                    result.preamble_rows_skipped += buffer.preamble_rows
                    if buffer.header_row is not None:
                        result.header_rows[sheet.name] = buffer.header_row
                    if not buffer.recognised:
                        result.errors.append(
                            Issue(
                                code="HEADER_NOT_RECOGNIZED",
                                severity="warning",
                                message=f"sheet '{sheet.name}' has no recognised column header; "
                                "the first non-empty row was used as the header.",
                                field=sheet.name,
                            )
                        )
        finally:
            book.release_resources()
        result.text_sample = "\n".join(sample)[:TEXT_SAMPLE_CHARS]
        if result.errors:
            result.status = FileStatus.PARSED_WITH_ERRORS
        return result


def _fit(cells: Sequence[str | None], width: int) -> list[str | None]:
    fitted = list(cells)
    while len(fitted) > width and fitted[-1] is None:
        fitted.pop()
    fitted.extend([None] * (width - len(fitted)))
    return fitted
