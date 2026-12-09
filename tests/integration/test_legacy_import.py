import asyncio
import json
import shutil
import uuid
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from procurement.core.errors import AppError, ErrorCode
from procurement.db.base import Base
from procurement.legacy import importer, pipeline
from procurement.legacy.models import ParseOptions, ValidatedRecord
from procurement.legacy.validate import ValidationOptions
from procurement.models import (
    AuditLog,
    Inquiry,
    LegacyImportRecord,
    LineItem,
    SourceDocument,
    Supplier,
    SupplierReviewCandidate,
)
from procurement.models.enums import DocumentStatus, LedgerStatus, SupplierStatus
from procurement.repositories.catalog import (
    InquiryRepository,
    LineItemRepository,
    SupplierRepository,
)
from procurement.schemas.catalog import InquiryCreate, LineItemCreate, SupplierCreate
from tests.fixtures.builders import make_scanned_pdf, make_text_pdf, make_xlsx

SM = async_sessionmaker[AsyncSession]
MakeOrg = Callable[[str], Coroutine[Any, Any, uuid.UUID]]
FIXTURE_CSV = Path(__file__).parent.parent / "fixtures" / "legacy_lines.csv"


def stage(tmp_path: Path, name: str = "work", *, files: dict[str, Path] | None = None) -> Path:
    """Run manifest -> extract -> validate on the CSV fixture (or the given files)."""
    src = tmp_path / f"src_{name}"
    src.mkdir()
    for target, source in (files or {"lines.csv": FIXTURE_CSV}).items():
        (src / target).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(source, src / target)
    work = tmp_path / name
    pipeline.write_manifest(work, pipeline.build_manifest(src, ParseOptions()))
    pipeline.extract(work)
    pipeline.validate(work, ValidationOptions())
    return work


async def counts(sm: SM) -> dict[str, int]:
    async with sm() as s:
        return {
            name: (await s.execute(text(f'SELECT count(*) FROM "{name}"'))).scalar_one()
            for name in sorted(Base.metadata.tables)
        }


async def scalar(sm: SM, stmt: Any) -> Any:
    async with sm() as s:
        return (await s.execute(stmt)).scalar_one()


@pytest.fixture
async def org(make_org: MakeOrg) -> uuid.UUID:
    return await make_org("acme")


async def test_import_creates_business_records_ledger_and_review_candidates(
    sessionmaker: SM, org: uuid.UUID, tmp_path: Path
) -> None:
    work = stage(tmp_path)
    report = await importer.run_import(sessionmaker, org, work)
    assert (report.records_total, report.counts.inserts, report.counts.quarantined) == (6, 3, 3)
    assert (report.counts.new_inquiries, report.counts.duplicates, report.updates) == (2, 0, 0)
    assert report.quarantine_by_code == {
        "AMBIGUOUS_DATE": 1,
        "CURRENCY_MISSING": 1,
        "MISSING_REQUIRED_FIELD": 1,
    }
    assert report.missing_fields == {"quantity": 1, "currency": 1}

    async with sessionmaker() as s:
        items = (await s.execute(select(LineItem).order_by(LineItem.line_number))).scalars().all()
        refs = {i.reference for i in (await s.execute(select(Inquiry))).scalars()}
        doc = (await s.execute(select(SourceDocument))).scalar_one()
        ledger = (await s.execute(select(LegacyImportRecord))).scalars().all()
    assert refs == {"RFQ-1001", "RFQ-1002"}  # the all-quarantined inquiry RFQ-1003 was not created
    assert len(items) == 3 and all(i.organization_id == org for i in items)
    steel = next(i for i in items if i.description == "Steel plate 5mm")
    assert str(steel.target_unit_price) == "1234.5000" and steel.currency == "EUR"
    assert str(steel.needed_by) == "2026-03-15" and steel.unit == "PCS"
    assert steel.raw_fields["Target Price"] == "1.234,50"  # raw observation preserved
    assert steel.evidence["row"] == 4 and steel.evidence["line_number_derived"] is True
    assert steel.source_document_id == doc.id
    assert (
        doc.status is DocumentStatus.PARSED
        and doc.parser_name == "legacy-csv"
        and doc.parser_version == "1.1.0"  # header-row detection bumped the reader
    )
    assert len(doc.sha256) == 64 and doc.origin_ref == "lines.csv"
    assert sorted(r.status.value for r in ledger) == ["imported"] * 3 + ["quarantined"] * 3
    # suppliers are never created automatically; names become review candidates
    assert await scalar(sessionmaker, select(func.count()).select_from(Supplier)) == 0
    names = {c.raw_name for c in (await _all(sessionmaker, SupplierReviewCandidate))}
    assert names == {"Acme GmbH", "Beta Metals"}
    audit = await scalar(
        sessionmaker, select(AuditLog).where(AuditLog.action == "legacy.import.completed")
    )
    assert audit.details["counts"]["inserts"] == 3


