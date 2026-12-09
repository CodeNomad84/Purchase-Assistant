"""Upload hardening: malware scanning (clamd protocol), fail-closed behaviour, file validation,
storage isolation. The scanner is a protocol-compatible fake server - real ClamAV is verified
separately and reported as such."""

import io
import logging
import zipfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from procurement.api.app import create_app
from procurement.core.config import Settings
from procurement.core.errors import AppError, ErrorCode
from procurement.models import AuditLog, ImportJob, Organization, SourceDocument
from procurement.seed.run import seed
from procurement.services.imports.clamd import ClamdScanner, parse_address
from procurement.services.imports.files import (
    DisabledScanner,
    NotConfiguredScanner,
    build_scanner,
)
from tests.support.fake_clamd import EICAR, FakeClamd

CSV = b"name,supplier,price,currency,uom\nHex bolt M10x50,Acme Fasteners,1.25,USD,pcs\n"
MANAGER = {"X-Dev-User": "maria.keller@demo.example"}
OTHER = {"X-Dev-User": "admin@other.example"}


@pytest.fixture
async def clamd() -> AsyncIterator[FakeClamd]:
    fake = await FakeClamd().start()
    yield fake
    await fake.stop()


# --- scanner adapter ----------------------------------------------------------------------------


def write(tmp_path: Path, data: bytes) -> Path:
    path = tmp_path / "sample.bin"
    path.write_bytes(data)
    return path


async def test_clean_file(clamd: FakeClamd, tmp_path: Path) -> None:
    scanner = ClamdScanner(clamd.address)
    assert await scanner.scan(write(tmp_path, CSV)) == "clean"
    assert clamd.received == [CSV]  # streamed in full, framing intact
    assert await scanner.ping() is True


async def test_large_file_is_streamed_in_chunks(clamd: FakeClamd, tmp_path: Path) -> None:
    data = b"a,b\n" + b"x" * (3 * 1024 * 1024)
    assert await ClamdScanner(clamd.address).scan(write(tmp_path, data)) == "clean"
    assert clamd.received == [data]


async def test_infected_file_is_rejected_without_leaking_scanner_output(
    clamd: FakeClamd, tmp_path: Path
) -> None:
    with pytest.raises(AppError) as err:
        await ClamdScanner(clamd.address).scan(write(tmp_path, CSV + EICAR))
    assert err.value.code is ErrorCode.MALWARE_DETECTED
    assert "EICAR" not in err.value.message and "Win." not in err.value.message
    assert getattr(err.value.__cause__, "signature", "") == "Win.Test.EICAR_HDB-1"


@pytest.mark.parametrize("mode", ["error", "garbage", "oversize_reply", "drop"])
async def test_malformed_or_error_replies_are_unavailable_not_clean(
    clamd: FakeClamd, tmp_path: Path, mode: str
) -> None:
    clamd.mode = mode
    with pytest.raises(AppError) as err:
        await ClamdScanner(clamd.address).scan(write(tmp_path, CSV))
    assert err.value.code is ErrorCode.MALWARE_SCAN_UNAVAILABLE


async def test_scan_timeout(clamd: FakeClamd, tmp_path: Path) -> None:
    clamd.mode = "hang"
    with pytest.raises(AppError) as err:
        await ClamdScanner(clamd.address, scan_timeout=0.3).scan(write(tmp_path, CSV))
    assert err.value.code is ErrorCode.MALWARE_SCAN_UNAVAILABLE


async def test_connection_refused_and_connect_timeout(tmp_path: Path) -> None:
    with pytest.raises(AppError) as err:
        await ClamdScanner("127.0.0.1:1", connect_timeout=0.5).scan(write(tmp_path, CSV))
    assert err.value.code is ErrorCode.MALWARE_SCAN_UNAVAILABLE
    # 203.0.113.0/24 is reserved documentation space: connect either fails or times out quickly
    with pytest.raises(AppError):
        await ClamdScanner("203.0.113.1:3310", connect_timeout=0.3).scan(write(tmp_path, CSV))


