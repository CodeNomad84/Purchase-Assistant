"""Database stages: dry-run, import, reconcile.

Import semantics
* Every source record - imported or quarantined - gets one ``legacy_import_records`` row keyed by
  its idempotency key (unique per organization). Re-importing therefore creates nothing new.
* Records are written in bounded batches; each batch is one transaction. A failing batch rolls
  back completely, earlier batches stay committed, and re-running resumes safely.
* Suppliers are never created or merged; names become review candidates.
* Existing records are never updated (``updates`` is always 0): imported history is immutable.
"""

import difflib
import logging
import uuid
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import Select, insert, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from procurement.core.errors import AppError, ErrorCode
from procurement.core.text import normalize_name
from procurement.legacy.models import FileKind, FileStatus, Manifest, ManifestFile, ValidatedRecord
from procurement.legacy.pipeline import read_manifest, read_validated
from procurement.models import (
    AuditLog,
    Inquiry,
    LegacyImportRecord,
    LineItem,
    Organization,
    SourceDocument,
    Supplier,
    SupplierReviewCandidate,
)
from procurement.models.enums import DocumentStatus, InquiryStatus, LedgerStatus

logger = logging.getLogger(__name__)

DEFAULT_BATCH_SIZE = 500
SUGGESTION_THRESHOLD = 0.85
MAX_SUGGESTIONS = 5
LINE_NUMBER_CONSTRAINT = "uq_line_items_organization_id_inquiry_id_line_number"
_DOCUMENT_STATUS = {
    FileStatus.PARSED: DocumentStatus.PARSED,
    FileStatus.PARSED_WITH_ERRORS: DocumentStatus.PARSED_WITH_ERRORS,
    FileStatus.OCR_REQUIRED: DocumentStatus.OCR_REQUIRED,
    FileStatus.UNSUPPORTED: DocumentStatus.UNSUPPORTED,
    FileStatus.FAILED: DocumentStatus.FAILED,
}
_MISSING_FIELD_CODES = {"MISSING_REQUIRED_FIELD", "CURRENCY_MISSING"}


@dataclass
class Counts:
    inserts: int = 0  # line items created / expected
    new_inquiries: int = 0
    duplicates: int = 0
    quarantined: int = 0
    db_conflicts: int = 0  # valid records refused by a database constraint (also quarantined)
    review_candidates: int = 0

    def merge(self, other: "Counts") -> None:
        for name in asdict(other):
            setattr(self, name, getattr(self, name) + getattr(other, name))


@dataclass
class ImportReport:
    mode: str
    organization_id: str
    files_total: int = 0
    files_new: int = 0
    files_duplicate_content: int = 0
    records_total: int = 0
    counts: Counts = field(default_factory=Counts)
    updates: int = 0
    quarantine_by_code: Counter[str] = field(default_factory=Counter)
    missing_fields: Counter[str] = field(default_factory=Counter)
    batches_committed: int = 0
    failed_batch: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["quarantine_by_code"] = dict(sorted(self.quarantine_by_code.items()))
        data["missing_fields"] = dict(sorted(self.missing_fields.items()))
        return data