async def _all(sm: SM, model: type) -> list[Any]:
    async with sm() as s:
        return list((await s.execute(select(model))).scalars())


async def test_malformed_records_are_quarantined_with_raw_data_and_never_disappear(
    sessionmaker: SM, org: uuid.UUID, tmp_path: Path
) -> None:
    work = stage(tmp_path)
    await importer.run_import(sessionmaker, org, work)
    quarantined = [
        r
        for r in await _all(sessionmaker, LegacyImportRecord)
        if r.status is LedgerStatus.QUARANTINED
    ]
    assert len(quarantined) == 3
    by_row = {r.locator["row"]: r for r in quarantined}
    assert set(by_row) == {5, 6, 7}  # exactly the 3 bad source rows
    missing_qty = by_row[5]
    assert (
        missing_qty.raw_fields["Description"] == "Copper wire 2mm"
        and missing_qty.raw_fields["Qty"] == ""
    )
    assert missing_qty.line_item_id is None and missing_qty.normalized is None
    assert (
        missing_qty.issues[0]["code"] == "MISSING_REQUIRED_FIELD"
        and missing_qty.issues[0]["field"] == "quantity"
    )
    assert by_row[7].issues[0]["code"] == "AMBIGUOUS_DATE"
    # total accounting: every source record is in the ledger
    assert await scalar(sessionmaker, select(func.count()).select_from(LegacyImportRecord)) == 6


async def test_repeated_import_is_idempotent(
    sessionmaker: SM, org: uuid.UUID, tmp_path: Path
) -> None:
    work = stage(tmp_path)
    await importer.run_import(sessionmaker, org, work)
    before = await counts(sessionmaker)
    second = await importer.run_import(sessionmaker, org, work)
    after = await counts(sessionmaker)
    assert (
        second.counts.inserts == 0
        and second.counts.duplicates == 6
        and second.counts.quarantined == 0
    )
    assert second.files_new == 0
    changed = {t for t in before if before[t] != after[t]}
    assert changed == {"audit_logs"}  # only the new run-summary audit entry
    assert after["audit_logs"] == before["audit_logs"] + 1


async def test_same_file_under_another_name_is_a_duplicate(
    sessionmaker: SM, org: uuid.UUID, tmp_path: Path
) -> None:
    await importer.run_import(sessionmaker, org, stage(tmp_path, "first"))
    before = await counts(sessionmaker)
    work2 = stage(tmp_path, "second", files={"archive/renamed_copy.csv": FIXTURE_CSV})
    report = await importer.run_import(sessionmaker, org, work2)
    after = await counts(sessionmaker)
    assert report.counts.duplicates == 6 and report.counts.inserts == 0 and report.files_new == 0
    assert {t for t in before if before[t] != after[t]} == {"audit_logs"}
    assert after["source_documents"] == 1


async def test_duplicate_file_within_one_run_is_skipped(
    sessionmaker: SM, org: uuid.UUID, tmp_path: Path
) -> None:
    work = stage(tmp_path, files={"a.csv": FIXTURE_CSV, "b/dup.csv": FIXTURE_CSV})
    report = await importer.run_import(sessionmaker, org, work)
    assert report.files_duplicate_content == 1 and report.counts.inserts == 3
    assert (await counts(sessionmaker))["source_documents"] == 1


