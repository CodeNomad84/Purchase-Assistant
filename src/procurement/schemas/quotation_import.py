"""Quotation import job payloads. The file-level pieces are shared with the product import."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from procurement.schemas.imports import (
    FieldSpec,
    FileInfo,
    IssueOut,
    ParseOptionsOut,
    ProcessingInfo,
)


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


Action = Literal["create", "revise", "unchanged", "rejected"]
Status = Literal["accepted", "review", "rejected", "skipped"]


class QuotationImportGroup(_Out):
    """One quotation (all rows sharing request + supplier + quotation reference)."""

    index: int
    inquiry_reference: str
    supplier_name: str
    quotation_reference: str
    action: Action
    status: Status
    currency: str | None
    total_amount: str | None
    previous_total: str | None
    previous_currency: str | None
    existing_revision: int | None
    line_count: int
    rows: list[int]
    issues: list[IssueOut]


class QuotationImportRow(_Out):
    row: int
    sheet: str
    group_index: int | None
    status: Status
    values: dict[str, str | None]
    issues: list[IssueOut]


class QuotationImportPreview(_Out):
    file: FileInfo
    processing: ProcessingInfo
    options: ParseOptionsOut
    file_errors: list[IssueOut]
    fields: list[FieldSpec]
    columns: list[str]
    mapping: dict[str, str]
    ambiguous: dict[str, list[str]]
    unmapped_columns: list[str]
    missing_required: list[str]
    counts: dict[str, int]
    issue_counts: dict[str, int]
    groups: list[QuotationImportGroup]
    groups_truncated: bool
    rows: list[QuotationImportRow]
    rows_truncated: bool
    preview_sha256: str | None
    can_confirm: bool
    requires_acknowledgement: bool  # rejected rows / quotations will be skipped
    requires_revision_acknowledgement: bool  # existing quotations will get a new revision


class QuotationImportJobOut(_Out):
    id: uuid.UUID
    status: Literal["preview", "confirmed", "cancelled", "failed"]
    filename: str
    created_at: datetime
    confirmed_at: datetime | None
    duplicate_of_confirmed_import: bool = False
    preview: QuotationImportPreview
    summary: dict[str, int]


class QuotationConfirmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preview_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    acknowledge_rejected: bool = False
    acknowledge_revisions: bool = False