def _batches(items: Sequence[ValidatedRecord], size: int) -> Iterator[Sequence[ValidatedRecord]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


def _group_by_file(records: Iterator[ValidatedRecord]) -> dict[str, list[ValidatedRecord]]:
    grouped: dict[str, list[ValidatedRecord]] = {}
    for record in records:
        grouped.setdefault(record.record.source_path, []).append(record)
    return grouped


def _tally_quarantine(report: ImportReport, record: ValidatedRecord) -> None:
    for issue in record.issues:
        if issue.severity == "error":
            report.quarantine_by_code[issue.code] += 1
            if issue.code in _MISSING_FIELD_CODES and issue.field:
                report.missing_fields[issue.field] += 1


async def _require_organization(session: AsyncSession, organization_id: uuid.UUID) -> None:
    found = await session.execute(select(Organization.id).where(Organization.id == organization_id))
    if found.scalar_one_or_none() is None:
        raise AppError(ErrorCode.ORGANIZATION_NOT_FOUND, "organization does not exist")


def _importable(manifest: Manifest) -> list[ManifestFile]:
    return [f for f in manifest.files if f.kind is not FileKind.UNSUPPORTED or f.errors]


# --------------------------------------------------------------------------- dry run


async def _scalars(session: AsyncSession, statement: Select[Any]) -> set[str]:
    return set((await session.execute(statement)).scalars().all())


async def dry_run(
    sessionmaker: async_sessionmaker[AsyncSession], organization_id: uuid.UUID, workdir: Path
) -> ImportReport:
    """Predict what ``import`` would do, in a READ ONLY transaction that is always rolled back."""
    manifest = read_manifest(workdir)
    by_file = _group_by_file(read_validated(workdir))
    report = ImportReport("dry-run", str(organization_id))
    report.files_total = len(manifest.files)
    report.files_duplicate_content = sum(
        1 for f in manifest.files if f.status is FileStatus.DUPLICATE_FILE
    )

    async with sessionmaker() as session:
        await session.execute(text("SET TRANSACTION READ ONLY"))  # must be the first statement
        await _require_organization(session, organization_id)
        known_hashes = await _scalars(
            session,
            select(SourceDocument.sha256).where(SourceDocument.organization_id == organization_id),
        )
        ledger_keys = await _scalars(
            session,
            select(LegacyImportRecord.idempotency_key).where(
                LegacyImportRecord.organization_id == organization_id
            ),
        )
        inquiry_refs = await _scalars(
            session, select(Inquiry.reference).where(Inquiry.organization_id == organization_id)
        )
        candidate_names = await _scalars(
            session,
            select(SupplierReviewCandidate.normalized_name).where(
                SupplierReviewCandidate.organization_id == organization_id
            ),
        )
        taken_lines = {
            (ref, number)
            for ref, number in (
                await session.execute(
                    select(Inquiry.reference, LineItem.line_number)
                    .join(
                        LineItem,
                        (LineItem.organization_id == Inquiry.organization_id)
                        & (LineItem.inquiry_id == Inquiry.id),
                    )
                    .where(Inquiry.organization_id == organization_id)
                )
            ).all()
        }
        await session.rollback()  # nothing was written; end the read-only transaction

    for entry in _importable(manifest):
        if entry.status is FileStatus.DUPLICATE_FILE:
            continue
        if entry.sha256 not in known_hashes:
            report.files_new += 1
            known_hashes.add(entry.sha256)
        for record in by_file.get(entry.source_path, []):
            report.records_total += 1
            key = record.record.idempotency_key
            if key in ledger_keys:
                report.counts.duplicates += 1
                continue
            ledger_keys.add(key)
            if record.status == "quarantined":
                report.counts.quarantined += 1
                _tally_quarantine(report, record)
                continue
            line = record.normalized
            assert line is not None
            slot = (line.inquiry_reference, line.line_number)
            if slot in taken_lines:
                report.counts.db_conflicts += 1
                report.counts.quarantined += 1
                report.quarantine_by_code["DB_LINE_NUMBER_CONFLICT"] += 1
                continue
            taken_lines.add(slot)
            report.counts.inserts += 1
            if line.inquiry_reference not in inquiry_refs:
                inquiry_refs.add(line.inquiry_reference)
                report.counts.new_inquiries += 1
            if line.supplier_name and normalize_name(line.supplier_name) not in candidate_names:
                candidate_names.add(normalize_name(line.supplier_name))
                report.counts.review_candidates += 1
    return report


# --------------------------------------------------------------------------- import


async def _register_document(
    session: AsyncSession, organization_id: uuid.UUID, entry: ManifestFile
) -> tuple[uuid.UUID, bool]:
    """Get-or-create the SourceDocument for a file's content hash; refresh its parse status."""
    status = _DOCUMENT_STATUS.get(entry.status, DocumentStatus.REGISTERED)
    errors = [issue.model_dump(mode="json") for issue in entry.errors]
    created = (
        await session.execute(
            pg_insert(SourceDocument)
            .values(
                organization_id=organization_id,
                origin_ref=entry.source_path,
                media_type=entry.media_type,
                sha256=entry.sha256,
                size_bytes=entry.size_bytes,
                status=status,
                parser_name=entry.parser_name,
                parser_version=entry.parser_version,
                processing_errors=errors,
            )
            .on_conflict_do_nothing(constraint="uq_source_documents_organization_id_sha256")
            .returning(SourceDocument.id)
        )
    ).scalar_one_or_none()
    if created is not None:
        return created, True
    existing = (
        await session.execute(
            select(SourceDocument.id).where(
                SourceDocument.organization_id == organization_id,
                SourceDocument.sha256 == entry.sha256,
            )
        )
    ).scalar_one()
    return existing, False


class _Rollback(Exception):
    """Raised inside a savepoint to undo one record's writes without failing the batch."""


async def _upsert_inquiry(
    session: AsyncSession, organization_id: uuid.UUID, reference: str
) -> tuple[uuid.UUID, bool]:
    created = (
        await session.execute(
            pg_insert(Inquiry)
            .values(
                organization_id=organization_id,
                reference=reference,
                title=reference,
                status=InquiryStatus.IMPORTED,
            )
            .on_conflict_do_nothing(constraint="uq_inquiries_organization_id_reference")
            .returning(Inquiry.id)
        )
    ).scalar_one_or_none()
    if created is not None:
        return created, True
    found = await session.execute(
        select(Inquiry.id).where(
            Inquiry.organization_id == organization_id, Inquiry.reference == reference
        )
    )
    return found.scalar_one(), False


async def _insert_ledger(
    session: AsyncSession,
    organization_id: uuid.UUID,
    document_id: uuid.UUID,
    record: ValidatedRecord,
    *,
    status: LedgerStatus,
    line_item_id: uuid.UUID | None,
    extra_issues: Sequence[dict[str, Any]] = (),
) -> uuid.UUID | None:
    raw = record.record
    return (
        await session.execute(
            pg_insert(LegacyImportRecord)
            .values(
                organization_id=organization_id,
                source_document_id=document_id,
                idempotency_key=raw.idempotency_key,
                locator={"table": raw.table, "row": raw.row, "source_path": raw.source_path},
                ordinal=raw.ordinal,
                raw_fields=raw.raw_fields,
                normalized=record.normalized.model_dump(mode="json") if record.normalized else None,
                status=status,
                issues=[i.model_dump(mode="json") for i in record.issues] + list(extra_issues),
                line_item_id=line_item_id,
            )
            .on_conflict_do_nothing(
                constraint="uq_legacy_import_records_organization_id_idempotency_key"
            )
            .returning(LegacyImportRecord.id)
        )
    ).scalar_one_or_none()


def _suggestions(name: str, index: Sequence[tuple[uuid.UUID, str]]) -> list[str]:
    """Review hints only: exact normalized match, or high difflib similarity. Never auto-merged."""
    scored = [
        (1.0 if candidate == name else difflib.SequenceMatcher(None, name, candidate).ratio(), sid)
        for sid, candidate in index
    ]
    best = sorted(
        (s for s in scored if s[0] >= SUGGESTION_THRESHOLD), key=lambda s: (-s[0], str(s[1]))
    )
    return [str(sid) for _, sid in best[:MAX_SUGGESTIONS]]


async def _process_batch(
    session: AsyncSession,
    organization_id: uuid.UUID,
    document_id: uuid.UUID,
    batch: Sequence[ValidatedRecord],
    supplier_index: Sequence[tuple[uuid.UUID, str]],
) -> tuple[Counts, Counter[str], Counter[str]]:
    counts, codes, missing = Counts(), Counter[str](), Counter[str]()
    keys = [r.record.idempotency_key for r in batch]
    existing = set(
        (
            await session.execute(
                select(LegacyImportRecord.idempotency_key).where(
                    LegacyImportRecord.organization_id == organization_id,
                    LegacyImportRecord.idempotency_key.in_(keys),
                )
            )
        ).scalars()
    )
    for record in batch:
        if record.record.idempotency_key in existing:
            counts.duplicates += 1
            continue
        if record.status == "quarantined":
            if (
                await _insert_ledger(
                    session,
                    organization_id,
                    document_id,
                    record,
                    status=LedgerStatus.QUARANTINED,
                    line_item_id=None,
                )
                is None
            ):
                counts.duplicates += 1
                continue
            counts.quarantined += 1
            for issue in record.issues:
                if issue.severity == "error":
                    codes[issue.code] += 1
                    if issue.code in _MISSING_FIELD_CODES and issue.field:
                        missing[issue.field] += 1
            continue
        line = record.normalized
        assert line is not None
        try:
            async with session.begin_nested():
                inquiry_id, new_inquiry = await _upsert_inquiry(
                    session, organization_id, line.inquiry_reference
                )
                line_item_id = uuid.uuid4()
                await session.execute(
                    insert(LineItem).values(
                        id=line_item_id,
                        organization_id=organization_id,
                        inquiry_id=inquiry_id,
                        source_document_id=document_id,
                        line_number=line.line_number,
                        description=line.description,
                        quantity=line.quantity,
                        unit=line.unit,
                        target_unit_price=line.target_unit_price,
                        currency=line.currency,
                        needed_by=line.needed_by,
                        raw_fields=record.record.raw_fields,
                        evidence={
                            "source_document_id": str(document_id),
                            "source_path": record.record.source_path,
                            "table": record.record.table,
                            "row": record.record.row,
                            "idempotency_key": record.record.idempotency_key,
                            "line_number_derived": line.line_number_derived,
                        },
                    )
                )
                ledger_id = await _insert_ledger(
                    session,
                    organization_id,
                    document_id,
                    record,
                    status=LedgerStatus.IMPORTED,
                    line_item_id=line_item_id,
                )
                if ledger_id is None:  # concurrent import of the same record won the race
                    raise _Rollback
        except _Rollback:
            counts.duplicates += 1
            continue
        except IntegrityError as exc:
            if LINE_NUMBER_CONSTRAINT not in str(exc.orig):
                raise
            conflict = {
                "code": "DB_LINE_NUMBER_CONFLICT",
                "severity": "error",
                "field": "line_number",
                "message": f"line {line.line_number} already exists on inquiry "
                f"'{line.inquiry_reference}'",
            }
            if (
                await _insert_ledger(
                    session,
                    organization_id,
                    document_id,
                    record,
                    status=LedgerStatus.QUARANTINED,
                    line_item_id=None,
                    extra_issues=[conflict],
                )
                is None
            ):
                counts.duplicates += 1
                continue
            counts.quarantined += 1
            counts.db_conflicts += 1
            codes["DB_LINE_NUMBER_CONFLICT"] += 1
            continue
        counts.inserts += 1
        counts.new_inquiries += int(new_inquiry)
        if line.supplier_name:
            name = normalize_name(line.supplier_name)
            created = await session.execute(
                pg_insert(SupplierReviewCandidate)
                .values(
                    organization_id=organization_id,
                    legacy_import_record_id=ledger_id,
                    raw_name=line.supplier_name,
                    normalized_name=name,
                    suggested_supplier_ids=_suggestions(name, supplier_index),
                )
                .on_conflict_do_nothing(
                    constraint="uq_supplier_review_candidates_organization_id_normalized_name"
                )
                .returning(SupplierReviewCandidate.id)
            )
            counts.review_candidates += int(created.scalar_one_or_none() is not None)
    return counts, codes, missing


async def run_import(
    sessionmaker: async_sessionmaker[AsyncSession],
    organization_id: uuid.UUID,
    workdir: Path,
    *,
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> ImportReport:
    if batch_size < 1:
        raise AppError(ErrorCode.IMPORT_INPUT_INVALID, "batch size must be at least 1")
    manifest = read_manifest(workdir)
    by_file = _group_by_file(read_validated(workdir))
    report = ImportReport("import", str(organization_id))
    report.files_total = len(manifest.files)
    report.files_duplicate_content = sum(
        1 for f in manifest.files if f.status is FileStatus.DUPLICATE_FILE
    )

    async with sessionmaker() as session, session.begin():
        await _require_organization(session, organization_id)
        supplier_index = [
            (sid, name)
            for sid, name in (
                await session.execute(
                    select(Supplier.id, Supplier.normalized_name).where(
                        Supplier.organization_id == organization_id
                    )
                )
            ).all()
        ]

    for entry in _importable(manifest):
        if entry.status is FileStatus.DUPLICATE_FILE:
            continue
        async with sessionmaker() as session, session.begin():
            document_id, created = await _register_document(session, organization_id, entry)
        report.files_new += int(created)
        records = by_file.get(entry.source_path, [])
        for number, batch in enumerate(_batches(records, batch_size), start=1):
            label = f"{entry.source_path}#batch{number}"
            try:
                async with sessionmaker() as session, session.begin():
                    counts, codes, missing = await _process_batch(
                        session, organization_id, document_id, batch, supplier_index
                    )
            except Exception as exc:
                report.failed_batch = label
                logger.error(
                    "import batch rolled back",
                    extra={"batch": label, "error_type": type(exc).__name__},
                )
                await _audit(sessionmaker, organization_id, "legacy.import.failed", report)
                raise AppError(
                    ErrorCode.IMPORT_BATCH_FAILED,
                    f"batch {label} failed ({type(exc).__name__}) and was rolled back; "
                    "earlier batches are committed; fix the cause and re-run to resume",
                ) from exc
            report.records_total += len(batch)
            report.counts.merge(counts)
            report.quarantine_by_code.update(codes)
            report.missing_fields.update(missing)
            report.batches_committed += 1
    await _audit(sessionmaker, organization_id, "legacy.import.completed", report)
    return report


async def _audit(
    sessionmaker: async_sessionmaker[AsyncSession],
    organization_id: uuid.UUID,
    action: str,
    report: ImportReport,
) -> None:
    async with sessionmaker() as session, session.begin():
        session.add(
            AuditLog(
                organization_id=organization_id,
                actor_user_id=None,
                action=action,
                entity_type="legacy_import",
                entity_id=None,
                details=report.to_dict(),
            )
        )


# --------------------------------------------------------------------------- reconcile


async def reconcile(
    sessionmaker: async_sessionmaker[AsyncSession], organization_id: uuid.UUID, workdir: Path
) -> dict[str, Any]:
    """Compare the validated source records with the ledger; ``ok`` only if nothing is missing."""
    manifest = read_manifest(workdir)
    by_file = _group_by_file(read_validated(workdir))
    async with sessionmaker() as session:
        await _require_organization(session, organization_id)
        ledger = {
            key: status
            for key, status in (
                await session.execute(
                    select(LegacyImportRecord.idempotency_key, LegacyImportRecord.status).where(
                        LegacyImportRecord.organization_id == organization_id
                    )
                )
            ).all()
        }
        await session.rollback()
    files: list[dict[str, Any]] = []
    totals = Counter[str]()
    missing_keys: list[str] = []
    for entry in manifest.files:
        rows = by_file.get(entry.source_path, [])
        tally = Counter[str]()
        for record in rows:
            status = ledger.get(record.record.idempotency_key)
            if status is None:
                tally["missing"] += 1
                if len(missing_keys) < 20:
                    missing_keys.append(record.record.idempotency_key)
            elif status is LedgerStatus.IMPORTED:
                tally["imported"] += 1
                tally["expected_valid"] += int(record.status == "valid")
            else:
                tally["quarantined"] += 1
            if status is LedgerStatus.QUARANTINED and record.status == "valid":
                tally["db_rejected"] += 1
        totals.update(tally)
        files.append(
            {
                "source_path": entry.source_path,
                "file_status": entry.status.value,
                "source_records": len(rows),
                "imported": tally["imported"],
                "quarantined": tally["quarantined"],
                "missing": tally["missing"],
                "db_rejected": tally["db_rejected"],
                "file_errors": [e.code for e in entry.errors],
            }
        )
    needs_attention = [
        f["source_path"]
        for f in files
        if f["file_status"] in {"ocr_required", "unsupported", "failed", "parsed_with_errors"}
    ]
    return {
        "ok": totals["missing"] == 0,
        "source_records": sum(f["source_records"] for f in files),
        "imported": totals["imported"],
        "quarantined": totals["quarantined"],
        "missing_from_ledger": totals["missing"],
        "db_rejected": totals["db_rejected"],
        "missing_key_sample": missing_keys,
        "files_needing_attention": needs_attention,
        "files": files,
    }
