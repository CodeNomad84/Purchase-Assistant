"""Quotation import workflow: upload -> preview (re-computable) -> confirm | cancel.

Reuses the product import's upload hardening (size/signature limits, malware scan, content-
addressed private storage, duplicate-file detection) and job lifecycle. Nothing touches quotation
tables before ``confirm``. Confirm re-parses the stored file, re-plans against current data under a
per-organization lock, refuses a stale preview, and persists every quotation in ONE transaction
through QuotationService - the same code manual entry uses - so it is all-or-nothing and
idempotent (a second confirm of the same job returns the first result).
"""

import asyncio
import logging
import uuid
from collections import Counter
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from procurement.api.deps import Principal
from procurement.core.clock import utcnow
from procurement.core.config import Settings
from procurement.core.errors import AppError, ErrorCode
from procurement.core.text import normalize_name
from procurement.legacy.models import FileKind, Issue, ParseOptions, RawRecord
from procurement.legacy.normalize import load_unit_aliases
from procurement.legacy.parsers.base import ParseResult
from procurement.models import (
    AuditLog,
    ImportJob,
    Inquiry,
    LineItem,
    Quote,
    QuoteRevision,
    SourceDocument,
    Supplier,
)
from procurement.models.enums import DocumentStatus, ImportJobStatus
from procurement.schemas.imports import (
    FieldSpec,
    FileInfo,
    ImportJobListItem,
    IssueOut,
    ParseOptionsOut,
    ProcessingInfo,
)
from procurement.schemas.quotation import QuotationContent, QuotationCreate, QuotationRevise
from procurement.schemas.quotation_import import (
    QuotationConfirmRequest,
    QuotationImportGroup,
    QuotationImportJobOut,
    QuotationImportPreview,
    QuotationImportRow,
)
from procurement.services.imports import quotation_mapping as qm
from procurement.services.imports.files import (
    MEDIA_TYPES,
    FileStorage,
    MalwareScanner,
    detect_csv_options,
    kind_for,
    safe_display_name,
)
from procurement.services.imports.quotation_plan import (
    InquirySnap,
    QuotationImportPlan,
    QuotationSnapshot,
    QuoteSnap,
    SupplierSnap,
    plan_quotation_import,
)
from procurement.services.imports.quotation_rows import (
    QuotationRowResult,
    normalize_quotation_row,
)
from procurement.services.imports.service import (
    _DOC_STATUS,
    _PARSE_FAILURES,
    PREVIEW_ROW_LIMIT,
    parse_file,
)
from procurement.services.quotation.domain import InquiryLineRef
from procurement.services.quotation.service import QuotationService, revision_draft

logger = logging.getLogger(__name__)

TARGET = "quotations"
MANAGE = "quote.manage"
_DISPLAY_FIELDS = (
    "inquiry_reference",
    "supplier_name",
    "quotation_reference",
    "line_number",
    "quantity",
    "unit",
    "unit_price",
    "currency",
)


@dataclass
class Analysis:
    parse: ParseResult
    kind: FileKind
    options: ParseOptions
    columns: list[str]
    mapping: dict[str, str]
    ambiguous: dict[str, list[str]]
    results: list[QuotationRowResult]
    plan: QuotationImportPlan
    file_errors: list[Issue]
    failed: bool
    missing: list[str]


