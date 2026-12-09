"""Word (``.docx``) reader: the tables are the data, the paragraphs are the context.

Purchasing documents that arrive as Word files are usually a letterhead plus one or more tables of
items. Each table is parsed as its own table (``table1``, ``table2``, ...) with the same header
detection as the spreadsheets; the paragraphs and the preamble rows go into ``text_sample`` so a
configured extractor can read the supplier, the reference and the terms that live outside the grid.
"""

from pathlib import Path
from typing import Any

from docx import Document

from procurement.legacy.models import FileStatus, Issue, ParseOptions
from procurement.legacy.parsers.base import TEXT_SAMPLE_CHARS, ParseResult, build_record
from procurement.legacy.parsers.header import (
    DEFAULT_SCAN_ROWS,
    HeaderScore,
    RowBuffer,
    SourceRow,
)

PARSER_NAME = "legacy-docx"
PARSER_VERSION = "1.0.0"
SAMPLE_PARAGRAPHS = 40
SAMPLE_ROWS_PER_TABLE = 8


class DocxParser:
    """Reads the tables of a Word document, one table per ``w:tbl``."""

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
            document = Document(str(path))
        except Exception as exc:
            result.status = FileStatus.FAILED
            result.errors.append(
                Issue(
                    code="DOCX_UNREADABLE",
                    message=f"cannot open document ({type(exc).__name__})",
                )
            )
            return result
        ordinal = 0
        paragraphs = document.paragraphs[:SAMPLE_PARAGRAPHS]
        sample: list[str] = [text for text in (_clean(p.text) for p in paragraphs) if text]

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
                    cells=row.cells,
                )
            )

        for index, table in enumerate(document.tables, start=1):
            name = f"table{index}"
            buffer = RowBuffer(self._header_score, self._scan_rows)
            sampled = 0
            for row_number, row in enumerate(table.rows, start=1):
                cells = [_clean(cell.text) for cell in row.cells]
                if not any(c for c in cells):
                    result.blank_rows_skipped += 1
                    continue
                if sampled < SAMPLE_ROWS_PER_TABLE:
                    sampled += 1
                    sample.append(f"[{name} r{row_number}] " + " | ".join(c for c in cells if c))
                for source_row in buffer.feed(SourceRow(row_number, cells)):
                    if buffer.header is not None:
                        emit(name, buffer.header, source_row)
            for source_row in buffer.remaining():
                if buffer.header is not None:
                    emit(name, buffer.header, source_row)
            if buffer.header is None:
                result.errors.append(
                    Issue(
                        code="EMPTY_TABLE",
                        severity="warning",
                        message=f"'{name}' has no content",
                    )
                )
            else:
                result.preamble_rows_skipped += buffer.preamble_rows
                if buffer.header_row is not None:
                    result.header_rows[name] = buffer.header_row
                if not buffer.recognised:
                    result.errors.append(
                        Issue(
                            code="HEADER_NOT_RECOGNIZED",
                            severity="warning",
                            message=f"'{name}' has no recognised column header; the first "
                            "non-empty row was used as the header.",
                            field=name,
                        )
                    )
        result.text_sample = "\n".join(sample)[:TEXT_SAMPLE_CHARS]
        if not document.tables:
            result.errors.append(
                Issue(
                    code="NO_TABLES",
                    severity="warning",
                    message="the document has no tables; only its text could be read",
                )
            )
        if result.errors:
            result.status = FileStatus.PARSED_WITH_ERRORS
        return result


def _clean(value: Any) -> str:
    """Word cells often carry non-breaking spaces and stray paragraph breaks."""
    return " ".join(str(value).replace("\u00a0", " ").split())
