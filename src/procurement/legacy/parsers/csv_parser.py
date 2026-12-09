import csv
import io
from pathlib import Path

from procurement.legacy.models import FileStatus, Issue, ParseOptions, RawRecord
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

PARSER_NAME = "legacy-csv"
PARSER_VERSION = "1.1.0"
MAX_FIELD_BYTES = 1_000_000
HEADER_NOT_RECOGNIZED = Issue(
    code="HEADER_NOT_RECOGNIZED",
    severity="warning",
    message="No recognised column header was found in the first rows; the first non-empty row "
    "was used as the header.",
)


class CsvParser:
    """CSV with an explicit encoding and delimiter. Decoding is strict: a wrong encoding fails the
    file with a clear error instead of producing mojibake.

    ``header_score`` (optional) enables header-row detection across the first ``scan_rows``
    non-empty rows, for files that start with a title or an address block.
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
            text = path.read_bytes().decode(options.encoding, errors="strict")
        except UnicodeDecodeError as exc:
            result.status = FileStatus.FAILED
            result.errors.append(
                Issue(
                    code="ENCODING_ERROR",
                    message=f"cannot decode as {options.encoding} at byte {exc.start}",
                )
            )
            return result
        except LookupError:
            result.status = FileStatus.FAILED
            result.errors.append(
                Issue(code="ENCODING_UNKNOWN", message=f"unknown encoding {options.encoding!r}")
            )
            return result

        result.text_sample = text[:TEXT_SAMPLE_CHARS]
        csv.field_size_limit(MAX_FIELD_BYTES)
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=options.delimiter, strict=True)
        buffer = RowBuffer(self._header_score, self._scan_rows)
        ordinal = 0
        row_number = 0

        def emit(row: SourceRow) -> None:
            nonlocal ordinal
            ordinal += 1
            assert buffer.header is not None
            result.records.append(
                build_record(
                    file_sha256=file_sha256,
                    source_path=source_path,
                    table="csv",
                    row=row.row,
                    ordinal=ordinal,
                    headers=buffer.header,
                    cells=row.cells,
                )
            )

        try:
            for cells in reader:
                row_number += 1
                if not any(c.strip() for c in cells):
                    result.blank_rows_skipped += 1
                    continue
                for row in buffer.feed(SourceRow(row_number, cells)):
                    emit(row)
        except csv.Error as exc:
            # The remainder of the file cannot be trusted; keep what was read, flag the stop point.
            for row in buffer.remaining():
                emit(row)
            row_number += 1
            ordinal += 1
            result.status = FileStatus.PARSED_WITH_ERRORS
            result.errors.append(
                Issue(code="CSV_PARSE_ERROR", message=f"parsing stopped at row {row_number}: {exc}")
            )
            result.records.append(
                _malformed_marker(file_sha256, source_path, row_number, ordinal, str(exc))
            )
        for row in buffer.remaining():
            emit(row)
        if buffer.header is None:
            result.status = FileStatus.FAILED
            result.errors.append(Issue(code="EMPTY_FILE", message="no header row found"))
            return result
        result.preamble_rows_skipped = buffer.preamble_rows
        if buffer.header_row is not None:
            result.header_rows["csv"] = buffer.header_row
        if not buffer.recognised:
            result.errors.append(HEADER_NOT_RECOGNIZED)
            if result.status is FileStatus.PARSED:
                result.status = FileStatus.PARSED_WITH_ERRORS
        return result


def _malformed_marker(sha: str, source_path: str, row: int, ordinal: int, detail: str) -> RawRecord:
    return build_record(
        file_sha256=sha,
        source_path=source_path,
        table="csv",
        row=row,
        ordinal=ordinal,
        headers=[],
        cells=[],
        extra_issues=[Issue(code="CSV_PARSE_ERROR", message=detail)],
    )