async def test_ping_false_when_down() -> None:
    assert await ClamdScanner("127.0.0.1:1", connect_timeout=0.3).ping() is False


def test_address_parsing() -> None:
    assert parse_address("clamav:3310") == ("clamav", 3310)
    assert parse_address("unix:/run/clamav/clamd.ctl") == "/run/clamav/clamd.ctl"
    for bad in ("nohost", ":3310", "h:0", "h:99999", "h:abc"):
        with pytest.raises(ValueError):
            parse_address(bad)


def test_scanner_factory() -> None:
    base = {"database_url": "postgresql+asyncpg://u:p@h/d", "_env_file": None}
    assert isinstance(build_scanner(Settings(**base)), NotConfiguredScanner)  # type: ignore[arg-type]
    assert isinstance(
        build_scanner(Settings(clamd_address="clamav:3310", **base)),  # type: ignore[arg-type]
        ClamdScanner,
    )


def test_scanner_switch_defaults_on_and_is_configurable(monkeypatch: pytest.MonkeyPatch) -> None:
    base = {"database_url": "postgresql+asyncpg://u:p@h/d", "_env_file": None}
    assert Settings(**base).malware_scan_enabled is True  # type: ignore[arg-type]
    # The kill switch is an environment setting, not merely a constructor argument.
    monkeypatch.setenv("MALWARE_SCAN_ENABLED", "false")
    disabled = Settings(clamd_address="clamav:3310", **base)  # type: ignore[arg-type]
    assert disabled.malware_scan_enabled is False
    assert isinstance(build_scanner(disabled), DisabledScanner)


