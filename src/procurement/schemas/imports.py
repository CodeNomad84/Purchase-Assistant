import uuid
from datetime import datetime
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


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


# --------------------------------------------------------------------------- smart detection
DocType = Literal["product_catalog", "supplier_quotation", "customer_request", "unknown"]


class DetectedLine(_Out):
    """One reading of a source row. Values are the document's own text, never normalised money."""

    line: int
    table: str
    row: int
    name: str | None
    product_code: str | None
    description: str | None
    manufacturer: str | None
    unit: str | None
    quantity: str | None
    unit_price: str | None
    currency: str | None
    lead_time_days: str | None
    quoted_on: str | None
    # Recomputed as quantity x unit price (4-place money) when both are readable; the document's
    # printed total is only kept when it cannot be recomputed. ``needs_review`` says a human has to
    # look at the row before it is imported.
    total_price: str | None = None
    needs_review: bool = False
    fields_detected: list[str]
    confidence: float


class DetectionMetadata(_Out):
    """Header information read from the document's preamble or from the model (labelled as such)."""

    title: str | None
    document_number: str | None
    document_date: str | None
    supplier_name: str | None
    customer_name: str | None
    currency: str | None
    source: Literal["document", "ai", "merged"] = "document"


class AiTrace(_Out):
    """Model/provider provenance for one reading (CLAUDE.md §5). Never a proof of correctness."""

    provider: str
    model: str
    prompt_version: str
    schema_version: str
    outcome: Literal["accepted", "rejected", "unavailable", "not_configured"]
    error: str | None = None


class DocDetection(_Out):
    filename: str
    kind: str
    sha256: str
    size_bytes: int
    parser_name: str | None
    parser_version: str | None
    doc_type: DocType
    confidence: float
    method: Literal["ai", "rules"]
    reasons: list[str]
    metadata: DetectionMetadata
    columns: list[str]
    mapping: dict[str, str]
    header_row: int | None
    preamble_rows_skipped: int
    lines: list[DetectedLine]
    lines_truncated: bool
    counts: dict[str, int]
    # Preview only, from the amounts the document itself prints; the authoritative totals are
    # recomputed by the import/quote pipeline after confirmation.
    estimated_total: str | None = None
    issues: list[IssueOut]
    text_excerpt: str
    ai: AiTrace | None = None


class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # canonical field -> source column ("" = unmapped). Omit to keep the current mapping.
    mapping: dict[str, str] | None = None


# A reviewer cannot meaningfully approve more rows than the import pipeline accepts in one file.
MAX_REVIEWED_LINES: Final = 500
_MAX_TEXT: Final = 2000


class DetectionLineIn(BaseModel):
    """One row exactly as the reviewer approved it (read by the model, a parser, or typed by hand).

    Every value is optional: the reviewer may clear a cell the reader got wrong. The server
    re-validates all of them (money, currency, quantity, units) through the row pipeline, so an
    edited payload is never trusted - and never rejected merely because a cell is empty.
    """

    model_config = ConfigDict(extra="forbid")

    product_name: str | None = Field(default=None, max_length=300)
    technical_spec: str | None = Field(default=None, max_length=_MAX_TEXT)
    maker_brand: str | None = Field(default=None, max_length=200)
    part_number: str | None = Field(default=None, max_length=120)
    # A priced row must name an existing supplier (imports never create suppliers), so the reviewer
    # is shown this cell prefilled from the document header and can correct or clear it.
    supplier_name: str | None = Field(default=None, max_length=200)
    quantity: str | None = Field(default=None, max_length=40)
    unit: str | None = Field(default=None, max_length=40)
    unit_price: str | None = Field(default=None, max_length=40)
    total_price: str | None = Field(default=None, max_length=40)
    currency: str | None = Field(default=None, max_length=12)

    @field_validator("*", mode="before")
    @classmethod
    def _cell_text(cls, value: object) -> str | None:
        """Blank cells are absent cells. Numbers arrive as JSON numbers from some clients."""
        if value is None or isinstance(value, bool):
            return None
        text = value if isinstance(value, str) else str(value)
        cleaned = " ".join(text.replace("\u200c", " ").split())
        return cleaned or None


class DetectionCommitRequest(BaseModel):
    """The reviewed rows, tied to the exact file they were read from."""

    model_config = ConfigDict(extra="forbid")

    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    lines: list[DetectionLineIn] = Field(min_length=1, max_length=MAX_REVIEWED_LINES)
    # Rows that cannot be imported (no name, no readable price, unknown supplier) are refused until
    # the reviewer says they know some will be skipped - the same rule the preview path applies.
    acknowledge_skipped: bool = False


class ConfirmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preview_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    acknowledge_rejected_rows: bool = False