async def test_duplicate_source_record_in_one_stream_creates_one_row(
    sessionmaker: SM, org: uuid.UUID, tmp_path: Path
) -> None:
    work = stage(tmp_path)
    lines = (work / pipeline.VALIDATED_FILE).read_text().splitlines()
    (work / pipeline.VALIDATED_FILE).write_text("\n".join([lines[0], lines[0], *lines[1:]]) + "\n")
    report = await importer.run_import(sessionmaker, org, work, batch_size=100)
    assert report.counts.inserts == 3 and report.counts.duplicates == 1
    assert (await counts(sessionmaker))["line_items"] == 3


async def test_failed_batch_rolls_back_completely_and_import_resumes(
    sessionmaker: SM, org: uuid.UUID, tmp_path: Path
) -> None:
    work = stage(tmp_path)
    original = (work / pipeline.VALIDATED_FILE).read_text()
    # Valid-looking record that PostgreSQL will refuse (unit longer than VARCHAR(32)): an
    # unexpected database error, not a validation failure.
    poisoned = [ValidatedRecord.model_validate_json(line) for line in original.splitlines()]
    target = next(r for r in poisoned if r.status == "valid" and r.record.row == 4)
    assert target.normalized is not None
    bad = target.model_copy(
        update={"normalized": target.normalized.model_copy(update={"unit": "u" * 100})}
    )
    stream = [bad if r is target else r for r in poisoned]
    (work / pipeline.VALIDATED_FILE).write_text("".join(r.model_dump_json() + "\n" for r in stream))

    # batch_size=2 -> batch1 = rows 2,3 (ok); batch2 = rows 4,5 (row 4 poisoned)
    with pytest.raises(AppError) as err:
        await importer.run_import(sessionmaker, org, work, batch_size=2)
    assert err.value.code is ErrorCode.IMPORT_BATCH_FAILED
    assert "lines.csv#batch2" in err.value.message

    c = await counts(sessionmaker)
    assert (
        c["line_items"] == 2 and c["legacy_import_records"] == 2
    )  # batch 1 committed, batch 2 not at all
    assert c["inquiries"] == 1  # RFQ-1002 created inside the failed batch was rolled back too
    failed = await scalar(
        sessionmaker, select(AuditLog).where(AuditLog.action == "legacy.import.failed")
    )
    assert failed.details["failed_batch"] == "lines.csv#batch2"

    (work / pipeline.VALIDATED_FILE).write_text(original)  # operator fixes the cause
    resumed = await importer.run_import(sessionmaker, org, work, batch_size=2)
    assert resumed.counts.duplicates == 2  # batch 1 recognised, not re-imported
    assert resumed.counts.inserts == 1 and resumed.counts.quarantined == 3
    c = await counts(sessionmaker)
    assert (c["line_items"], c["legacy_import_records"], c["inquiries"]) == (3, 6, 2)
    reconciliation = await importer.reconcile(sessionmaker, org, work)
    assert reconciliation["ok"] is True


async def test_dry_run_writes_nothing_and_predicts_the_real_import(
    sessionmaker: SM, org: uuid.UUID, tmp_path: Path
) -> None:
    work = stage(tmp_path)
    before = await counts(sessionmaker)
    predicted = await importer.dry_run(sessionmaker, org, work)
    assert await counts(sessionmaker) == before  # EVERY table unchanged, audit log included
    assert predicted.mode == "dry-run"
    assert (
        predicted.counts.inserts,
        predicted.counts.new_inquiries,
        predicted.counts.quarantined,
        predicted.counts.duplicates,
        predicted.updates,
    ) == (3, 2, 3, 0, 0)
    assert predicted.counts.review_candidates == 2 and predicted.files_new == 1
    assert predicted.missing_fields == {"quantity": 1, "currency": 1}
    assert predicted.quarantine_by_code == {
        "AMBIGUOUS_DATE": 1,
        "CURRENCY_MISSING": 1,
        "MISSING_REQUIRED_FIELD": 1,
    }

    actual = await importer.run_import(sessionmaker, org, work)
    for name in ("inserts", "new_inquiries", "quarantined", "duplicates", "review_candidates"):
        assert getattr(actual.counts, name) == getattr(predicted.counts, name), name

    again = await importer.dry_run(sessionmaker, org, work)
    assert (again.counts.inserts, again.counts.duplicates, again.files_new) == (0, 6, 0)