async def test_disabled_scanner_skips_and_logs_without_a_verdict(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    data = b"name,price\nHex bolt,1.25\n"
    with caplog.at_level(logging.WARNING, logger="procurement.services.imports.files"):
        assert await DisabledScanner().scan(write(tmp_path, data)) == "skipped"
    record = next(r for r in caplog.records if r.getMessage() == "malware_scan_skipped")
    assert record.scanner == "disabled" and record.size_bytes == len(data)
    assert "Hex bolt" not in caplog.text  # the log carries no file content


@pytest.mark.parametrize("env", ["staging", "production"])
def test_production_requires_a_scanner(env: str) -> None:
    kw: dict[str, Any] = {
        "database_url": "postgresql+asyncpg://u:p@h/d",
        "_env_file": None,
        "app_env": env,
        "dev_auth_enabled": False,
        "oidc_issuer": "https://idp.example",
        "oidc_client_id": "c",
        "public_api_url": "https://api.example",
        "web_base_url": "https://app.example",
    }
    with pytest.raises(ValueError, match="CLAMD_ADDRESS"):
        Settings(**kw)
    assert Settings(clamd_address="clamav:3310", **kw).clamd_address == "clamav:3310"


# --- through the API ----------------------------------------------------------------------------


@pytest.fixture
async def api(
    database_url: str,
    engine: AsyncEngine,
    sessionmaker: async_sessionmaker[AsyncSession],
    clamd: FakeClamd,
    tmp_path: Path,
) -> AsyncIterator[tuple[httpx.AsyncClient, Path, async_sessionmaker[AsyncSession]]]:
    from procurement.models import Role, User, UserRoleAssignment

    async with sessionmaker() as session, session.begin():
        await seed(session)
        other = Organization(name="Other Corp", slug="other-corp")
        session.add(other)
        await session.flush()
        demo = (
            await session.execute(select(Organization).where(Organization.slug != "other-corp"))
        ).scalar_one()
        manager = (
            await session.execute(
                select(Role).where(Role.organization_id == demo.id, Role.name == "category_manager")
            )
        ).scalar_one()
        role = Role(organization_id=other.id, name="category_manager")
        user = User(email="admin@other.example", display_name="Other Admin")
        session.add_all([role, user])
        await session.flush()
        from procurement.models import RolePermission

        for rp in (
            await session.execute(
                select(RolePermission).where(RolePermission.role_id == manager.id)
            )
        ).scalars():
            session.add(RolePermission(role_id=role.id, permission_id=rp.permission_id))
        session.add(UserRoleAssignment(organization_id=other.id, user_id=user.id, role_id=role.id))
    storage = tmp_path / "uploads"
    settings = Settings(
        database_url=database_url,
        _env_file=None,
        storage_dir=str(storage),
        clamd_address=clamd.address,
        clamd_scan_timeout_seconds=1.0,
        max_upload_bytes=200_000,
    )
    app = create_app(settings, engine=engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        yield c, storage, sessionmaker


def stored_files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*") if p.is_file()) if root.exists() else []


async def upload(
    c: httpx.AsyncClient, name: str, data: bytes, headers: dict[str, str] = MANAGER
) -> httpx.Response:
    return await c.post("/api/v1/imports", files={"file": (name, data)}, headers=headers)


async def counts(sm: async_sessionmaker[AsyncSession]) -> tuple[int, int]:
    async with sm() as s:
        docs = (await s.execute(select(func.count()).select_from(SourceDocument))).scalar_one()
        jobs = (await s.execute(select(func.count()).select_from(ImportJob))).scalar_one()
        return docs, jobs


async def test_clean_upload_is_scanned_before_storage(api: Any, clamd: FakeClamd) -> None:
    c, root, _ = api
    r = await upload(c, "ok.csv", CSV)
    assert r.status_code == 201, r.text
    assert r.json()["preview"]["processing"]["malware_scan"] == "clean"
    assert clamd.received == [CSV]
    assert len(stored_files(root / "_incoming")) == 0  # temp file cleaned up
    assert len(stored_files(root)) == 1


async def test_infected_upload_is_rejected_and_never_persisted(api: Any, clamd: FakeClamd) -> None:
    c, root, sm = api
    base = await counts(sm)
    r = await upload(c, "bad.csv", CSV + EICAR)
    assert r.status_code == 422 and r.json()["error"]["code"] == "MALWARE_DETECTED"
    assert "EICAR" not in r.text and "clamd" not in r.text.lower()
    assert stored_files(root) == []  # not in the store, not left in the temp area
    assert await counts(sm) == base  # nothing parsed or registered
    async with sm() as s:
        audit = (
            await s.execute(select(AuditLog).where(AuditLog.action == "import.upload_rejected"))
        ).scalar_one()
        assert audit.details["reason"] == "MALWARE_DETECTED"
        assert audit.details["signature"] == "Win.Test.EICAR_HDB-1"
        assert "EICAR-STANDARD" not in str(audit.details)  # no file content in the audit log


@pytest.mark.parametrize("mode", ["error", "garbage", "drop", "hang"])
async def test_scanner_failure_blocks_upload_fail_closed(
    api: Any, clamd: FakeClamd, mode: str
) -> None:
    c, root, sm = api
    base = await counts(sm)
    clamd.mode = mode
    r = await upload(c, "ok.csv", CSV)
    assert r.status_code == 503 and r.json()["error"]["code"] == "MALWARE_SCAN_UNAVAILABLE"
    assert "ok.csv" not in r.json()["error"]["message"]
    assert stored_files(root) == [] and await counts(sm) == base


async def test_scanner_down_blocks_upload(api: Any, clamd: FakeClamd) -> None:
    c, root, sm = api
    base = await counts(sm)
    await clamd.stop()
    r = await upload(c, "ok.csv", CSV)
    assert r.status_code == 503 and stored_files(root) == [] and await counts(sm) == base
    clamd.server = await __import__("asyncio").start_server(clamd._handle, "127.0.0.1", 0)


async def test_oversized_file_rejected_before_scan(api: Any, clamd: FakeClamd) -> None:
    c, root, _sm = api
    r = await upload(c, "big.csv", b"a,b\n" + b"x" * 400_000)
    assert r.status_code == 413 and r.json()["error"]["code"] == "FILE_TOO_LARGE"
    assert clamd.received == [] and stored_files(root) == []


@pytest.mark.parametrize(
    "name",
    ["evil.exe", "page.html", "script.js", "archive.zip", "data.csv.exe", "noextension", "x.xlsm"],
)
async def test_extension_allowlist(api: Any, clamd: FakeClamd, name: str) -> None:
    c, root, _ = api
    r = await upload(c, name, CSV)
    assert r.status_code == 415 and clamd.received == [] and stored_files(root) == []


def zip_bytes(entries: dict[str, bytes], *, compress: bool = True) -> bytes:
    buf = io.BytesIO()
    kind = zipfile.ZIP_DEFLATED if compress else zipfile.ZIP_STORED
    with zipfile.ZipFile(buf, "w", kind) as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return buf.getvalue()


MINIMAL = {"[Content_Types].xml": b"<Types/>", "xl/workbook.xml": b"<workbook/>"}


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("fake.xlsx", b"just text, not a zip"),
        ("fake.csv", b"PK\x03\x04binary"),
        ("fake.csv", b"a,b\n\x00\x01\x02"),
        ("fake.pdf", b"not a pdf"),
        ("truncated.xlsx", zip_bytes(MINIMAL)[:40]),
        ("notworkbook.xlsx", zip_bytes({"hello.txt": b"hi"})),
        ("traversal.xlsx", zip_bytes({**MINIMAL, "../../evil.txt": b"x"})),
        ("absolute.xlsx", zip_bytes({**MINIMAL, "/etc/cron.d/x": b"x"})),
    ],
)
async def test_invalid_signature_or_malformed_archive(
    api: Any, clamd: FakeClamd, name: str, data: bytes
) -> None:
    c, root, sm = api
    base = await counts(sm)
    r = await upload(c, name, data)
    assert r.status_code == 422 and r.json()["error"]["code"] == "FILE_CONTENT_MISMATCH", r.text
    assert stored_files(root) == [] and await counts(sm) == base
    assert clamd.received == []  # cheap structural checks run before the scanner


