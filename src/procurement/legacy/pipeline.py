"""File-level stages of the legacy pipeline: manifest -> extract -> validate.

Stages communicate through a work directory (manifest.json plus JSONL files). None of them
touches the database; see :mod:`procurement.legacy.importer` for dry-run/import/reconcile.
"""

import hashlib
import json
import logging
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Final

from procurement.core.clock import utcnow
from procurement.legacy.models import (
    FileKind,
    FileStatus,
    Issue,
    Manifest,
    ManifestFile,
    ParseOptions,
    RawRecord,
    ValidatedRecord,
)
from procurement.legacy.parsers import csv_parser, pdf_parser, xlsx_parser
from procurement.legacy.parsers.base import FileParser
from procurement.legacy.parsers.ocr import OcrProvider
from procurement.legacy.validate import ValidationOptions, validate_records

logger = logging.getLogger(__name__)

MANIFEST_FILE: Final = "manifest.json"
EXTRACTED_FILE: Final = "extracted.jsonl"
VALIDATED_FILE: Final = "validated.jsonl"
QUARANTINE_FILE: Final = "quarantine.jsonl"

_KINDS: Final = {
    ".csv": (FileKind.CSV, "text/csv", csv_parser.PARSER_NAME, csv_parser.PARSER_VERSION),
    ".xlsx": (
        FileKind.XLSX,
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        xlsx_parser.PARSER_NAME,
        xlsx_parser.PARSER_VERSION,
    ),
    ".pdf": (FileKind.PDF, "application/pdf", pdf_parser.PARSER_NAME, pdf_parser.PARSER_VERSION),
}
SKIPPED_NAMES: Final = frozenset({"manifest.json"})


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def atomic_write_text(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def build_manifest(source: Path, options: ParseOptions) -> Manifest:
    """Hash and classify every file under ``source`` (a directory or a single file).

    Unsupported file types are listed with status ``unsupported`` rather than ignored. Files with
    identical content are marked ``duplicate_file`` and point at the first path (sorted order).
    """
    source = source.resolve()
    if source.is_file():
        root, paths = source.parent, [source]
    elif source.is_dir():
        root = source
        paths = sorted(p for p in source.rglob("*") if p.is_file() and p.name not in SKIPPED_NAMES)
    else:
        raise FileNotFoundError(f"source not found: {source}")

    entries: list[ManifestFile] = []
    first_by_hash: dict[str, str] = {}
    for path in sorted(paths, key=lambda p: p.relative_to(root).as_posix()):
        rel = path.relative_to(root).as_posix()
        digest = sha256_file(path)
        kind, media, parser, version = _KINDS.get(
            path.suffix.lower(), (FileKind.UNSUPPORTED, "application/octet-stream", None, None)
        )
        entry = ManifestFile(
            source_path=rel,
            sha256=digest,
            size_bytes=path.stat().st_size,
            kind=kind,
            media_type=media,
            parser_name=parser,
            parser_version=version,
        )
        if kind is FileKind.UNSUPPORTED:
            entry = entry.model_copy(
                update={
                    "status": FileStatus.UNSUPPORTED,
                    "errors": [
                        Issue(
                            code="UNSUPPORTED_FILE_TYPE", message=f"no parser for '{path.suffix}'"
                        )
                    ],
                }
            )
        elif digest in first_by_hash:
            entry = entry.model_copy(
                update={"status": FileStatus.DUPLICATE_FILE, "duplicate_of": first_by_hash[digest]}
            )
        else:
            first_by_hash[digest] = rel
        entries.append(entry)
    return Manifest(generated_at=utcnow(), source_root=str(root), options=options, files=entries)


def write_manifest(workdir: Path, manifest: Manifest) -> None:
    workdir.mkdir(parents=True, exist_ok=True)
    atomic_write_text(workdir / MANIFEST_FILE, manifest.model_dump_json(indent=2))


def read_manifest(workdir: Path) -> Manifest:
    return Manifest.model_validate_json((workdir / MANIFEST_FILE).read_text(encoding="utf-8"))


def _parser_for(kind: FileKind, ocr: OcrProvider | None) -> FileParser:
    if kind is FileKind.CSV:
        return csv_parser.CsvParser()
    if kind is FileKind.XLSX:
        return xlsx_parser.XlsxParser()
    return pdf_parser.PdfParser(ocr)


def extract(workdir: Path, *, ocr: OcrProvider | None = None) -> Manifest:
    """Parse every parseable file listed in the manifest (safe to re-run).

    Raw records go to ``extracted.jsonl``;
    per-file status, parser version, errors and counts are written back to the manifest."""
    manifest = read_manifest(workdir)
    root = Path(manifest.source_root)
    updated: list[ManifestFile] = []
    lines: list[str] = []
    for entry in manifest.files:
        if entry.status is FileStatus.DUPLICATE_FILE or entry.kind is FileKind.UNSUPPORTED:
            updated.append(
                entry
            )  # classified at manifest time; nothing to parse (idempotent re-run)
            continue
        path = root / entry.source_path
        try:
            current_hash = sha256_file(path)
        except OSError as exc:
            updated.append(
                _failed(entry, "FILE_UNREADABLE", f"cannot read file ({type(exc).__name__})")
            )
            continue
        if current_hash != entry.sha256:
            updated.append(
                _failed(entry, "FILE_CHANGED", "content changed since the manifest was built")
            )
            continue
        result = _parser_for(entry.kind, ocr).parse(
            path, file_sha256=entry.sha256, source_path=entry.source_path, options=manifest.options
        )
        lines.extend(r.model_dump_json() for r in result.records)
        updated.append(
            entry.model_copy(
                update={
                    "status": result.status,
                    "parser_name": result.parser_name,
                    "parser_version": result.parser_version,
                    "errors": result.errors,
                    "record_count": len(result.records),
                    "blank_rows_skipped": result.blank_rows_skipped,
                }
            )
        )
        logger.info(
            "file extracted",
            extra={
                "file": entry.source_path,
                "status": result.status,
                "records": len(result.records),
            },
        )
    atomic_write_text(workdir / EXTRACTED_FILE, "".join(line + "\n" for line in lines))
    manifest = manifest.model_copy(update={"files": updated})
    write_manifest(workdir, manifest)
    return manifest


def _failed(entry: ManifestFile, code: str, message: str) -> ManifestFile:
    return entry.model_copy(
        update={"status": FileStatus.FAILED, "errors": [Issue(code=code, message=message)]}
    )


def read_extracted(workdir: Path) -> Iterator[RawRecord]:
    with (workdir / EXTRACTED_FILE).open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                yield RawRecord.model_validate_json(line)


def read_validated(workdir: Path) -> Iterator[ValidatedRecord]:
    with (workdir / VALIDATED_FILE).open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                yield ValidatedRecord.model_validate_json(line)


def validate(workdir: Path, options: ValidationOptions) -> dict[str, object]:
    """Normalize every extracted record; split into validated.jsonl and quarantine.jsonl."""
    results = validate_records(read_extracted(workdir), options)
    atomic_write_text(
        workdir / VALIDATED_FILE, "".join(r.model_dump_json() + "\n" for r in results)
    )
    quarantined = [r for r in results if r.status == "quarantined"]
    atomic_write_text(
        workdir / QUARANTINE_FILE, "".join(r.model_dump_json() + "\n" for r in quarantined)
    )
    codes: dict[str, int] = {}
    for record in quarantined:
        for issue in record.issues:
            if issue.severity == "error":
                codes[issue.code] = codes.get(issue.code, 0) + 1
    return {
        "records_total": len(results),
        "valid": len(results) - len(quarantined),
        "quarantined": len(quarantined),
        "quarantine_issue_counts": dict(sorted(codes.items())),
    }


def manifest_summary(manifest: Manifest) -> dict[str, object]:
    by_status: dict[str, int] = {}
    for entry in manifest.files:
        by_status[entry.status] = by_status.get(entry.status, 0) + 1
    return {
        "files": len(manifest.files),
        "by_status": dict(sorted(by_status.items())),
        "records": sum(f.record_count for f in manifest.files),
    }


def dump_json(payload: object) -> str:
    return json.dumps(payload, indent=2, sort_keys=True, default=str)
