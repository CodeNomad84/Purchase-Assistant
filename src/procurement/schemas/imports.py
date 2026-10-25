import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class IssueOut(_Out):
    code: str
    message: str
    field: str | None = None
    severity: Literal["error", "warning"] = "error"


class FileInfo(_Out):
    name: str
    kind: str
    size_bytes: int
    sha256: str
    parser_name: str | None
    parser_version: str | None
    parse_status: str


class ProcessingInfo(_Out):
    """What actually happened to the file. Never claims OCR/LLM extraction that did not run."""

    method: str
    ocr_used: bool
    llm_used: bool
    malware_scan: str


class ParseOptionsOut(_Out):
    encoding: str | None
    delimiter: str | None


class FieldSpec(_Out):
    key: str
    label: str
    required: bool


class PreviewRow(_Out):
    row: int
    sheet: str
    action: Literal["create", "match", "same_product", "duplicate_row", "rejected"]
    status: Literal["accepted", "review", "rejected", "skipped"]
    values: dict[str, str | None]
    flags: list[str]
    candidates: list[str]
    issues: list[IssueOut]


class ImportPreview(_Out):
    file: FileInfo
    processing: ProcessingInfo
    options: ParseOptionsOut
    file_errors: list[IssueOut]
    fields: list[FieldSpec]
    columns: list[str]
    mapping: dict[str, str]
    ambiguous: dict[str, list[str]]
    unmapped_columns: list[str]
    counts: dict[str, int]
    issue_counts: dict[str, int]
    rows: list[PreviewRow]
    rows_truncated: bool
    preview_sha256: str | None
    can_confirm: bool
    requires_acknowledgement: bool


class ImportJobOut(_Out):
    id: uuid.UUID
    status: Literal["preview", "confirmed", "cancelled", "failed"]
    filename: str
    created_at: datetime
    confirmed_at: datetime | None
    duplicate_of_confirmed_import: bool = False
    preview: ImportPreview
    summary: dict[str, int]


class ImportJobListItem(_Out):
    id: uuid.UUID
    status: str
    filename: str
    kind: str
    created_at: datetime
    rows_total: int
    summary: dict[str, int]


class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # canonical field -> source column ("" = unmapped). Omit to keep the current mapping.
    mapping: dict[str, str] | None = None


class ConfirmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preview_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    acknowledge_rejected_rows: bool = False