async def test_zip_bomb_is_rejected(api: Any) -> None:
    c, root, _ = api
    bomb = zip_bytes({**MINIMAL, "xl/worksheets/sheet1.xml": b"0" * (60 * 1024 * 1024)})
    assert len(bomb) < 200_000  # passes the byte limit; only the expansion check can stop it
    r = await upload(c, "bomb.xlsx", bomb)
    assert r.status_code == 422 and stored_files(root) == []


async def test_encrypted_zip_entry_is_rejected(api: Any) -> None:
    c, root, _ = api
    raw = bytearray(zip_bytes(MINIMAL))
    # set the "encrypted" general-purpose flag bit in every local + central directory header
    for sig, off in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        i = 0
        while (i := raw.find(sig, i)) != -1:
            raw[i + off] |= 0x1
            i += 4
    r = await upload(c, "enc.xlsx", bytes(raw))
    assert r.status_code == 422 and stored_files(root) == []


async def test_path_traversal_filename_cannot_choose_storage_location(api: Any) -> None:
    c, root, _sm = api
    r = await upload(c, "../../../../tmp/pwned.csv", CSV)
    assert r.status_code == 201
    (path,) = stored_files(root)
    assert path.is_relative_to(root.resolve())
    assert path.name.endswith(".csv") and "pwned" not in str(path)  # named by content hash only
    assert ".." not in r.json()["filename"] and "/" not in r.json()["filename"]
    assert not Path("/tmp/pwned.csv").exists()


