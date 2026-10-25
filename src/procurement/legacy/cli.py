"""Command-line interface for the legacy import pipeline (see scripts/legacy/cli.py)."""

import argparse
import asyncio
import json
import logging
import sys
import uuid
from collections.abc import Sequence
from pathlib import Path

from procurement.core.config import Settings
from procurement.core.errors import AppError, ErrorCode
from procurement.core.logging import configure_logging
from procurement.db.session import create_engine, create_sessionmaker
from procurement.legacy import importer, pipeline
from procurement.legacy.models import ParseOptions
from procurement.legacy.normalize import DateOrder, DecimalLocale, load_unit_aliases
from procurement.legacy.validate import ValidationOptions

EXIT_OK, EXIT_FAILURE, EXIT_USAGE, EXIT_MISMATCH = 0, 1, 2, 3
DELIMITERS = {"comma": ",", "semicolon": ";", "tab": "\t", "pipe": "|"}
logger = logging.getLogger("legacy.cli")


def _delimiter(value: str) -> str:
    resolved = DELIMITERS.get(value.lower(), value)
    if len(resolved) != 1:
        raise argparse.ArgumentTypeError(
            f"delimiter must be one character or one of {sorted(DELIMITERS)}"
        )
    return resolved


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="legacy", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    def add_workdir(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--workdir", type=Path, required=True, help="directory for pipeline artifacts"
        )

    def add_db(p: argparse.ArgumentParser) -> None:
        add_workdir(p)
        p.add_argument(
            "--organization-id",
            type=uuid.UUID,
            required=True,
            help="target organization (operator-selected; verified to exist)",
        )

    m = sub.add_parser("manifest", help="hash and classify source files")
    m.add_argument("--source", type=Path, required=True, help="file or directory")
    m.add_argument("--encoding", default="utf-8-sig", help="CSV text encoding (strict decoding)")
    m.add_argument("--delimiter", type=_delimiter, default=",", help="CSV delimiter")
    add_workdir(m)

    e = sub.add_parser("extract", help="parse files into raw records with provenance")
    add_workdir(e)

    v = sub.add_parser("validate", help="normalize records; quarantine invalid ones")
    v.add_argument(
        "--decimal-locale",
        type=DecimalLocale,
        choices=list(DecimalLocale),
        default=DecimalLocale.AUTO,
    )
    v.add_argument("--date-order", type=DateOrder, choices=list(DateOrder), default=None)
    v.add_argument("--unit-aliases", type=Path, default=None, help="JSON {alias: CANONICAL}")
    add_workdir(v)

    d = sub.add_parser("dry-run", help="report what import would do; writes nothing")
    add_db(d)

    i = sub.add_parser("import", help="import validated records in resumable batches")
    i.add_argument("--batch-size", type=int, default=importer.DEFAULT_BATCH_SIZE)
    add_db(i)

    r = sub.add_parser("reconcile", help="compare source records with the import ledger")
    add_db(r)
    return parser


async def _run_db(args: argparse.Namespace) -> int:
    settings = Settings()
    engine = create_engine(settings)
    sessionmaker = create_sessionmaker(engine)
    try:
        if args.command == "dry-run":
            print(
                pipeline.dump_json(
                    (
                        await importer.dry_run(sessionmaker, args.organization_id, args.workdir)
                    ).to_dict()
                )
            )
        elif args.command == "import":
            report = await importer.run_import(
                sessionmaker, args.organization_id, args.workdir, batch_size=args.batch_size
            )
            print(pipeline.dump_json(report.to_dict()))
        else:
            result = await importer.reconcile(sessionmaker, args.organization_id, args.workdir)
            print(pipeline.dump_json(result))
            return EXIT_OK if result["ok"] else EXIT_MISMATCH
        return EXIT_OK
    finally:
        await engine.dispose()


def _emit_error(code: str, message: str) -> None:
    """Single-line JSON on stderr so wrappers can parse failures reliably."""
    print(json.dumps({"error": {"code": str(code), "message": message}}), file=sys.stderr)


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    configure_logging(level="INFO", json_output=False)
    try:
        if args.command == "manifest":
            manifest = pipeline.build_manifest(
                args.source, ParseOptions(encoding=args.encoding, delimiter=args.delimiter)
            )
            pipeline.write_manifest(args.workdir, manifest)
            print(pipeline.dump_json(pipeline.manifest_summary(manifest)))
        elif args.command == "extract":
            print(pipeline.dump_json(pipeline.manifest_summary(pipeline.extract(args.workdir))))
        elif args.command == "validate":
            print(
                pipeline.dump_json(
                    pipeline.validate(
                        args.workdir,
                        ValidationOptions(
                            decimal_locale=args.decimal_locale,
                            date_order=args.date_order,
                            unit_aliases=load_unit_aliases(args.unit_aliases),
                        ),
                    )
                )
            )
        else:
            return asyncio.run(_run_db(args))
    except AppError as exc:
        _emit_error(exc.code, exc.message)
        return EXIT_FAILURE
    except (FileNotFoundError, NotADirectoryError) as exc:
        _emit_error(ErrorCode.IMPORT_INPUT_INVALID, f"{type(exc).__name__}: {exc.filename}")
        return EXIT_USAGE
    return EXIT_OK