class QuotationImportService:
    def __init__(
        self,
        session: AsyncSession,
        principal: Principal,
        settings: Settings,
        storage: FileStorage,
        scanner: MalwareScanner,
    ) -> None:
        self._s = session
        self._p = principal
        self._settings = settings
        self._storage = storage
        self._scanner = scanner
        self._org = principal.organization_id

    # ------------------------------------------------------------------ queries
    async def list_jobs(self) -> list[ImportJobListItem]:
        self._p.require(MANAGE)
        rows = (
            await self._s.execute(
                select(ImportJob, SourceDocument)
                .join(
                    SourceDocument,
                    (SourceDocument.organization_id == ImportJob.organization_id)
                    & (SourceDocument.id == ImportJob.source_document_id),
                )
                .where(ImportJob.organization_id == self._org, ImportJob.target == TARGET)
                .order_by(ImportJob.created_at.desc())
                .limit(50)
            )
        ).all()
        items = []
        for job, doc in rows:
            counts = job.preview.get("counts", {}) if job.preview else {}
            items.append(
                ImportJobListItem(
                    id=job.id,
                    status=job.status.value,
                    filename=doc.origin_ref,
                    kind=job.preview.get("file", {}).get("kind", "") if job.preview else "",
                    created_at=job.created_at,
                    rows_total=int(counts.get("rows_total", 0)),
                    summary={k: int(v) for k, v in job.summary.items()},
                )
            )
        return items

    async def get(self, job_id: uuid.UUID) -> QuotationImportJobOut:
        self._p.require(MANAGE)
        job, doc = await self._load(job_id)
        return self._out(job, doc)

    # ------------------------------------------------------------------ upload
    async def upload(
        self, filename: str, chunks: AsyncIterator[bytes], encoding: str | None
    ) -> QuotationImportJobOut:
        self._p.require(MANAGE)
        kind = kind_for(filename)
        if kind is FileKind.PDF:
            raise AppError(
                ErrorCode.UNSUPPORTED_FILE_TYPE,
                "Quotation import accepts CSV and XLSX files. PDF quotations are not extracted "
                "automatically; enter them manually.",
            )
        display = safe_display_name(filename)
        scan_result: list[str] = []

        async def scan_temp(tmp: Path) -> None:
            scan_result.append(await self._scanner.scan(tmp))

        try:
            stored, path = await self._storage.save(
                self._org, chunks, kind, self._settings.max_upload_bytes, inspect=scan_temp
            )
        except AppError as exc:
            if exc.code in (ErrorCode.MALWARE_DETECTED, ErrorCode.MALWARE_SCAN_UNAVAILABLE):
                await self._audit_rejected_upload(display, exc)
            raise
        scan = scan_result[0] if scan_result else "not_configured"

        doc = await self._find_document(stored.sha256)
        if doc is not None:
            latest = await self._latest_job(doc.id)
            if latest is not None and latest.status is ImportJobStatus.CONFIRMED:
                logger.info("duplicate upload of confirmed import", extra={"job": str(latest.id)})
                return self._out(latest, doc, duplicate=True)
        else:
            doc = SourceDocument(
                organization_id=self._org,
                origin_ref=display,
                storage_uri=stored.uri,
                media_type=MEDIA_TYPES[kind],
                sha256=stored.sha256,
                size_bytes=stored.size_bytes,
                status=DocumentStatus.REGISTERED,
            )
            self._s.add(doc)
            try:
                await self._s.flush()
            except IntegrityError:  # concurrent upload of the identical file
                await self._s.rollback()
                doc = await self._find_document(stored.sha256)
                if doc is None:
                    raise
        options = detect_csv_options(path, encoding) if kind is FileKind.CSV else ParseOptions()
        job = ImportJob(
            organization_id=self._org,
            source_document_id=doc.id,
            status=ImportJobStatus.PREVIEW,
            target=TARGET,
            column_mapping={"fields": {}, "options": options.model_dump()},
            created_by_user_id=self._p.user_id,
        )
        self._s.add(job)
        await self._s.flush()
        analysis = await self._analyze(doc, path, kind, options, None)
        self._apply_analysis(job, doc, analysis, scan)
        self._s.add(
            self._audit(
                "quotation_import.uploaded",
                job.id,
                {"kind": kind.value, "size_bytes": stored.size_bytes, "status": job.status},
            )
        )
        await self._s.commit()
        return self._out(job, doc)

    # ------------------------------------------------------------------ preview / cancel
    async def preview(
        self, job_id: uuid.UUID, new_mapping: dict[str, str] | None
    ) -> QuotationImportJobOut:
        self._p.require(MANAGE)
        job, doc = await self._load(job_id)
        self._require_state(job, ImportJobStatus.PREVIEW)
        kind = FileKind(job.preview["file"]["kind"])
        options = ParseOptions(**job.column_mapping["options"])
        override = new_mapping if new_mapping is not None else job.column_mapping["fields"] or None
        analysis = await self._analyze(doc, self._path(doc), kind, options, override)
        self._apply_analysis(job, doc, analysis, job.preview["processing"]["malware_scan"])
        await self._s.commit()
        return self._out(job, doc)

    async def cancel(self, job_id: uuid.UUID) -> QuotationImportJobOut:
        self._p.require(MANAGE)
        job, doc = await self._load(job_id, lock=True)
        if job.status is ImportJobStatus.CANCELLED:
            return self._out(job, doc)
        self._require_state(job, ImportJobStatus.PREVIEW, ImportJobStatus.FAILED)
        job.status = ImportJobStatus.CANCELLED
        self._s.add(self._audit("quotation_import.cancelled", job.id, {}))
        await self._s.commit()
        return self._out(job, doc)

    # ------------------------------------------------------------------ confirm
    async def confirm(
        self, job_id: uuid.UUID, body: QuotationConfirmRequest
    ) -> QuotationImportJobOut:
        self._p.require(MANAGE)
        await self._s.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
            {"k": f"quotation-import:{self._org}"},
        )
        job, doc = await self._load(job_id, lock=True)
        if job.status is ImportJobStatus.CONFIRMED:  # idempotent retry
            return self._out(job, doc)
        self._require_state(job, ImportJobStatus.PREVIEW)
        kind = FileKind(job.preview["file"]["kind"])
        options = ParseOptions(**job.column_mapping["options"])
        analysis = await self._analyze(
            doc, self._path(doc), kind, options, job.column_mapping["fields"] or None
        )
        if analysis.failed or analysis.missing:
            raise AppError(ErrorCode.IMPORT_INVALID_STATE, "This file cannot be imported.")
        fingerprint = analysis.plan.fingerprint()
        if fingerprint != body.preview_sha256 or fingerprint != job.preview.get("preview_sha256"):
            raise AppError(
                ErrorCode.IMPORT_PREVIEW_STALE,
                "The preview is out of date (the file mapping, suppliers, requests or existing "
                "quotations changed). Refresh the preview and review it again.",
            )
        counts = analysis.plan.counts()
        skipped = counts["rows_rejected"] + counts["quotations_rejected"]
        if skipped and not body.acknowledge_rejected:
            raise AppError(
                ErrorCode.IMPORT_INVALID_STATE,
                f"{counts['quotations_rejected']} quotation(s) and {counts['rows_rejected']} "
                "row(s) are invalid and will not be imported; acknowledge to continue.",
            )
        if counts["quotations_to_revise"] and not body.acknowledge_revisions:
            raise AppError(
                ErrorCode.IMPORT_INVALID_STATE,
                f"{counts['quotations_to_revise']} existing quotation(s) will receive a new "
                "revision; acknowledge to continue.",
            )
        if not analysis.plan.importable():
            raise AppError(ErrorCode.IMPORT_INVALID_STATE, "There is nothing new to import.")
        try:
            summary = await self._commit_plan(job, doc, analysis)
            job.status = ImportJobStatus.CONFIRMED
            job.confirmed_at = utcnow()
            job.summary = summary
            doc.status = _DOC_STATUS[analysis.parse.status]
            self._s.add(self._audit("quotation_import.confirmed", job.id, summary))
            await self._s.commit()
        except (AppError, IntegrityError) as exc:
            await self._s.rollback()
            logger.warning(
                "quotation import conflict",
                exc_info=exc,
                extra={"job": str(job_id), "error": type(exc).__name__},
            )
            detail = exc.message if isinstance(exc, AppError) else "a concurrent change"
            raise AppError(
                ErrorCode.IMPORT_CONFLICT,
                f"Nothing was imported: {detail}. Refresh the preview and retry.",
            ) from exc
        logger.info("quotation import confirmed", extra={"job": str(job.id), **summary})
        return self._out(job, doc)

    # ------------------------------------------------------------------ internals
    def _audit(self, action: str, job_id: uuid.UUID, details: dict[str, Any]) -> AuditLog:
        return AuditLog(
            organization_id=self._org,
            actor_user_id=self._p.user_id,
            action=action,
            entity_type="import_job",
            entity_id=job_id,
            details=details,
        )

    @staticmethod
    def _require_state(job: ImportJob, *allowed: ImportJobStatus) -> None:
        if job.status not in allowed:
            raise AppError(ErrorCode.IMPORT_INVALID_STATE, f"This import is {job.status.value}.")

    async def _audit_rejected_upload(self, display_name: str, exc: AppError) -> None:
        details: dict[str, str] = {"reason": str(exc.code), "file": display_name}
        signature = getattr(exc.__cause__, "signature", None)
        if isinstance(signature, str):
            details["signature"] = signature
        self._s.add(
            AuditLog(
                organization_id=self._org,
                actor_user_id=self._p.user_id,
                action="quotation_import.upload_rejected",
                entity_type="import_job",
                entity_id=None,
                details=details,
            )
        )
        await self._s.commit()

    def _path(self, doc: SourceDocument) -> Path:
        if doc.storage_uri is None:
            raise AppError(ErrorCode.IMPORT_INVALID_STATE, "The uploaded file is no longer stored.")
        if not doc.storage_uri.startswith(f"{self._org}/"):  # defence in depth: tenant prefix
            raise AppError(ErrorCode.NOT_FOUND, "Import not found.")
        return self._storage.path_for(doc.storage_uri)

    async def _find_document(self, sha: str) -> SourceDocument | None:
        return (
            await self._s.execute(
                select(SourceDocument).where(
                    SourceDocument.organization_id == self._org, SourceDocument.sha256 == sha
                )
            )
        ).scalar_one_or_none()

    async def _latest_job(self, doc_id: uuid.UUID) -> ImportJob | None:
        return (
            await self._s.execute(
                select(ImportJob)
                .where(
                    ImportJob.organization_id == self._org,
                    ImportJob.source_document_id == doc_id,
                    ImportJob.target == TARGET,
                )
                .order_by(ImportJob.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    async def _load(
        self, job_id: uuid.UUID, lock: bool = False
    ) -> tuple[ImportJob, SourceDocument]:
        stmt = select(ImportJob).where(
            ImportJob.organization_id == self._org,
            ImportJob.id == job_id,
            ImportJob.target == TARGET,
        )
        if lock:
            stmt = stmt.with_for_update()
        job = (await self._s.execute(stmt)).scalar_one_or_none()
        if job is None:  # also another tenant's job, or a product import: not revealed
            raise AppError(ErrorCode.NOT_FOUND, "Import not found.")
        doc = (
            await self._s.execute(
                select(SourceDocument).where(
                    SourceDocument.organization_id == self._org,
                    SourceDocument.id == job.source_document_id,
                )
            )
        ).scalar_one()
        return job, doc

    async def _snapshot(self, results: list[QuotationRowResult]) -> QuotationSnapshot:
        org = self._org
        wanted_refs = {r.key[0] for r in results if r.key}
        wanted_suppliers = {r.key[1] for r in results if r.key}
        snap = QuotationSnapshot()
        inquiries = [
            i
            for i in (
                await self._s.execute(select(Inquiry).where(Inquiry.organization_id == org))
            ).scalars()
            if normalize_name(i.reference) in wanted_refs
        ]
        lines: dict[uuid.UUID, list[InquiryLineRef]] = {}
        if inquiries:
            for ln in (
                await self._s.execute(
                    select(LineItem)
                    .where(
                        LineItem.organization_id == org,
                        LineItem.inquiry_id.in_([i.id for i in inquiries]),
                    )
                    .order_by(LineItem.line_number)
                )
            ).scalars():
                lines.setdefault(ln.inquiry_id, []).append(
                    InquiryLineRef(ln.line_number, ln.quantity, ln.unit)
                )
        for i in inquiries:
            snap.inquiries.setdefault(normalize_name(i.reference), []).append(
                InquirySnap(i.id, i.reference, i.status, tuple(lines.get(i.id, [])))
            )
        suppliers = [
            s
            for s in (
                await self._s.execute(select(Supplier).where(Supplier.organization_id == org))
            ).scalars()
        ]
        snap.suppliers = [
            SupplierSnap(s.id, s.name, s.normalized_name, s.status) for s in suppliers
        ]
        relevant_suppliers = [s.id for s in suppliers if s.normalized_name in wanted_suppliers]
        inquiry_ids = [i.id for i in inquiries]
        if relevant_suppliers or inquiry_ids:
            newest = (
                select(
                    QuoteRevision.quote_id.label("quote_id"),
                    func.max(QuoteRevision.revision_number).label("n"),
                )
                .where(QuoteRevision.organization_id == org)
                .group_by(QuoteRevision.quote_id)
                .subquery()
            )
            rows = (
                await self._s.execute(
                    select(Quote, QuoteRevision)
                    .join(newest, newest.c.quote_id == Quote.id)
                    .join(
                        QuoteRevision,
                        (QuoteRevision.organization_id == Quote.organization_id)
                        & (QuoteRevision.quote_id == Quote.id)
                        & (QuoteRevision.revision_number == newest.c.n),
                    )
                    .where(
                        Quote.organization_id == org,
                        (Quote.supplier_id.in_(relevant_suppliers))
                        | (Quote.inquiry_id.in_(inquiry_ids)),
                    )
                )
            ).all()
            snap.quotes = [
                QuoteSnap(
                    id=q.id,
                    inquiry_id=q.inquiry_id,
                    supplier_id=q.supplier_id,
                    reference=q.quotation_reference,
                    status=q.status,
                    latest_revision=rev.revision_number,
                    latest_fingerprint=revision_draft(rev).fingerprint(),
                    latest_total=rev.total_amount,
                    latest_currency=rev.currency,
                )
                for q, rev in rows
            ]
        return snap

    async def _analyze(
        self,
        doc: SourceDocument,
        path: Path,
        kind: FileKind,
        options: ParseOptions,
        mapping_override: dict[str, str] | None,
    ) -> Analysis:
        parse = await asyncio.to_thread(parse_file, path, kind, doc.sha256, doc.origin_ref, options)
        records: list[RawRecord] = parse.records
        file_errors = list(parse.errors)
        failed = parse.status in _PARSE_FAILURES
        if not failed and not records:
            failed = True
            file_errors.append(Issue(code="NO_RECORDS", message="No data rows were found."))
        if not failed and len(records) > self._settings.max_import_rows:
            failed = True
            file_errors.append(
                Issue(
                    code="TOO_MANY_ROWS",
                    message=f"The file has more than {self._settings.max_import_rows} rows.",
                )
            )
        columns: list[str] = []
        for r in records:
            for key in r.raw_fields:
                if not key.startswith("__extra_") and key not in columns:
                    columns.append(key)
        ambiguous: dict[str, list[str]] = {}
        if mapping_override is not None:
            try:
                mapping = qm.validate_mapping(mapping_override, columns)
            except qm.MappingError as exc:
                raise AppError(ErrorCode.IMPORT_MAPPING_INVALID, str(exc)) from exc
        else:
            mapping, ambiguous = qm.auto_map(columns)
        missing = qm.missing_required(mapping)
        results: list[QuotationRowResult] = []
        if not failed and not missing:
            aliases = load_unit_aliases(
                Path(self._settings.unit_aliases_file) if self._settings.unit_aliases_file else None
            )
            results = [normalize_quotation_row(r, mapping, aliases) for r in records]
        plan = plan_quotation_import(results, await self._snapshot(results), today=utcnow().date())
        return Analysis(
            parse,
            kind,
            options,
            columns,
            mapping,
            ambiguous,
            results,
            plan,
            file_errors,
            failed,
            missing,
        )

    def _apply_analysis(self, job: ImportJob, doc: SourceDocument, a: Analysis, scan: str) -> None:
        plan = a.plan
        counts = plan.counts()
        issue_counter: Counter[str] = Counter()
        for g in plan.groups:
            for issue in g.issues:
                issue_counter[issue.code] += 1
        for rp in plan.rows:
            for issue in rp.issues:
                issue_counter[issue.code] += 1
        has_work = bool(plan.importable())
        can_confirm = not a.failed and not a.missing and has_work

        def problem_first[T](items: list[T], is_problem: Any) -> tuple[list[T], bool]:
            problems = [i for i in items if is_problem(i)]
            clean = [i for i in items if not is_problem(i)]
            chosen = (problems + clean)[:PREVIEW_ROW_LIMIT]
            ids = {id(i) for i in chosen}
            return [i for i in items if id(i) in ids], len(chosen) < len(items)

        groups, groups_truncated = problem_first(
            plan.groups, lambda g: g.status != "accepted" or bool(g.issues)
        )
        row_plans, rows_truncated = problem_first(
            plan.rows, lambda r: r.status != "accepted" or bool(r.issues)
        )
        by_row = {(r.sheet, r.row): r for r in a.results}
        out_rows: list[QuotationImportRow] = []
        for rp in row_plans:
            res = by_row[(rp.sheet, rp.row)]
            values: dict[str, str | None] = {}
            for f in _DISPLAY_FIELDS:
                if res.normalized is not None:
                    v = getattr(res.normalized, f)
                    values[f] = None if v is None else str(v)
                else:
                    h = a.mapping.get(f)
                    values[f] = res.raw_fields.get(h) if h else None
            out_rows.append(
                QuotationImportRow(
                    row=rp.row,
                    sheet=rp.sheet,
                    group_index=rp.group_index,
                    status=rp.status,
                    values=values,
                    issues=[IssueOut(**i.model_dump()) for i in rp.issues],
                )
            )
        parse = a.parse
        fingerprint = plan.fingerprint() if not a.failed and not a.missing else None
        preview = QuotationImportPreview(
            file=FileInfo(
                name=doc.origin_ref,
                kind=a.kind.value,
                size_bytes=doc.size_bytes,
                sha256=doc.sha256,
                parser_name=parse.parser_name,
                parser_version=parse.parser_version,
                parse_status=parse.status.value,
            ),
            processing=ProcessingInfo(
                method="deterministic parser", ocr_used=False, llm_used=False, malware_scan=scan
            ),
            options=ParseOptionsOut(
                encoding=a.options.encoding if a.kind is FileKind.CSV else None,
                delimiter=a.options.delimiter if a.kind is FileKind.CSV else None,
            ),
            file_errors=[IssueOut(**i.model_dump()) for i in a.file_errors],
            fields=[
                FieldSpec(key=k, label=v, required=k in qm.REQUIRED_FIELDS)
                for k, v in qm.FIELD_LABELS.items()
            ],
            columns=a.columns,
            mapping=a.mapping,
            ambiguous=a.ambiguous,
            unmapped_columns=[c for c in a.columns if c not in a.mapping.values()],
            missing_required=a.missing,
            counts=counts,
            issue_counts=dict(sorted(issue_counter.items())),
            groups=[
                QuotationImportGroup(
                    index=g.index,
                    inquiry_reference=g.inquiry_reference,
                    supplier_name=g.supplier_name,
                    quotation_reference=g.quotation_reference,
                    action=g.action,
                    status=g.status,
                    currency=g.currency,
                    total_amount=g.total_amount,
                    previous_total=g.previous_total,
                    previous_currency=g.previous_currency,
                    existing_revision=g.existing_revision,
                    line_count=g.line_count,
                    rows=g.rows,
                    issues=[IssueOut(**i.model_dump()) for i in g.issues],
                )
                for g in groups
            ],
            groups_truncated=groups_truncated,
            rows=out_rows,
            rows_truncated=rows_truncated,
            preview_sha256=fingerprint,
            can_confirm=can_confirm,
            requires_acknowledgement=(counts["rows_rejected"] + counts["quotations_rejected"]) > 0,
            requires_revision_acknowledgement=counts["quotations_to_revise"] > 0,
        )
        job.preview = preview.model_dump(mode="json")
        job.column_mapping = {"fields": dict(a.mapping), "options": a.options.model_dump()}
        if a.failed:
            job.status = ImportJobStatus.FAILED
        doc.status = _DOC_STATUS[parse.status]
        doc.parser_name = parse.parser_name
        doc.parser_version = parse.parser_version
        doc.processing_errors = [i.model_dump() for i in a.file_errors]

    async def _commit_plan(
        self, job: ImportJob, doc: SourceDocument, a: Analysis
    ) -> dict[str, int]:
        service = QuotationService(self._s, self._p)
        raw_by_row = {(r.sheet, r.row): r.raw_fields for r in a.results}
        created = revised = lines = 0
        for g in a.plan.importable():
            assert g.content is not None and g.inquiry_id and g.supplier_id
            content = QuotationContent.model_validate(g.content).model_dump()
            source: dict[str, Any] = {
                "kind": "import",
                "import_job_id": str(job.id),
                "source_document_id": str(doc.id),
                "file_sha256": doc.sha256,
                "file_name": doc.origin_ref,
                "sheet": g.sheet,
                "rows": g.rows,
                "raw_rows": [
                    {"row": n, "values": raw_by_row.get((g.sheet, n), {})} for n in g.rows
                ],
            }
            if g.action == "create":
                await service.create_in_transaction(
                    QuotationCreate(
                        inquiry_id=g.inquiry_id,
                        supplier_id=g.supplier_id,
                        quotation_reference=g.quotation_reference,
                        **content,
                    ),
                    source=source,
                    source_document_id=doc.id,
                )
                created += 1
            else:
                assert g.existing_quote_id is not None and g.existing_revision is not None
                await service.revise_in_transaction(
                    g.existing_quote_id,
                    QuotationRevise(
                        expected_revision=g.existing_revision,
                        reason=f"Imported from {doc.origin_ref} (import {job.id})",
                        **content,
                    ),
                    source=source,
                    source_document_id=doc.id,
                )
                revised += 1
            lines += g.line_count
        c = a.plan.counts()
        return {
            "quotations_created": created,
            "quotations_revised": revised,
            "quotations_unchanged_skipped": c["quotations_unchanged"],
            "quotations_rejected": c["quotations_rejected"],
            "rows_rejected": c["rows_rejected"],
            "lines_imported": lines,
            "suppliers_created": 0,  # imports never create or merge suppliers
            "purchase_orders_created": 0,  # nor purchase orders
        }

    def _out(
        self, job: ImportJob, doc: SourceDocument, duplicate: bool = False
    ) -> QuotationImportJobOut:
        return QuotationImportJobOut(
            id=job.id,
            status=job.status.value,
            filename=doc.origin_ref,
            created_at=job.created_at,
            confirmed_at=job.confirmed_at,
            duplicate_of_confirmed_import=duplicate,
            preview=QuotationImportPreview.model_validate(job.preview),
            summary={k: int(v) for k, v in job.summary.items()},
        )