async def test_dry_run_is_enforced_read_only_by_the_database(
    sessionmaker: SM, org: uuid.UUID
) -> None:
    async with sessionmaker() as s:
        await s.execute(text("SET TRANSACTION READ ONLY"))
        with pytest.raises(Exception, match="read-only transaction"):
            await s.execute(text("INSERT INTO organizations (name, slug) VALUES ('x', 'x')"))


async def test_existing_line_number_in_database_is_quarantined_not_overwritten(
    sessionmaker: SM, org: uuid.UUID, tmp_path: Path
) -> None:
    async with sessionmaker() as s, s.begin():
        inquiry = await InquiryRepository(s, org).add(
            InquiryCreate(reference="RFQ-1001"), created_by=None
        )
        await LineItemRepository(s, org).add(
            inquiry.id, LineItemCreate(line_number=1, description="Hand-entered", quantity=1)
        )
    work = stage(tmp_path)
    predicted = await importer.dry_run(sessionmaker, org, work)
    report = await importer.run_import(sessionmaker, org, work)
    assert (
        report.counts.inserts == 2
        and report.counts.db_conflicts == 1
        and report.counts.quarantined == 4
    )
    assert predicted.counts.db_conflicts == 1 and predicted.counts.inserts == 2
    assert report.quarantine_by_code["DB_LINE_NUMBER_CONFLICT"] == 1
    async with sessionmaker() as s:
        assert (
            await s.execute(
                select(LineItem.description).where(
                    LineItem.line_number == 1, LineItem.inquiry_id == inquiry.id
                )
            )
        ).scalar_one() == "Hand-entered"  # not overwritten
    conflict = next(
        r
        for r in await _all(sessionmaker, LegacyImportRecord)
        if any(i["code"] == "DB_LINE_NUMBER_CONFLICT" for i in r.issues)
    )
    assert (
        conflict.status is LedgerStatus.QUARANTINED
        and conflict.raw_fields["Description"] == "Hex bolt M8x40"
    )


async def test_two_tenants_import_the_same_source_independently(
    sessionmaker: SM, make_org: MakeOrg, tmp_path: Path
) -> None:
    a, b = await make_org("tenant-a"), await make_org("tenant-b")
    work = stage(tmp_path)
    ra = await importer.run_import(sessionmaker, a, work)
    rb = await importer.run_import(sessionmaker, b, work)
    assert ra.counts.inserts == rb.counts.inserts == 3 and rb.counts.duplicates == 0
    async with sessionmaker() as s:
        for org in (a, b):
            n = (
                await s.execute(
                    select(func.count())
                    .select_from(LineItem)
                    .where(LineItem.organization_id == org)
                )
            ).scalar_one()
            assert n == 3
        # no line item points at another tenant's inquiry/document
        mismatched = (
            await s.execute(
                text(
                    "SELECT count(*) FROM line_items li JOIN inquiries i ON i.id = li.inquiry_id "
                    "WHERE li.organization_id <> i.organization_id"
                )
            )
        ).scalar_one()
        assert mismatched == 0
    assert (await importer.reconcile(sessionmaker, a, work))["ok"] is True


async def test_unknown_organization_is_rejected_before_any_write(
    sessionmaker: SM, tmp_path: Path
) -> None:
    work = stage(tmp_path)
    for call in (importer.run_import, importer.dry_run, importer.reconcile):
        with pytest.raises(AppError) as err:
            await call(sessionmaker, uuid.uuid4(), work)  # type: ignore[operator]
        assert err.value.code is ErrorCode.ORGANIZATION_NOT_FOUND
    assert (await counts(sessionmaker))["source_documents"] == 0


