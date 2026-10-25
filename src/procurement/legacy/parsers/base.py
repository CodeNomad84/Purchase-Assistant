from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from procurement.legacy.models import FileStatus, Issue, ParseOptions, RawRecord, idempotency_key

NUL = "\x00"
REPLACEMENT = "�"


@dataclass
class ParseResult:
    parser_name: str
    parser_version: str
    status: FileStatus
    records: list[RawRecord] = field(default_factory=list)
    errors: list[Issue] = field(default_factory=list)
    blank_rows_skipped: int = 0


class FileParser(Protocol):
    def parse(
        self, path: Path, *, file_sha256: str, source_path: str, options: ParseOptions
    ) -> ParseResult: ...


def clean_cell(text: str) -> tuple[str, bool]:
    """NUL bytes cannot be stored in PostgreSQL text/JSONB; replace and report so the record is
    quarantined instead of the import failing later."""
    if NUL in text:
        return text.replace(NUL, REPLACEMENT), True
    return text, False


def build_record(
    *,
    file_sha256: str,
    source_path: str,
    table: str,
    row: int,
    ordinal: int,
    headers: Sequence[str],
    cells: Sequence[str | None],
    cell_types: dict[str, str] | None = None,
    extra_issues: Sequence[Issue] = (),
) -> RawRecord:
    """Zip cells onto headers, preserving everything. Width mismatches become parse issues and
    the surplus cells are kept under ``__extra_N`` keys - nothing is dropped."""
    issues = list(extra_issues)
    raw: dict[str, str | None] = {}
    for index, header in enumerate(headers):
        value = cells[index] if index < len(cells) else None
        if value is not None:
            value, had_nul = clean_cell(value)
            if had_nul:
                issues.append(
                    Issue(
                        code="INVALID_CONTROL_CHARACTER",
                        field=header,
                        message="NUL character replaced with U+FFFD",
                    )
                )
        raw[header] = value
    if len(cells) > len(headers):
        for offset, value in enumerate(cells[len(headers) :], start=1):
            raw[f"__extra_{offset}"] = None if value is None else clean_cell(value)[0]
    if len(cells) != len(headers):
        issues.append(
            Issue(
                code="ROW_WIDTH_MISMATCH",
                message=f"row has {len(cells)} cells but header has {len(headers)} columns",
            )
        )
    return RawRecord(
        idempotency_key=idempotency_key(file_sha256, table, row),
        file_sha256=file_sha256,
        source_path=source_path,
        table=table,
        row=row,
        ordinal=ordinal,
        raw_fields=raw,
        cell_types=cell_types or {},
        parse_issues=issues,
    )
