"""Import workflow: upload -> preview (re-computable) -> confirm | cancel.

Nothing touches business tables before ``confirm``. Confirm re-parses the stored file, re-plans
against the current catalog under a per-organization lock, and refuses if the plan differs from
the one the user previewed.
"""

import asyncio
import logging
import uuid
from collections import Counter
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from procurement.api.deps import Principal
from procurement.core.clock import utcnow
from procurement.core.config import Settings
from procurement.core.errors import AppError, ErrorCode
from procurement.core.text import normalize_name
from procurement.legacy.models import FileKind, FileStatus, Issue, ParseOptions, RawRecord
from procurement.legacy.normalize import load_unit_aliases
from procurement.legacy.parsers.base import ParseResult
from procurement.legacy.parsers.factory import parser_for
from procurement.legacy.parsers.header import HeaderScore
from procurement.models import (
    AuditLog,
    HistoricalQuote,
    ImportJob,
    Product,
    ProductAlias,
    SourceDocument,
    Supplier,
    SupplierProduct,
)
from procurement.models.enums import (
    DocumentStatus,
    ImportJobStatus,
)
from procurement.schemas.imports import (
    ConfirmRequest,
    DetectionCommitRequest,
    DocDetection,
    FieldSpec,
    FileInfo,
    ImportJobListItem,
    ImportJobOut,
    ImportPreview,
    IssueOut,
    ParseOptionsOut,
    PreviewRow,
    ProcessingInfo,
)
from procurement.services.ai.metering import AiMeter
from procurement.services.imports import mapping as mp
from procurement.services.imports.detect import DetectionInput, detect_document
from procurement.services.imports.files import (
    MEDIA_TYPES,
    FileStorage,
    MalwareScanner,
    StoredFile,
    detect_csv_options,
    kind_for,
    safe_display_name,
)
from procurement.services.imports.plan import (
    CatalogSnapshot,
    ExistingProduct,
    ExistingSupplier,
    ImportPlan,
    QuoteKey,
    plan_import,
)
from procurement.services.imports.reviewed import REVIEWED_MAPPING, parse_reviewed
from procurement.services.imports.rows import RowResult, normalize_row

logger = logging.getLogger(__name__)

TARGET = "products"
PREVIEW_ROW_LIMIT = 200
_PARSE_FAILURES = {
    FileStatus.FAILED,
    FileStatus.OCR_REQUIRED,
    FileStatus.UNSUPPORTED,
}
_DOC_STATUS = {
    FileStatus.PARSED: DocumentStatus.PARSED,
    FileStatus.PARSED_WITH_ERRORS: DocumentStatus.PARSED_WITH_ERRORS,
    FileStatus.OCR_REQUIRED: DocumentStatus.OCR_REQUIRED,
    FileStatus.UNSUPPORTED: DocumentStatus.UNSUPPORTED,
    FileStatus.FAILED: DocumentStatus.FAILED,
}
_DISPLAY_FIELDS = (
    "name",
    "product_code",
    "manufacturer",
    "category",
    "unit_of_measure",
    "supplier_name",
    "unit_price",
    "currency",
    "quantity",
    "moq",
    "lead_time_days",
    "quoted_on",
)


@dataclass
class Analysis:
    parse: ParseResult
    kind: FileKind
    options: ParseOptions
    columns: list[str]
    mapping: dict[str, str]
    ambiguous: dict[str, list[str]]
    results: list[RowResult]
    plan: ImportPlan
    file_errors: list[Issue]
    failed: bool
    names_by_id: dict[uuid.UUID, str]


def parse_file(
    path: Path,
    kind: FileKind,
    sha: str,
    name: str,
    options: ParseOptions,
    header_scorer: HeaderScore | None = None,
) -> ParseResult:
    """Read one stored file with the parser for its kind.

    ``header_scorer`` enables header-row detection. Catalog CSV/XLSX imports keep the historical
    first-row behaviour (their previews stay byte-identical), and the smart flows pass their own
    scorer. A PDF table is only found when its first row is recognised as a header, so a PDF keeps
    the catalog scorer unless the caller supplies one: without it every table row would be read as
    data under unnamed ``column_N`` headers.
    """
    scorer = header_scorer
    if scorer is None and kind is FileKind.PDF:
        scorer = mp.header_score
    parser = parser_for(kind, header_score=scorer)
    result: ParseResult = parser.parse(path, file_sha256=sha, source_path=name, options=options)
    return result


