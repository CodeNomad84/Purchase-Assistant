"""Typed artifacts exchanged between legacy-pipeline stages (all serialised as JSON/JSONL)."""

import hashlib
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

MANIFEST_SCHEMA_VERSION = "legacy-manifest/1"
RECORD_KEY_VERSION = "legacy-record-v1"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class FileKind(StrEnum):
    CSV = "csv"
    XLSX = "xlsx"
    XLS = "xls"  # legacy binary Excel workbook (read-only, via xlrd)
    DOCX = "docx"
    PDF = "pdf"
    # A scanned/photographed document (PNG/JPEG): there is no text to parse deterministically and
    # no OCR provider is configured, so it can only be read by a configured vision model.
    IMAGE = "image"
    UNSUPPORTED = "unsupported"


class FileStatus(StrEnum):
    PENDING = "pending"
    PARSED = "parsed"
    PARSED_WITH_ERRORS = "parsed_with_errors"
    OCR_REQUIRED = "ocr_required"
    UNSUPPORTED = "unsupported"
    FAILED = "failed"
    DUPLICATE_FILE = "duplicate_file"


class Issue(Strict):
    code: str
    message: str
    field: str | None = None
    severity: Literal["error", "warning"] = "error"


class ParseOptions(Strict):
    encoding: str = "utf-8-sig"
    delimiter: str = Field(default=",", min_length=1, max_length=1)


class ManifestFile(Strict):
    source_path: str  # POSIX path relative to the manifest's source_root; the stable identifier
    sha256: str
    size_bytes: int
    kind: FileKind
    media_type: str
    parser_name: str | None = None
    parser_version: str | None = None
    status: FileStatus = FileStatus.PENDING
    errors: list[Issue] = []
    record_count: int = 0
    blank_rows_skipped: int = 0
    duplicate_of: str | None = None  # source_path of the first file with identical content


class Manifest(Strict):
    schema_version: str = MANIFEST_SCHEMA_VERSION
    generated_at: datetime
    source_root: str
    options: ParseOptions
    files: list[ManifestFile]


def idempotency_key(file_sha256: str, table: str, row: int) -> str:
    """Stable per-record key: depends only on file *content* and the record's position in it.

    Path-independent on purpose: the same file arriving under another name or folder produces
    the same keys, so it is detected as a duplicate rather than imported twice.
    """
    material = "\x1f".join((RECORD_KEY_VERSION, file_sha256, table, str(row)))
    return hashlib.sha256(material.encode()).hexdigest()


class RawRecord(Strict):
    """A source observation exactly as read (strings), with provenance. Never normalized."""

    idempotency_key: str
    file_sha256: str
    source_path: str
    table: str  # sheet name, "csv", or "page3-table1"
    row: int  # 1-based row within the table (header row = 1)
    ordinal: int  # 1-based position of this record within the file
    raw_fields: dict[str, str | None]
    cell_types: dict[str, str] = {}
    parse_issues: list[Issue] = []


class NormalizedLine(Strict):
    inquiry_reference: str
    line_number: int
    line_number_derived: bool
    description: str
    quantity: Decimal
    unit: str | None
    target_unit_price: Decimal | None
    currency: str | None
    needed_by: date | None
    supplier_name: str | None


class ValidatedRecord(Strict):
    record: RawRecord
    status: Literal["valid", "quarantined"]
    normalized: NormalizedLine | None
    issues: list[Issue]
