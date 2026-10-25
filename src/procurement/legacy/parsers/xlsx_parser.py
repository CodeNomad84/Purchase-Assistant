from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Any

from openpyxl import load_workbook

from procurement.legacy.columns import unique_headers
from procurement.legacy.models import FileStatus, Issue, ParseOptions
from procurement.legacy.parsers.base import ParseResult, build_record

PARSER_NAME = "legacy-xlsx"
PARSER_VERSION = "1.0.0"
EXCEL_ERRORS = frozenset({"#DIV/0!", "#N/A", "#NAME?", "#NULL!", "#NUM!", "#REF!", "#VALUE!"})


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
    """Reads visible sheets using cached values (data_only). The first non-empty row of each
    sheet is its header."""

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
                headers: list[str] | None = None
                for row_number, values in enumerate(sheet.iter_rows(values_only=True), start=1):
                    typed = [_cell(v) for v in values]
                    cells = [t for t, _ in typed]
                    if not any(c is not None and c.strip() for c in cells):
                        result.blank_rows_skipped += 1
                        continue
                    if headers is None:
                        headers = unique_headers(cells)
                        continue
                    ordinal += 1
                    issues = [
                        Issue(
                            code="CELL_ERROR",
                            field=headers[i] if i < len(headers) else None,
                            message=f"spreadsheet error value {cells[i]}",
                        )
                        for i in range(len(cells))
                        if cells[i] in EXCEL_ERRORS
                    ]
                    result.records.append(
                        build_record(
                            file_sha256=file_sha256,
                            source_path=source_path,
                            table=sheet.title,
                            row=row_number,
                            ordinal=ordinal,
                            headers=headers,
                            cells=_fit_width(cells, len(headers)),
                            cell_types={
                                headers[i]: kind
                                for i, (_, kind) in enumerate(typed)
                                if i < len(headers) and kind not in ("empty", "str")
                            },
                            extra_issues=issues,
                        )
                    )
                if headers is None:
                    result.errors.append(
                        Issue(
                            code="EMPTY_SHEET",
                            severity="warning",
                            message=f"sheet '{sheet.title}' has no content",
                        )
                    )
        finally:
            workbook.close()
        if result.errors:
            result.status = FileStatus.PARSED_WITH_ERRORS
        return result


def _fit_width(cells: list[str | None], width: int) -> list[str | None]:
    """Spreadsheet rows are ragged: trailing empty cells may be absent or padded to the sheet's
    used width. Equalise those, but keep populated surplus cells so they surface as a width
    mismatch instead of being dropped."""
    fitted = list(cells)
    while len(fitted) > width and fitted[-1] is None:
        fitted.pop()
    fitted.extend([None] * (width - len(fitted)))
    return fitted
