import json
import shutil
from pathlib import Path

from procurement.core.config import Settings
from procurement.core.logging import JsonFormatter, redact
from procurement.legacy import pipeline
from procurement.legacy.models import FileKind, FileStatus, ParseOptions, idempotency_key
from procurement.legacy.validate import ValidationOptions
from tests.fixtures.builders import make_scanned_pdf, make_text_pdf, make_xlsx

FIXTURE_CSV = Path(__file__).parent.parent / "fixtures" / "legacy_lines.csv"


def make_source(tmp_path: Path) -> Path:
    src = tmp_path / "src"
    (src / "sub").mkdir(parents=True)
    shutil.copy(FIXTURE_CSV, src / "a_lines.csv")
    shutil.copy(FIXTURE_CSV, src / "sub" / "copy_of_lines.csv")  # same content, other path
    make_xlsx(src / "b.xlsx")
    make_text_pdf(src / "c.pdf")
    make_scanned_pdf(src / "scan.pdf")
    (src / "notes.docx").write_bytes(b"not supported")
    return src


def test_manifest_hashes_classifies_and_flags_duplicates(tmp_path: Path) -> None:
    manifest = pipeline.build_manifest(make_source(tmp_path), ParseOptions())
    by_path = {f.source_path: f for f in manifest.files}
    assert set(by_path) == {
        "a_lines.csv",
        "sub/copy_of_lines.csv",
        "b.xlsx",
        "c.pdf",
        "scan.pdf",
        "notes.docx",
    }
    assert all(len(f.sha256) == 64 for f in manifest.files)
    assert by_path["a_lines.csv"].status is FileStatus.PENDING
    dup = by_path["sub/copy_of_lines.csv"]
    assert dup.status is FileStatus.DUPLICATE_FILE
    assert dup.duplicate_of == "a_lines.csv"
    assert by_path["notes.docx"].kind is FileKind.UNSUPPORTED
    assert by_path["notes.docx"].status is FileStatus.UNSUPPORTED  # listed, not ignored
    assert by_path["b.xlsx"].parser_version == "1.1.0"  # header detection bumped the reader


def test_extract_records_status_and_is_rerunnable(tmp_path: Path) -> None:
    work = tmp_path / "work"
    pipeline.write_manifest(work, pipeline.build_manifest(make_source(tmp_path), ParseOptions()))
    first = pipeline.extract(work)
    statuses = {f.source_path: f.status for f in first.files}
    assert statuses == {
        "a_lines.csv": FileStatus.PARSED,
        "sub/copy_of_lines.csv": FileStatus.DUPLICATE_FILE,
        "b.xlsx": FileStatus.PARSED,
        "c.pdf": FileStatus.PARSED,
        "scan.pdf": FileStatus.OCR_REQUIRED,
        "notes.docx": FileStatus.UNSUPPORTED,
    }
    records_first = (work / pipeline.EXTRACTED_FILE).read_text()
    assert len(records_first.splitlines()) == 6 + 3 + 2  # csv + xlsx + pdf; dup/scan/docx add none
    second = pipeline.extract(work)  # idempotent
    assert (work / pipeline.EXTRACTED_FILE).read_text() == records_first
    assert second.files == first.files


def test_extract_detects_file_changed_since_manifest(tmp_path: Path) -> None:
    src = make_source(tmp_path)
    work = tmp_path / "work"
    pipeline.write_manifest(work, pipeline.build_manifest(src, ParseOptions()))
    (src / "a_lines.csv").write_text("tampered\n")
    manifest = pipeline.extract(work)
    entry = next(f for f in manifest.files if f.source_path == "a_lines.csv")
    assert entry.status is FileStatus.FAILED
    assert entry.errors[0].code == "FILE_CHANGED"


def test_idempotency_key_depends_on_content_not_path(tmp_path: Path) -> None:
    work = tmp_path / "work"
    pipeline.write_manifest(work, pipeline.build_manifest(make_source(tmp_path), ParseOptions()))
    pipeline.extract(work)
    keys = [r.idempotency_key for r in pipeline.read_extracted(work)]
    assert len(keys) == len(set(keys))  # unique within a run
    manifest = pipeline.read_manifest(work)
    sha = next(f.sha256 for f in manifest.files if f.source_path == "a_lines.csv")
    assert keys[0] == idempotency_key(sha, "csv", 2)
    # Rebuilding the work dir from a renamed copy yields identical keys for identical content.
    other = tmp_path / "other"
    other.mkdir()
    shutil.copy(FIXTURE_CSV, other / "renamed_elsewhere.csv")
    work2 = tmp_path / "work2"
    pipeline.write_manifest(work2, pipeline.build_manifest(other, ParseOptions()))
    pipeline.extract(work2)
    assert [r.idempotency_key for r in pipeline.read_extracted(work2)] == keys[:6]


def test_validate_splits_valid_and_quarantine_files(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    shutil.copy(FIXTURE_CSV, src / "lines.csv")
    work = tmp_path / "work"
    pipeline.write_manifest(work, pipeline.build_manifest(src, ParseOptions()))
    pipeline.extract(work)
    summary = pipeline.validate(work, ValidationOptions())
    assert summary == {
        "records_total": 6,
        "valid": 3,
        "quarantined": 3,
        "quarantine_issue_counts": {
            "AMBIGUOUS_DATE": 1,
            "CURRENCY_MISSING": 1,
            "MISSING_REQUIRED_FIELD": 1,
        },
    }
    quarantine = [
        json.loads(line) for line in (work / pipeline.QUARANTINE_FILE).read_text().splitlines()
    ]
    assert len(quarantine) == 3
    assert all(q["record"]["raw_fields"] and q["issues"] for q in quarantine)


def test_redaction_masks_url_passwords() -> None:
    assert redact("connect postgresql+asyncpg://user:s3cret@host/db failed") == (
        "connect postgresql+asyncpg://user:***@host/db failed"
    )
    record = __import__("logging").LogRecord(
        "x", 20, "f", 1, "dsn=%s", ("postgresql://u:pw@h/d",), None
    )
    assert "pw" not in JsonFormatter().format(record)


def test_settings_validation_does_not_echo_credentials(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import pydantic

    monkeypatch.setenv("DATABASE_URL", "mysql://root:hunter2@h/db")
    try:
        Settings(_env_file=None)  # type: ignore[call-arg]
    except pydantic.ValidationError as exc:
        assert "hunter2" not in str(exc)
    else:
        raise AssertionError("expected a validation error")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:pw@h/db")
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert "pw" not in repr(settings)