async def test_same_content_cannot_overwrite_or_leak_across_tenants(api: Any) -> None:
    c, root, _sm = api
    mine = await upload(c, "a.csv", CSV)
    theirs = await upload(c, "a.csv", CSV, OTHER)
    assert mine.status_code == theirs.status_code == 201
    assert mine.json()["id"] != theirs.json()["id"]
    files = stored_files(root)
    assert len(files) == 2 and len({f.parent for f in files}) == 2  # one directory per tenant
    # tenant B cannot read, preview, confirm or cancel tenant A's job
    job = mine.json()["id"]
    assert (await c.get(f"/api/v1/imports/{job}", headers=OTHER)).status_code == 404
    assert (await c.post(f"/api/v1/imports/{job}/cancel", headers=OTHER)).status_code == 404
    assert (
        await c.post(f"/api/v1/imports/{job}/preview", json={"mapping": None}, headers=OTHER)
    ).status_code == 404
    assert all(j["id"] != job for j in (await c.get("/api/v1/imports", headers=OTHER)).json())


async def test_corrupt_but_well_signed_xlsx_fails_safely(api: Any) -> None:
    c, _, _ = api
    bad = zip_bytes({**MINIMAL, "xl/worksheets/sheet1.xml": b"<not-valid-xml"})
    r = await upload(c, "corrupt.xlsx", bad)
    assert r.status_code in (201, 422)
    assert "Traceback" not in r.text and "openpyxl" not in r.text
    if r.status_code == 201:
        assert r.json()["preview"]["can_confirm"] is False


async def test_without_a_scanner_preview_says_so(
    database_url: str,
    engine: AsyncEngine,
    sessionmaker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    async with sessionmaker() as session, session.begin():
        await seed(session)
    settings = Settings(database_url=database_url, _env_file=None, storage_dir=str(tmp_path / "u"))
    app = create_app(settings, engine=engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        r = await upload(c, "ok.csv", CSV)
        assert r.json()["preview"]["processing"]["malware_scan"] == "not_configured"


@pytest.fixture
async def unscanned_api(
    database_url: str,
    engine: AsyncEngine,
    sessionmaker: async_sessionmaker[AsyncSession],
    clamd: FakeClamd,
    tmp_path: Path,
) -> AsyncIterator[tuple[httpx.AsyncClient, Path]]:
    """The API with MALWARE_SCAN_ENABLED=false, still pointed at a (fake) clamd."""
    async with sessionmaker() as session, session.begin():
        await seed(session)
    storage = tmp_path / "uploads"
    settings = Settings(
        database_url=database_url,
        _env_file=None,
        storage_dir=str(storage),
        clamd_address=clamd.address,
        malware_scan_enabled=False,
        max_upload_bytes=200_000,
    )
    app = create_app(settings, engine=engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        yield c, storage


async def test_disabled_scanning_accepts_uploads_without_contacting_clamd(
    unscanned_api: Any, clamd: FakeClamd
) -> None:
    c, root = unscanned_api
    r = await upload(c, "ok.csv", CSV)
    assert r.status_code == 201, r.text
    assert r.json()["preview"]["processing"]["malware_scan"] == "skipped"
    assert clamd.connections == 0 and clamd.received == []
    assert len(stored_files(root)) == 1
    # Only the verdict is waived: content the scanner would flag is now accepted deliberately.
    flagged = await upload(c, "eicar.csv", CSV + EICAR)
    assert flagged.status_code == 201, flagged.text
    assert flagged.json()["preview"]["processing"]["malware_scan"] == "skipped"
    assert clamd.connections == 0


@pytest.mark.parametrize(
    ("name", "data", "status", "code"),
    [
        ("evil.exe", CSV, 415, "UNSUPPORTED_FILE_TYPE"),
        ("big.csv", b"a,b\n" + b"x" * 400_000, 413, "FILE_TOO_LARGE"),
        ("fake.pdf", CSV, 422, "FILE_CONTENT_MISMATCH"),
    ],
    ids=["extension", "size", "content"],
)
async def test_disabled_scanning_still_enforces_the_file_policy(
    unscanned_api: Any, name: str, data: bytes, status: int, code: str
) -> None:
    c, root = unscanned_api
    r = await upload(c, name, data)
    assert r.status_code == status, r.text
    assert r.json()["error"]["code"] == code
    assert stored_files(root) == []
