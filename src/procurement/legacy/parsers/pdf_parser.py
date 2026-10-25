from collections.abc import Callable, Sequence
from pathlib import Path

import pdfplumber

from procurement.legacy.columns import map_headers, unique_headers
from procurement.legacy.models import FileStatus, Issue, ParseOptions
from procurement.legacy.parsers.base import ParseResult, build_record
from procurement.legacy.parsers.ocr import OcrProvider

PARSER_NAME = "legacy-pdf-text"
PARSER_VERSION = "1.0.0"
MIN_TEXT_CHARS_PER_PAGE = 10  # fewer extractable characters => treat the page as an image/scan
MIN_RECOGNISED_HEADERS = 2


class PdfParser:
    """Text-layer PDFs: tables are extracted deterministically with pdfplumber.

    * No text layer on any page  -> status ``ocr_required`` (or OCR via the injected provider).
    * Text but no table structure -> status ``unsupported`` (free-text extraction is out of scope).
    """

    def __init__(
        self,
        ocr: OcrProvider | None = None,
        header_score: Callable[[Sequence[str]], int] | None = None,
    ) -> None:
        self._ocr = ocr
        # Number of recognised column headers in a candidate header row. Defaults to the legacy
        # (inquiry-line) vocabulary; other importers inject their own.
        self._header_score = header_score or _legacy_header_score

    def parse(
        self, path: Path, *, file_sha256: str, source_path: str, options: ParseOptions
    ) -> ParseResult:
        name = PARSER_NAME if self._ocr is None else f"{PARSER_NAME}+{self._ocr.name}"
        version = PARSER_VERSION if self._ocr is None else f"{PARSER_VERSION}+{self._ocr.version}"
        result = ParseResult(name, version, FileStatus.PARSED)
        try:
            with pdfplumber.open(path) as pdf:
                tables_by_page: list[tuple[int, list[list[list[str | None]]]]] = []
                scanned_pages: list[int] = []
                for number, page in enumerate(pdf.pages, start=1):
                    text = page.extract_text() or ""
                    if len(text.strip()) < MIN_TEXT_CHARS_PER_PAGE:
                        scanned_pages.append(number)
                    else:
                        tables_by_page.append((number, _clean_tables(page.extract_tables())))
                page_count = len(pdf.pages)
        except Exception as exc:
            result.status = FileStatus.FAILED
            result.errors.append(
                Issue(code="PDF_UNREADABLE", message=f"cannot read PDF ({type(exc).__name__})")
            )
            return result

        if page_count == 0:
            result.status = FileStatus.FAILED
            result.errors.append(Issue(code="EMPTY_FILE", message="PDF has no pages"))
            return result

        ocr_tables: list[tuple[int, list[list[list[str | None]]]]] = []
        if scanned_pages:
            if self._ocr is None:
                severity = "error" if len(scanned_pages) == page_count else "warning"
                result.errors.append(
                    Issue(
                        code="OCR_REQUIRED",
                        severity=severity,
                        message=f"no text layer on page(s) {scanned_pages}; configure an OCR "
                        "provider to process them",
                    )
                )
                if len(scanned_pages) == page_count:
                    result.status = FileStatus.OCR_REQUIRED
                    return result
            else:
                found = self._ocr.extract_tables(path, scanned_pages)
                for ocr_table in found.tables:
                    ocr_tables.append((ocr_table.page, [_clean_rows(ocr_table.rows)]))
                result.errors.append(
                    Issue(
                        code="OCR_DERIVED",
                        severity="warning",
                        message=f"page(s) {scanned_pages} read via OCR provider {self._ocr.name}",
                    )
                )

        ordinal = 0
        previous_headers: list[str] | None = None
        any_table = False
        for page_number, tables in sorted([*tables_by_page, *ocr_tables], key=lambda item: item[0]):
            ocr_page = page_number in scanned_pages
            for table_index, rows in enumerate(tables, start=1):
                if not rows:
                    continue
                any_table = True
                table_id = f"page{page_number}-table{table_index}"
                headers, data_rows, first_data_row, header_found = _split_header(
                    rows, previous_headers, self._header_score
                )
                if header_found:
                    previous_headers = headers
                for offset, cells in enumerate(data_rows):
                    ordinal += 1
                    issues = []
                    if not header_found:
                        issues.append(
                            Issue(
                                code="TABLE_HEADER_NOT_FOUND",
                                message=f"{table_id} has no recognisable header row",
                            )
                        )
                    if ocr_page:
                        issues.append(
                            Issue(
                                code="OCR_DERIVED",
                                severity="warning",
                                message="value read via OCR; verify against the source",
                            )
                        )
                    result.records.append(
                        build_record(
                            file_sha256=file_sha256,
                            source_path=source_path,
                            table=table_id,
                            row=first_data_row + offset,
                            ordinal=ordinal,
                            headers=headers,
                            cells=cells,
                            extra_issues=issues,
                        )
                    )
        if not any_table:
            result.status = FileStatus.UNSUPPORTED
            result.errors.append(
                Issue(
                    code="PDF_NO_TABLES",
                    message="text layer present but no table structure found; free-text "
                    "extraction is not supported by the legacy pipeline",
                )
            )
        elif any(e.severity == "warning" or e.code == "OCR_REQUIRED" for e in result.errors):
            result.status = FileStatus.PARSED_WITH_ERRORS
        return result


def _clean_rows(rows: Sequence[Sequence[str | None]]) -> list[list[str | None]]:
    cleaned: list[list[str | None]] = []
    for row in rows:
        cells = [None if c is None else " ".join(c.split()) for c in row]
        if any(c for c in cells):
            cleaned.append(cells)
    return cleaned


def _clean_tables(tables: list[list[list[str | None]]]) -> list[list[list[str | None]]]:
    return [_clean_rows(t) for t in tables]


def _legacy_header_score(headers: Sequence[str]) -> int:
    return map_headers(headers).recognized_count


def _split_header(
    rows: list[list[str | None]],
    previous_headers: list[str] | None,
    header_score: Callable[[Sequence[str]], int],
) -> tuple[list[str], list[list[str | None]], int, bool]:
    """Return (headers, data rows, 1-based row number of the first data row, header found)."""
    candidate = unique_headers(rows[0])
    if header_score(candidate) >= MIN_RECOGNISED_HEADERS:
        return candidate, rows[1:], 2, True
    if previous_headers is not None and len(previous_headers) == len(rows[0]):
        return previous_headers, rows, 1, True  # continuation table without its own header
    return unique_headers([None] * len(rows[0])), rows, 1, False
