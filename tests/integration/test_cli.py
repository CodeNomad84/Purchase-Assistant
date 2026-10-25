"""End-to-end run of the six CLI commands against a real database."""

import asyncio
import json
import shutil
import uuid
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from procurement.legacy.cli import main
from procurement.models import LineItem
from tests.fixtures.builders import make_scanned_pdf, make_text_pdf, make_xlsx

FIXTURE_CSV = Path(__file__).parent.parent / "fixtures" / "legacy_lines.csv"


async def cli(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, Any]:
    capsys.readouterr()
    code = await asyncio.to_thread(main, list(argv))
    out = capsys.readouterr().out
    return code, json.loads(out) if out.strip() else None


async def test_full_cli_flow(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    database_url: str,
    sessionmaker: async_sessionmaker[AsyncSession],
    make_org: Callable[[str], Coroutine[Any, Any, uuid.UUID]],
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("DATABASE_URL", database_url)
    org = await make_org("cli-org")
    src, work = tmp_path / "src", tmp_path / "work"
    src.mkdir()
    shutil.copy(FIXTURE_CSV, src / "lines.csv")
    make_xlsx(src / "lines.xlsx")
    make_text_pdf(src / "lines.pdf")
    make_scanned_pdf(src / "scan.pdf")
    common = ["--workdir", str(work)]
    db = [*common, "--organization-id", str(org)]

    code, out = await cli(capsys, "manifest", "--source", str(src), *common)
    assert code == 0 and out["files"] == 4 and out["by_status"] == {"pending": 4}

    code, out = await cli(capsys, "extract", *common)
    assert (
        code == 0
        and out["by_status"] == {"ocr_required": 1, "parsed": 3}
        and out["records"] == 6 + 3 + 2
    )

    code, out = await cli(capsys, "validate", *common)
    assert code == 0 and (out["valid"], out["quarantined"]) == (8, 3)

    code, out = await cli(capsys, "dry-run", *db)
    assert code == 0 and out["counts"]["inserts"] == 8
    async with sessionmaker() as s:
        assert (await s.execute(select(func.count()).select_from(LineItem))).scalar_one() == 0

    code, out = await cli(capsys, "reconcile", *db)
    assert code == 3 and out["ok"] is False  # nothing imported yet

    code, out = await cli(capsys, "import", "--batch-size", "3", *db)
    assert code == 0 and out["counts"]["inserts"] == 8 and out["batches_committed"] >= 4

    code, out = await cli(capsys, "reconcile", *db)
    assert code == 0 and out["ok"] is True and out["files_needing_attention"] == ["scan.pdf"]

    code, out = await cli(capsys, "import", *db)  # repeat
    assert code == 0 and out["counts"]["inserts"] == 0 and out["counts"]["duplicates"] == 11


async def test_cli_reports_stable_error_codes(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    database_url: str,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("DATABASE_URL", database_url)
    code = await asyncio.to_thread(
        main, ["manifest", "--source", str(tmp_path / "nope"), "--workdir", str(tmp_path / "w")]
    )
    err = json.loads(capsys.readouterr().err.strip().splitlines()[-1])
    assert code == 2 and err["error"]["code"] == "IMPORT_INPUT_INVALID"

    src = tmp_path / "src"
    src.mkdir()
    shutil.copy(FIXTURE_CSV, src / "l.csv")
    for argv in (
        ["manifest", "--source", str(src), "--workdir", str(tmp_path / "w")],
        ["extract", "--workdir", str(tmp_path / "w")],
        ["validate", "--workdir", str(tmp_path / "w")],
    ):
        assert await asyncio.to_thread(main, argv) == 0
    capsys.readouterr()
    code = await asyncio.to_thread(
        main, ["import", "--workdir", str(tmp_path / "w"), "--organization-id", str(uuid.uuid4())]
    )
    err = json.loads(capsys.readouterr().err.strip().splitlines()[-1])
    assert code == 1 and err["error"]["code"] == "ORGANIZATION_NOT_FOUND"


async def test_cli_never_prints_the_database_password(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://user:hunter2secret@127.0.0.1:1/none")
    src = tmp_path / "src"
    src.mkdir()
    shutil.copy(FIXTURE_CSV, src / "l.csv")
    work = str(tmp_path / "w")
    for argv in (
        ["manifest", "--source", str(src), "--workdir", work],
        ["extract", "--workdir", work],
        ["validate", "--workdir", work],
    ):
        await asyncio.to_thread(main, argv)
    capsys.readouterr()
    with pytest.raises(Exception):
        await asyncio.to_thread(
            main, ["dry-run", "--workdir", work, "--organization-id", str(uuid.uuid4())]
        )
    captured = capsys.readouterr()
    assert "hunter2secret" not in captured.out + captured.err