async def test_supplier_names_produce_suggestions_but_never_merge(
    sessionmaker: SM, org: uuid.UUID, tmp_path: Path
) -> None:
    async with sessionmaker() as s, s.begin():
        exact = await SupplierRepository(s, org).add(SupplierCreate(name="ACME  GmbH"))
        near = await SupplierRepository(s, org).add(SupplierCreate(name="Beta Metal"))
        await SupplierRepository(s, org).add(SupplierCreate(name="Unrelated Corp"))
    await importer.run_import(sessionmaker, org, stage(tmp_path))
    candidates = {c.raw_name: c for c in await _all(sessionmaker, SupplierReviewCandidate)}
    assert candidates["Acme GmbH"].suggested_supplier_ids == [str(exact.id)]
    assert candidates["Beta Metals"].suggested_supplier_ids == [str(near.id)]  # similar, not merged
    suppliers = await _all(sessionmaker, Supplier)
    assert len(suppliers) == 3 and all(s.status is SupplierStatus.PENDING_REVIEW for s in suppliers)


async def test_reconcile_detects_records_missing_from_the_ledger(
    sessionmaker: SM, org: uuid.UUID, tmp_path: Path
) -> None:
    work = stage(tmp_path)
    before_import = await importer.reconcile(sessionmaker, org, work)
    assert before_import["ok"] is False and before_import["missing_from_ledger"] == 6
    await importer.run_import(sessionmaker, org, work)
    ok = await importer.reconcile(sessionmaker, org, work)
    assert (ok["ok"], ok["imported"], ok["quarantined"], ok["missing_from_ledger"]) == (
        True,
        3,
        3,
        0,
    )
    async with sessionmaker() as s, s.begin():  # simulate loss of a quarantined ledger row
        await s.execute(
            text(
                "DELETE FROM legacy_import_records WHERE status = 'quarantined' AND (locator->>'row')::int = 5"
            )
        )
    broken = await importer.reconcile(sessionmaker, org, work)
    assert (
        broken["ok"] is False
        and broken["missing_from_ledger"] == 1
        and len(broken["missing_key_sample"]) == 1
    )


async def test_concurrent_imports_of_the_same_source_do_not_duplicate(
    sessionmaker: SM, org: uuid.UUID, tmp_path: Path
) -> None:
    work = stage(tmp_path)
    reports = await asyncio.gather(
        *(importer.run_import(sessionmaker, org, work) for _ in range(3))
    )
    c = await counts(sessionmaker)
    assert (c["line_items"], c["legacy_import_records"], c["source_documents"], c["inquiries"]) == (
        3,
        6,
        1,
        2,
    )
    assert sum(r.counts.inserts for r in reports) == 3
    assert (await importer.reconcile(sessionmaker, org, work))["ok"] is True


async def test_xlsx_text_pdf_and_scanned_pdf_end_to_end(
    sessionmaker: SM, org: uuid.UUID, tmp_path: Path
) -> None:
    fixtures = tmp_path / "gen"
    fixtures.mkdir()
    work = stage(
        tmp_path,
        files={
            "b.xlsx": make_xlsx(fixtures / "b.xlsx"),
            "c.pdf": make_text_pdf(fixtures / "c.pdf"),
            "scan.pdf": make_scanned_pdf(fixtures / "scan.pdf"),
        },
    )
    report = await importer.run_import(sessionmaker, org, work)
    assert report.files_new == 3 and report.counts.inserts == 5 and report.counts.quarantined == 0
    docs = {d.origin_ref: d for d in await _all(sessionmaker, SourceDocument)}
    assert docs["scan.pdf"].status is DocumentStatus.OCR_REQUIRED
    assert docs["scan.pdf"].processing_errors[0]["code"] == "OCR_REQUIRED"
    assert (
        docs["b.xlsx"].parser_name == "legacy-xlsx"
        and docs["c.pdf"].parser_name == "legacy-pdf-text"
    )
    recon = await importer.reconcile(sessionmaker, org, work)
    assert recon["ok"] is True and recon["files_needing_attention"] == ["scan.pdf"]
    assert json.dumps(recon)  # report is JSON-serialisable


async def test_batch_size_must_be_positive(
    sessionmaker: SM, org: uuid.UUID, tmp_path: Path
) -> None:
    with pytest.raises(AppError) as err:
        await importer.run_import(sessionmaker, org, stage(tmp_path), batch_size=0)
    assert err.value.code is ErrorCode.IMPORT_INPUT_INVALID