class ImportService:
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

    async def get(self, job_id: uuid.UUID) -> ImportJobOut:
        job, doc = await self._load(job_id)
        return self._out(job, doc)

    # ------------------------------------------------------------------ upload
    async def upload(
        self, filename: str, chunks: AsyncIterator[bytes], encoding: str | None
    ) -> ImportJobOut:
        kind = kind_for(filename)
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
            doc = await self._document_for(stored, display, kind)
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
            AuditLog(
                organization_id=self._org,
                actor_user_id=self._p.user_id,
                action="import.uploaded",
                entity_type="import_job",
                entity_id=job.id,
                details={"kind": kind.value, "size_bytes": stored.size_bytes, "status": job.status},
            )
        )
        await self._s.commit()
        return self._out(job, doc)

    # ---------------------------------------------------------------- smart detection
    async def detect(
        self, filename: str, chunks: AsyncIterator[bytes], encoding: str | None
    ) -> DocDetection:
        """Read an upload and describe it, without creating an import job.

        The file goes through the same storage, size, signature and malware checks as a real
        upload, but no business row, no job and no plan is created: the user still has to choose
        the destination and confirm there. The reading itself is audited (type, method, model).
        """
        kind = kind_for(filename)
        display = safe_display_name(filename)
        scan_result: list[str] = []

        async def scan_temp(tmp: Path) -> None:
            scan_result.append(await self._scanner.scan(tmp))

        stored, path = await self._storage.save(
            self._org, chunks, kind, self._settings.max_upload_bytes, inspect=scan_temp
        )
        options = detect_csv_options(path, encoding) if kind is FileKind.CSV else ParseOptions()
        image = path.read_bytes() if kind is FileKind.IMAGE else None
        detection = await detect_document(
            DetectionInput(
                filename=display,
                kind=kind,
                sha256=stored.sha256,
                size_bytes=stored.size_bytes,
                options=options,
                path=path,
                image=image,
            ),
            self._settings,
            AiMeter(self._s, self._settings, self._org, self._p.user_id),
        )
        scan = scan_result[0] if scan_result else "not_configured"
        self._s.add(
            AuditLog(
                organization_id=self._org,
                actor_user_id=self._p.user_id,
                action="import.detected",
                entity_type="source_document",
                details={
                    "kind": kind.value,
                    "sha256": stored.sha256,
                    "doc_type": detection.doc_type,
                    "confidence": detection.confidence,
                    "method": detection.method,
                    "lines": detection.counts.get("lines", 0),
                    "malware_scan": scan,
                    "ai_model": detection.ai.model if detection.ai else None,
                    "ai_outcome": detection.ai.outcome if detection.ai else None,
                    "prompt_version": detection.ai.prompt_version if detection.ai else None,
                    "schema_version": detection.ai.schema_version if detection.ai else None,
                },
            )
        )
        await self._s.commit()
        return detection

    # ------------------------------------------------------------------ reviewed rows
    async def commit_reviewed(
        self, filename: str, chunks: AsyncIterator[bytes], body: DetectionCommitRequest
    ) -> ImportJobOut:
        """Import the rows the reviewer approved, exactly as approved.

        The file is uploaded again so the rows keep a real source document (bytes, hash, malware
        verdict) instead of a claim about one, and ``body.sha256`` must match: rows read from one
        file can never be committed against a different one. The rows go through
        ``parse_reviewed`` and therefore through the same normaliser, planner and commit code as
        every other import - an edited payload is re-validated, never trusted.
        """
        kind = kind_for(filename)
        display = safe_display_name(filename)
        scan_result: list[str] = []

        async def scan_temp(tmp: Path) -> None:
            scan_result.append(await self._scanner.scan(tmp))

        try:
            stored, _ = await self._storage.save(
                self._org, chunks, kind, self._settings.max_upload_bytes, inspect=scan_temp
            )
        except AppError as exc:
            if exc.code in (ErrorCode.MALWARE_DETECTED, ErrorCode.MALWARE_SCAN_UNAVAILABLE):
                await self._audit_rejected_upload(display, exc)
            raise
        if stored.sha256 != body.sha256:
            raise AppError(
                ErrorCode.FILE_CONTENT_MISMATCH,
                "The file changed after it was read. Read it again and review the new reading.",
            )
        scan = scan_result[0] if scan_result else "not_configured"
        doc = await self._document_for(stored, display, kind)
        await self._s.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
            {"k": f"import:{self._org}"},
        )
        parse = parse_reviewed(body.lines, file_sha256=doc.sha256, source_path=doc.origin_ref)
        analysis = await self._assess(doc, parse, kind, ParseOptions(), dict(REVIEWED_MAPPING))
        if analysis.failed or "name" not in analysis.mapping:
            raise AppError(
                ErrorCode.IMPORT_INVALID_STATE,
                "These rows cannot be imported: every row needs a product name.",
            )
        counts = analysis.plan.counts()
        skipped = counts["rows_rejected"] + counts["quotes_blocked"]
        if skipped and not body.acknowledge_skipped:
            raise AppError(
                ErrorCode.IMPORT_INVALID_STATE,
                f"{counts['rows_rejected']} row(s) cannot be imported and "
                f"{counts['quotes_blocked']} quote(s) have no matching supplier in the catalog; "
                "fix them, or acknowledge that they will be skipped.",
            )
        if not self._has_work(counts):
            raise AppError(
                ErrorCode.IMPORT_INVALID_STATE,
                "There is nothing new to import: these rows are already in the catalog.",
            )
        job = ImportJob(
            organization_id=self._org,
            source_document_id=doc.id,
            status=ImportJobStatus.PREVIEW,
            target=TARGET,
            column_mapping={
                "fields": dict(REVIEWED_MAPPING),
                "options": ParseOptions().model_dump(),
            },
            created_by_user_id=self._p.user_id,
        )
        self._s.add(job)
        await self._s.flush()
        provenance = await self._detection_provenance(doc.sha256)
        self._apply_analysis(
            job,
            doc,
            analysis,
            scan,
            method="reviewed rows",
            llm_used=bool(provenance and provenance.get("ai_outcome") == "accepted"),
            # The stored document was not re-read by a parser here: keep the reader that actually
            # produced its provenance instead of overwriting it with this synthetic one.
            document=False,
        )
        doc.status = DocumentStatus.PARSED
        try:
            summary = await self._commit_plan(job, doc, analysis)
            job.status = ImportJobStatus.CONFIRMED
            job.confirmed_at = utcnow()
            job.summary = summary
            self._s.add(
                self._audit(
                    "import.confirmed",
                    job.id,
                    {
                        **summary,
                        "source": "reviewed_rows",
                        "sha256": doc.sha256,
                        "rows_reviewed": len(body.lines),
                        **(provenance or {}),
                    },
                )
            )
            await self._s.commit()
        except IntegrityError as exc:
            await self._s.rollback()
            logger.warning(
                "reviewed import conflict",
                exc_info=exc,
                extra={"job": str(job.id), "error": type(exc).__name__},
            )
            raise AppError(
                ErrorCode.IMPORT_CONFLICT,
                "The catalog changed while importing. Nothing was imported; refresh and retry.",
            ) from exc
        logger.info("reviewed rows imported", extra={"job": str(job.id), **summary})
        return self._out(job, doc)

    # ------------------------------------------------------------------ preview
    async def preview(self, job_id: uuid.UUID, new_mapping: dict[str, str] | None) -> ImportJobOut:
        job, doc = await self._load(job_id)
        self._require_state(job, ImportJobStatus.PREVIEW)
        kind = FileKind(job.preview["file"]["kind"])
        options = ParseOptions(**job.column_mapping["options"])
        override = new_mapping if new_mapping is not None else job.column_mapping["fields"] or None
        analysis = await self._analyze(doc, self._path(doc), kind, options, override)
        self._apply_analysis(job, doc, analysis, job.preview["processing"]["malware_scan"])
        await self._s.commit()
        return self._out(job, doc)

    # ------------------------------------------------------------------ cancel / confirm
    async def cancel(self, job_id: uuid.UUID) -> ImportJobOut:
        job, doc = await self._load(job_id, lock=True)
        if job.status is ImportJobStatus.CANCELLED:
            return self._out(job, doc)
        self._require_state(job, ImportJobStatus.PREVIEW, ImportJobStatus.FAILED)
        job.status = ImportJobStatus.CANCELLED
        self._s.add(self._audit("import.cancelled", job.id, {}))
        await self._s.commit()
        return self._out(job, doc)

    async def confirm(self, job_id: uuid.UUID, body: ConfirmRequest) -> ImportJobOut:
        await self._s.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
            {"k": f"import:{self._org}"},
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
        fingerprint = analysis.plan.fingerprint()
        if analysis.failed or "name" not in analysis.mapping:
            raise AppError(ErrorCode.IMPORT_INVALID_STATE, "This file cannot be imported.")
        if fingerprint != body.preview_sha256 or fingerprint != job.preview.get("preview_sha256"):
            raise AppError(
                ErrorCode.IMPORT_PREVIEW_STALE,
                "The preview is out of date (the file mapping or catalog changed). "
                "Refresh the preview and review it again.",
            )
        counts = analysis.plan.counts()
        skipped = counts["rows_rejected"] + counts["quotes_blocked"]
        if skipped and not body.acknowledge_rejected_rows:
            raise AppError(
                ErrorCode.IMPORT_INVALID_STATE,
                f"{counts['rows_rejected']} rejected row(s) and {counts['quotes_blocked']} "
                "quote(s) with an unresolved supplier will not be imported; "
                "acknowledge to continue.",
            )
        if not self._has_work(counts):
            raise AppError(ErrorCode.IMPORT_INVALID_STATE, "There is nothing new to import.")
        try:
            summary = await self._commit_plan(job, doc, analysis)
            job.status = ImportJobStatus.CONFIRMED
            job.confirmed_at = utcnow()
            job.summary = summary
            doc.status = _DOC_STATUS[analysis.parse.status]
            self._s.add(self._audit("import.confirmed", job.id, summary))
            await self._s.commit()
        except IntegrityError as exc:
            await self._s.rollback()
            logger.warning(
                "import conflict",
                exc_info=exc,
                extra={"job": str(job_id), "error": type(exc).__name__},
            )
            raise AppError(
                ErrorCode.IMPORT_CONFLICT,
                "The catalog changed while importing. Nothing was imported; refresh and retry.",
            ) from exc
        logger.info("import confirmed", extra={"job": str(job.id), **summary})
        return self._out(job, doc)

    # ------------------------------------------------------------------ internals
    @staticmethod
    def _has_work(c: dict[str, int]) -> bool:
        return any(
            c[k]
            for k in (
                "products_to_create",
                "aliases_to_add",
                "supplier_links_to_create",
                "quotes_to_create",
            )
        )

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
        """Record WHY an upload was refused (no file content, no scanner output)."""
        cause = exc.__cause__
        details: dict[str, str] = {"reason": str(exc.code), "file": display_name}
        signature = getattr(cause, "signature", None)
        if isinstance(signature, str):
            details["signature"] = signature  # sanitised by the scanner adapter
        self._s.add(
            AuditLog(
                organization_id=self._org,
                actor_user_id=self._p.user_id,
                action="import.upload_rejected",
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

    async def _document_for(
        self, stored: StoredFile, display: str, kind: FileKind
    ) -> SourceDocument:
        """The stored document for these bytes, created once per (organization, hash)."""
        doc = await self._find_document(stored.sha256)
        if doc is not None:
            return doc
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
            existing = await self._find_document(stored.sha256)
            if existing is None:
                raise
            return existing
        return doc

    async def _detection_provenance(self, sha: str) -> dict[str, Any] | None:
        """Who read this file, taken from the audit trail ``detect`` wrote for it.

        The reviewer commits the rows, not the reader: the reader is looked up server-side, so a
        model or prompt version merely claimed by a client can never enter the audit trail as fact.
        """
        details = (
            await self._s.execute(
                select(AuditLog.details)
                .where(
                    AuditLog.organization_id == self._org,
                    AuditLog.action == "import.detected",
                    AuditLog.details["sha256"].astext == sha,
                )
                .order_by(AuditLog.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if not isinstance(details, dict):
            return None
        found: dict[str, Any] = {"reader": details.get("method")}
        for key in ("doc_type", "ai_model", "ai_outcome", "prompt_version", "schema_version"):
            if details.get(key) is not None:
                found[key] = details[key]
        return found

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
        if job is None:  # also the answer for another tenant's job: existence is not revealed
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

    async def _snapshot(self) -> tuple[CatalogSnapshot, dict[uuid.UUID, str]]:
        org = self._org
        aliases: dict[uuid.UUID, set[str]] = {}
        for pid, norm in (
            await self._s.execute(
                select(ProductAlias.product_id, ProductAlias.normalized_alias).where(
                    ProductAlias.organization_id == org
                )
            )
        ).all():
            aliases.setdefault(pid, set()).add(norm)
        snap = CatalogSnapshot()
        names: dict[uuid.UUID, str] = {}
        for p in (
            await self._s.execute(select(Product).where(Product.organization_id == org))
        ).scalars():
            names[p.id] = p.name
            snap.products.append(
                ExistingProduct(
                    id=p.id,
                    name=p.name,
                    name_norm=normalize_name(p.name),
                    code_norm=normalize_name(p.product_code) if p.product_code else None,
                    mfr_norm=normalize_name(p.manufacturer) if p.manufacturer else None,
                    category=p.category,
                    unit_of_measure=p.unit_of_measure,
                    alias_norms=frozenset(aliases.get(p.id, ())),
                )
            )
        for s in (
            await self._s.execute(select(Supplier).where(Supplier.organization_id == org))
        ).scalars():
            snap.suppliers.append(ExistingSupplier(s.id, s.name, s.normalized_name))
        snap.links = {
            (a, b)
            for a, b in (
                await self._s.execute(
                    select(SupplierProduct.product_id, SupplierProduct.supplier_id).where(
                        SupplierProduct.organization_id == org
                    )
                )
            ).all()
        }
        for q in (
            await self._s.execute(
                select(HistoricalQuote).where(HistoricalQuote.organization_id == org)
            )
        ).scalars():
            snap.quotes.add(
                QuoteKey(
                    q.product_id,
                    q.supplier_id,
                    q.quoted_on,
                    q.unit_price,
                    q.currency,
                    q.quantity,
                    q.moq,
                    q.lead_time_days,
                )
            )
        return snap, names

    async def _analyze(
        self,
        doc: SourceDocument,
        path: Path,
        kind: FileKind,
        options: ParseOptions,
        mapping_override: dict[str, str] | None,
    ) -> Analysis:
        parse = await asyncio.to_thread(parse_file, path, kind, doc.sha256, doc.origin_ref, options)
        return await self._assess(doc, parse, kind, options, mapping_override)

    async def _assess(
        self,
        doc: SourceDocument,
        parse: ParseResult,
        kind: FileKind,
        options: ParseOptions,
        mapping_override: dict[str, str] | None,
    ) -> Analysis:
        """Normalise, plan and check one parse result (from a file, or from reviewed rows)."""
        records: list[RawRecord] = parse.records
        file_errors = list(parse.errors)
        failed = parse.status in _PARSE_FAILURES
        if parse.status is FileStatus.OCR_REQUIRED:
            file_errors.append(
                Issue(
                    code="OCR_NOT_PERFORMED",
                    message="This PDF has no text layer. No OCR provider is configured, so no "
                    "OCR was performed and no data was extracted.",
                )
            )
        if not failed and not records:
            failed = True
            file_errors.append(
                Issue(
                    code="NO_RECORDS",
                    message="No data rows were found"
                    + (
                        " (this PDF has text but no readable table)."
                        if kind is FileKind.PDF
                        else "."
                    ),
                )
            )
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
                mapping = mp.validate_mapping(mapping_override, columns)
            except mp.MappingError as exc:
                raise AppError(ErrorCode.IMPORT_MAPPING_INVALID, str(exc)) from exc
        else:
            mapping, ambiguous = mp.auto_map(columns)
        snapshot, names = await self._snapshot()
        results: list[RowResult] = []
        if not failed and "name" in mapping:
            aliases = load_unit_aliases(
                Path(self._settings.unit_aliases_file) if self._settings.unit_aliases_file else None
            )
            results = [normalize_row(r, mapping, aliases) for r in records]
        plan = plan_import(results, snapshot)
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
            names,
        )

    def _apply_analysis(
        self,
        job: ImportJob,
        doc: SourceDocument,
        a: Analysis,
        scan: str,
        *,
        method: str = "deterministic parser",
        llm_used: bool = False,
        document: bool = True,
    ) -> None:
        """Store the recomputable preview on the job.

        ``document`` is False when the parse result did not come from the stored file (reviewed
        rows): the document's own reader, status and errors are then left exactly as they were.
        """
        counts = a.plan.counts()
        issue_counter: Counter[str] = Counter()
        for rp in a.plan.rows:
            for issue in rp.issues:
                issue_counter[issue.code] += 1
        can_confirm = not a.failed and "name" in a.mapping and self._has_work(counts)
        by_row = {(r.sheet, r.row): r for r in a.results}
        products = {p.ref: p for p in a.plan.products}
        selected = self._select_rows(a.plan)
        rows: list[PreviewRow] = []
        for rp in selected:
            res = by_row[(rp.sheet, rp.row)]
            values: dict[str, str | None] = {}
            if res.normalized is not None:
                n = res.normalized
                for f in _DISPLAY_FIELDS:
                    v = getattr(n, f)
                    values[f] = None if v is None else str(v)
            else:
                for f in _DISPLAY_FIELDS:
                    h = a.mapping.get(f)
                    values[f] = res.raw_fields.get(h) if h else None
            plan_prod = products.get(rp.product_ref) if rp.product_ref is not None else None
            first_row = plan_prod is not None and plan_prod.first_row == rp.row
            rows.append(
                PreviewRow(
                    row=rp.row,
                    sheet=rp.sheet,
                    action=rp.action,
                    status=rp.status,
                    values=values,
                    flags=list(plan_prod.review_reasons) if plan_prod and first_row else [],
                    candidates=[
                        a.names_by_id[c] for c in plan_prod.candidate_ids if c in a.names_by_id
                    ]
                    if plan_prod and first_row
                    else [],
                    issues=[IssueOut(**i.model_dump()) for i in rp.issues],
                )
            )
        parse = a.parse
        fingerprint = a.plan.fingerprint() if not a.failed and "name" in a.mapping else None
        preview = ImportPreview(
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
                method=method,
                ocr_used=False,
                llm_used=llm_used,
                malware_scan=scan,
            ),
            options=ParseOptionsOut(
                encoding=a.options.encoding if a.kind is FileKind.CSV else None,
                delimiter=a.options.delimiter if a.kind is FileKind.CSV else None,
            ),
            file_errors=[IssueOut(**i.model_dump()) for i in a.file_errors],
            fields=[
                FieldSpec(key=k, label=v, required=k in mp.REQUIRED_FIELDS)
                for k, v in mp.FIELD_LABELS.items()
            ],
            columns=a.columns,
            mapping=a.mapping,
            ambiguous=a.ambiguous,
            unmapped_columns=[c for c in a.columns if c not in a.mapping.values()],
            counts=counts,
            issue_counts=dict(sorted(issue_counter.items())),
            rows=rows,
            rows_truncated=len(selected) < len(a.plan.rows),
            preview_sha256=fingerprint,
            can_confirm=can_confirm,
            requires_acknowledgement=(counts["rows_rejected"] + counts["quotes_blocked"]) > 0,
        )
        job.preview = preview.model_dump(mode="json")
        job.column_mapping = {
            "fields": dict(a.mapping),
            "options": a.options.model_dump(),
        }
        if a.failed:
            job.status = ImportJobStatus.FAILED
        if document:
            doc.status = _DOC_STATUS[parse.status]
            doc.parser_name = parse.parser_name
            doc.parser_version = parse.parser_version
            doc.processing_errors = [i.model_dump() for i in a.file_errors]

    @staticmethod
    def _select_rows(plan: ImportPlan) -> list[Any]:
        """Problem rows first (so they are never truncated away), then clean rows, in file order."""
        problem = [r for r in plan.rows if r.action != "create" or r.issues]
        clean = [r for r in plan.rows if r not in problem]
        chosen = (problem + clean)[:PREVIEW_ROW_LIMIT]
        chosen_ids = {(r.sheet, r.row) for r in chosen}
        return [r for r in plan.rows if (r.sheet, r.row) in chosen_ids]

    async def _commit_plan(
        self, job: ImportJob, doc: SourceDocument, a: Analysis
    ) -> dict[str, int]:
        org = self._org
        first_row: dict[int, tuple[Any, RowResult]] = {}
        for res, rp in zip(a.results, a.plan.rows, strict=True):
            if rp.product_ref is not None and rp.product_ref not in first_row and res.normalized:
                first_row[rp.product_ref] = (rp, res)

        # Imports never create or merge suppliers: only exact, unambiguous existing matches link.
        supplier_ids: dict[str, uuid.UUID] = {
            sp.key: sp.existing_id
            for sp in a.plan.suppliers
            if sp.status == "resolved" and sp.existing_id is not None
        }

        product_ids: dict[int, uuid.UUID] = {}
        created_products = aliases = 0
        for pp in a.plan.products:
            rp, res = first_row[pp.ref]
            n = res.normalized
            assert n is not None
            if pp.action == "match":
                assert pp.existing_id is not None
                product_ids[pp.ref] = pp.existing_id
                if pp.new_alias:
                    self._s.add(
                        ProductAlias(
                            organization_id=org,
                            product_id=pp.existing_id,
                            alias=pp.new_alias,
                            normalized_alias=normalize_name(pp.new_alias),
                            source_document_id=doc.id,
                        )
                    )
                    aliases += 1
                continue
            reasons: list[dict[str, Any]] = []
            for code in pp.review_reasons:
                item: dict[str, Any] = {"code": code}
                if code == "POSSIBLE_DUPLICATE":
                    item["candidate_product_ids"] = [str(c) for c in pp.candidate_ids]
                reasons.append(item)
            product = Product(
                id=uuid.uuid4(),
                organization_id=org,
                name=n.name,
                normalized_name=normalize_name(n.name),
                description=n.description,
                product_code=n.product_code,
                manufacturer=n.manufacturer,
                model=n.model,
                category=n.category,
                unit_of_measure=n.unit_of_measure,
                needs_review=bool(reasons),
                review_reasons=reasons,
                source_document_id=doc.id,
                provenance={
                    "import_job_id": str(job.id),
                    "sheet": rp.sheet,
                    "row": rp.row,
                    "raw_fields": res.raw_fields,
                },
            )
            self._s.add(product)
            product_ids[pp.ref] = product.id
            created_products += 1

        # No ORM relationships exist, so parents must be flushed before their dependents.
        await self._s.flush()
        links = quotes = 0
        linked: set[tuple[uuid.UUID, uuid.UUID]] = set()
        for res, rp in zip(a.results, a.plan.rows, strict=True):
            n = res.normalized
            if (
                n is None
                or rp.action in ("rejected", "duplicate_row")
                or rp.supplier_key not in supplier_ids
            ):
                continue
            assert rp.product_ref is not None
            pid, sid = product_ids[rp.product_ref], supplier_ids[rp.supplier_key]
            if rp.link == "new" and (pid, sid) not in linked:
                linked.add((pid, sid))
                self._s.add(
                    SupplierProduct(
                        organization_id=org,
                        supplier_id=sid,
                        product_id=pid,
                        source_document_id=doc.id,
                    )
                )
                links += 1
            if rp.quote == "new":
                assert n.unit_price is not None and n.currency is not None
                self._s.add(
                    HistoricalQuote(
                        organization_id=org,
                        product_id=pid,
                        supplier_id=sid,
                        source_document_id=doc.id,
                        quoted_on=n.quoted_on,
                        unit_price=n.unit_price,
                        currency=n.currency,
                        quantity=n.quantity,
                        unit_of_measure=n.unit_of_measure,
                        moq=n.moq,
                        lead_time_days=n.lead_time_days,
                        raw_fields={
                            "import_job_id": str(job.id),
                            "sheet": rp.sheet,
                            "row": rp.row,
                            "raw": res.raw_fields,
                        },
                    )
                )
                quotes += 1
        c = a.plan.counts()
        return {
            "products_created": created_products,
            "products_flagged_for_review": c["products_flagged_for_review"],
            "products_matched_existing": c["products_matched_existing"],
            "aliases_added": aliases,
            "suppliers_created": 0,  # imports never create suppliers
            "supplier_links_created": links,
            "quotes_created": quotes,
            "quotes_skipped_duplicate": c["quotes_duplicate"],
            "quotes_skipped_supplier_unresolved": c["quotes_blocked"],
            "rows_rejected": c["rows_rejected"],
            "rows_duplicate": c["rows_duplicate"],
        }

    def _out(self, job: ImportJob, doc: SourceDocument, duplicate: bool = False) -> ImportJobOut:
        return ImportJobOut(
            id=job.id,
            status=job.status.value,
            filename=doc.origin_ref,
            created_at=job.created_at,
            confirmed_at=job.confirmed_at,
            duplicate_of_confirmed_import=duplicate,
            preview=ImportPreview.model_validate(job.preview),
            summary={k: int(v) for k, v in job.summary.items()},
        )
