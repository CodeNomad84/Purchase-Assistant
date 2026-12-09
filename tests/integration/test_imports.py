import asyncio
import base64
import hashlib
import io
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from openpyxl import Workbook
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from procurement.api.app import create_app
from procurement.core.config import Settings
from procurement.core.text import normalize_name
from procurement.models import (
    AuditLog,
    HistoricalQuote,
    ImportJob,
    Organization,
    Permission,
    Product,
    ProductAlias,
    Role,
    Supplier,
    SupplierProduct,
    User,
    UserRoleAssignment,
)
from procurement.models.enums import SupplierStatus
from procurement.seed.run import seed
from tests.fixtures.builders import make_scanned_pdf

MANAGER = {"X-Dev-User": "maria.keller@demo.example"}
BUYER = {"X-Dev-User": "omar.haddad@demo.example"}
VIEWER = {"X-Dev-User": "lena.novak@demo.example"}

HEADER = "Name,Product Code,Manufacturer,Category,Unit,Supplier,Unit Price,Currency,MOQ,Lead Time,Quote Date\n"
CATALOG_CSV = (
    HEADER
    + "Hex bolt M12x60 A2,FX-HB-M12-60,Brandt Fasteners,Fasteners,pcs,Brandt Fasteners GmbH,0.45,EUR,500,7,2026-09-15\n"
    + "Hex bolt M12x60 A2,FX-HB-M12-60,Brandt Fasteners,Fasteners,pcs,Northern Bolt Co,0.41,EUR,1000,12,2026-09-16\n"
    + "Gasket 80mm,,Seal Works,Sealing,pcs,,,,,,\n"
)


EXTRA_SUPPLIERS = ("Northern Bolt Co", "تأمین‌کننده نمونه الف", "تأمین‌کننده نمونه ب")

# A real 1x1 PNG: the upload policy checks the magic bytes, and a vision model would need a decodable
# image, so the fixture is a genuine (if empty) picture rather than a stub header.
PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFAAH/q842iQAAAABJRU5ErkJggg=="
)


def settings_for(url: str, **kw: Any) -> Settings:
    return Settings(database_url=url, _env_file=None, **kw)


@pytest.fixture
async def make_client(
    database_url: str,
    engine: AsyncEngine,
    sessionmaker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> AsyncIterator[Any]:
    async with sessionmaker() as session, session.begin():
        await seed(session)
        org_id = (await session.execute(select(Organization.id))).scalar_one()
        for name in EXTRA_SUPPLIERS:  # suppliers must pre-exist: imports never create them
            session.add(
                Supplier(
                    organization_id=org_id,
                    name=name,
                    normalized_name=normalize_name(name),
                    status=SupplierStatus.PENDING_REVIEW,
                )
            )
    clients: list[httpx.AsyncClient] = []

    def _make(**settings: Any) -> httpx.AsyncClient:
        settings.setdefault("storage_dir", str(tmp_path / "uploads"))
        app = create_app(settings_for(database_url, **settings), engine=engine)
        c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")
        clients.append(c)
        return c

    yield _make
    for c in clients:
        await c.aclose()


@pytest.fixture
def client(make_client: Any) -> httpx.AsyncClient:
    return make_client()  # type: ignore[no-any-return]


async def upload(
    client: httpx.AsyncClient,
    content: bytes,
    name: str = "catalog.csv",
    headers: dict[str, str] = MANAGER,
    **form: str,
) -> httpx.Response:
    return await client.post(
        "/api/v1/imports", files={"file": (name, content)}, data=form, headers=headers
    )


async def confirm(
    client: httpx.AsyncClient, job: dict[str, Any], ack: bool = False, sha: str | None = None
) -> httpx.Response:
    return await client.post(
        f"/api/v1/imports/{job['id']}/confirm",
        json={
            "preview_sha256": sha or job["preview"]["preview_sha256"],
            "acknowledge_rejected_rows": ack,
        },
        headers=MANAGER,
    )


async def count(sm: async_sessionmaker[AsyncSession], model: type) -> int:
    async with sm() as s:
        return int((await s.execute(select(func.count()).select_from(model))).scalar_one())


def xlsx_bytes(rows: list[list[object]]) -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def table_pdf(path: Path, rows: list[list[str]]) -> bytes:
    table = Table(rows)
    table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.black)]))
    SimpleDocTemplate(str(path), pagesize=A4, invariant=1).build([table])
    return path.read_bytes()


# ------------------------------------------------------------------ happy path
async def test_preview_writes_nothing_then_confirm_grows_catalog_with_provenance(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    products_before = await count(sessionmaker, Product)
    r = await upload(client, CATALOG_CSV.encode())
    assert r.status_code == 201
    job = r.json()
    pv = job["preview"]
    assert job["status"] == "preview" and not job["duplicate_of_confirmed_import"]
    assert pv["processing"] == {
        "method": "deterministic parser",
        "ocr_used": False,
        "llm_used": False,
        "malware_scan": "not_configured",
    }
    assert pv["mapping"]["name"] == "Name" and pv["unmapped_columns"] == []
    c = pv["counts"]
    assert (c["products_to_create"], c["quotes_to_create"], c["suppliers_unresolved"]) == (2, 2, 0)
    assert c["rows_total"] == 3 and pv["can_confirm"] and pv["file"]["parser_name"] == "legacy-csv"
    assert await count(sessionmaker, Product) == products_before  # preview wrote nothing
    assert await count(sessionmaker, HistoricalQuote) == 26 + 3

    done = (await confirm(client, job)).json()
    assert done["status"] == "confirmed"
    assert done["summary"]["products_created"] == 2 and done["summary"]["quotes_created"] == 2
    assert await count(sessionmaker, Product) == products_before + 2

    found = (await client.get("/api/v1/products", params={"q": "m12x60"}, headers=MANAGER)).json()
    assert found["total"] == 1
    item = found["items"][0]
    assert item["source_name"] == "catalog.csv" and not item["needs_review"] and not item["is_demo"]
    assert item["supplier_count"] == 2
    assert item["price_ranges"] == [
        {"currency": "EUR", "lowest": "0.4100", "highest": "0.4500", "quotes": 2}
    ]
    detail = (await client.get(f"/api/v1/products/{item['id']}", headers=MANAGER)).json()
    assert detail["provenance"]["row"] == 2 and detail["provenance"]["raw_fields"]["Name"]
    assert {q["supplier_name"] for q in detail["quotes"]} == {
        "Brandt Fasteners GmbH",
        "Northern Bolt Co",
    }
    new_supplier = next(q for q in detail["quotes"] if q["supplier_name"] == "Northern Bolt Co")
    assert new_supplier["supplier_status"] == "pending_review"  # never auto-approved

    incomplete = (
        await client.get("/api/v1/products", params={"q": "gasket"}, headers=MANAGER)
    ).json()
    gasket = incomplete["items"][0]
    assert gasket["needs_review"] and gasket["review_codes"] == ["MISSING_PRODUCT_CODE"]
    async with sessionmaker() as s:
        actions = set((await s.execute(select(AuditLog.action))).scalars())
    assert {"import.uploaded", "import.confirmed"} <= actions


async def test_reuploading_same_file_and_reconfirming_creates_nothing_new(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    job = (await upload(client, CATALOG_CSV.encode())).json()
    first = (await confirm(client, job)).json()
    after = [await count(sessionmaker, m) for m in (Product, Supplier, HistoricalQuote)]
    again = (await upload(client, CATALOG_CSV.encode(), name="renamed.csv")).json()
    assert again["id"] == job["id"] and again["duplicate_of_confirmed_import"] is True
    assert (await confirm(client, job)).json()["summary"] == first["summary"]  # idempotent
    assert [await count(sessionmaker, m) for m in (Product, Supplier, HistoricalQuote)] == after


async def test_equivalent_data_in_a_different_file_matches_instead_of_duplicating(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    await confirm(client, (await upload(client, CATALOG_CSV.encode())).json())
    products = await count(sessionmaker, Product)
    variant = CATALOG_CSV.replace("Hex bolt M12x60 A2", "Hex bolt M12 x 60 A2 stainless") + "\n"
    job = (await upload(client, variant.encode(), name="again.csv")).json()
    c = job["preview"]["counts"]
    assert c["products_to_create"] == 0 and c["products_matched_existing"] == 2
    assert c["quotes_to_create"] == 0 and c["quotes_duplicate"] == 2
    assert c["aliases_to_add"] == 1  # the new spelling is recorded, nothing overwritten
    done = await confirm(client, job)
    assert done.status_code == 200
    assert await count(sessionmaker, Product) == products
    assert await count(sessionmaker, ProductAlias) == 1
    async with sessionmaker() as s:
        names = set((await s.execute(select(Product.name))).scalars())
    assert "Hex bolt M12x60 A2" in names and "Hex bolt M12 x 60 A2 stainless" not in names


async def test_nothing_to_import_cannot_be_confirmed(client: httpx.AsyncClient) -> None:
    await confirm(client, (await upload(client, CATALOG_CSV.encode())).json())
    job = (await upload(client, (CATALOG_CSV + "\n\n").encode(), name="same-rows.csv")).json()
    assert job["preview"]["can_confirm"] is False
    r = await confirm(client, job)
    assert r.status_code == 409 and r.json()["error"]["code"] == "IMPORT_INVALID_STATE"


async def test_seed_catalog_items_match_not_duplicate(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    csv = (
        HEADER + "Hex bolt M10x50 A2 stainless,FX-HB-M10-50,Brandt Fasteners,Fasteners,pcs,,,,,,\n"
    )
    job = (await upload(client, csv.encode())).json()
    assert job["preview"]["counts"]["products_matched_existing"] == 1
    assert job["preview"]["counts"]["products_to_create"] == 0


async def test_xlsx_with_native_dates_and_numbers(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    from datetime import date

    rows: list[list[object]] = [
        ["Item", "SKU", "Brand", "Vendor", "Price", "Curr", "Qty", "Date"],
        [
            "Drill bit 8mm",
            "DB-8",
            "Ardent Tools",
            "Ardent Tools & Equipment",
            3.5,
            "USD",
            100,
            date(2026, 9, 1),
        ],
    ]
    job = (await upload(client, xlsx_bytes(rows), name="bits.xlsx")).json()
    assert job["preview"]["mapping"]["name"] == "Item"
    assert job["preview"]["counts"]["quotes_to_create"] == 1
    await confirm(client, job)
    async with sessionmaker() as s:
        q = (
            await s.execute(select(HistoricalQuote).where(HistoricalQuote.unit_price == 3.5))
        ).scalar_one()
    assert str(q.quoted_on) == "2026-09-01" and q.currency == "USD"


async def test_text_pdf_table_is_imported_and_marked_as_parsed_without_ocr(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    pdf = table_pdf(
        tmp_path / "t.pdf",
        [["Name", "Product Code", "Manufacturer"], ["Cable tie 200mm", "CT-200", "Strapco"]],
    )
    job = (await upload(client, pdf, name="catalog.pdf")).json()
    assert job["status"] == "preview" and job["preview"]["counts"]["products_to_create"] == 1
    assert job["preview"]["processing"]["ocr_used"] is False


# ------------------------------------------------------------------ safe rejection
async def test_unsupported_oversized_and_mismatched_files_are_rejected(
    make_client: Any, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    client = make_client(max_upload_bytes=2048)
    r = await upload(client, b"MZ\x90\x00", name="virus.exe")
    assert r.status_code == 415 and r.json()["error"]["code"] == "UNSUPPORTED_FILE_TYPE"
    r = await upload(client, b"a,b\n" + b"x" * 3000, name="big.csv")
    assert r.status_code == 413 and r.json()["error"]["code"] == "FILE_TOO_LARGE"
    r = await upload(client, b"x" * 300_000, name="huge.csv")  # blocked by the body cap
    assert r.status_code == 413
    assert (await upload(client, b"just text", name="fake.xlsx")).json()["error"]["code"] == (
        "FILE_CONTENT_MISMATCH"
    )
    assert (await upload(client, b"not a pdf", name="fake.pdf")).status_code == 422
    assert (await upload(client, b"", name="empty.csv")).status_code == 422
    assert (await upload(client, b"a,b\x00\x01\x02", name="bin.csv")).status_code == 422
    assert (await upload(client, b"%PDF-1.4 x", name="disguised.csv")).status_code == 422
    assert await count(sessionmaker, Product) == 14  # nothing imported
    assert not list((Path(client._transport.app.state.storage._root)).rglob("*.csv"))  # type: ignore[attr-defined]


async def test_corrupt_documents_become_failed_jobs_with_clear_errors(
    client: httpx.AsyncClient,
) -> None:
    job = (await upload(client, b"%PDF-1.4\ngarbage", name="broken.pdf")).json()
    assert job["status"] == "failed" and job["preview"]["can_confirm"] is False
    assert job["preview"]["file_errors"][0]["code"] == "PDF_UNREADABLE"
    r = await confirm(client, {"id": job["id"], "preview": {"preview_sha256": "0" * 64}})
    assert r.status_code == 409
    bad_csv = (
        await upload(client, b"\xff\xfe\x80 bad \x81", name="enc.csv", encoding="utf-8-sig")
    ).json()
    assert bad_csv["status"] == "failed"
    assert bad_csv["preview"]["file_errors"][0]["code"] in ("ENCODING_ERROR", "EMPTY_FILE")


async def test_scanned_pdf_reports_ocr_not_performed(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    pdf = make_scanned_pdf(tmp_path / "scan.pdf").read_bytes()
    job = (await upload(client, pdf, name="scan.pdf")).json()
    pv = job["preview"]
    assert job["status"] == "failed" and pv["processing"]["ocr_used"] is False
    codes = {e["code"] for e in pv["file_errors"]}
    assert {"OCR_REQUIRED", "OCR_NOT_PERFORMED"} <= codes
    assert pv["counts"]["rows_total"] == 0


async def test_invalid_rows_are_skipped_only_after_acknowledgement(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    csv = (
        HEADER
        + "Good item,GI-1,Maker,Cat,pcs,,,,,,\n"
        + ",NO-NAME,Maker,Cat,pcs,,,,,,\n"
        + "Priced item,PI-1,Maker,Cat,pcs,Acme,5.00,,,,\n"
    )
    job = (await upload(client, csv.encode())).json()
    pv = job["preview"]
    assert pv["counts"]["rows_rejected"] == 2 and pv["requires_acknowledgement"]
    rejected = [r for r in pv["rows"] if r["action"] == "rejected"]
    assert {i["code"] for r in rejected for i in r["issues"]} == {
        "MISSING_REQUIRED_FIELD",
        "CURRENCY_MISSING",
    }
    r = await confirm(client, job)
    assert r.status_code == 409 and "acknowledge" in r.json()["error"]["message"]
    assert await count(sessionmaker, Product) == 14
    assert (await confirm(client, job, ack=True)).status_code == 200
    assert await count(sessionmaker, Product) == 15  # only the valid row


async def test_uncertain_matches_are_flagged_and_never_merged(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    csv = (
        HEADER + "Hex bolt M10x50 A2 stainless,FX-HB-M10-50,Some Other Maker,Fasteners,pcs,,,,,,\n"
    )
    job = (await upload(client, csv.encode())).json()
    row = job["preview"]["rows"][0]
    assert row["action"] == "create" and "POSSIBLE_DUPLICATE" in row["flags"]
    assert row["candidates"] == ["Hex bolt M10x50 A2 stainless"]
    await confirm(client, job)
    flagged = (
        await client.get("/api/v1/products", params={"needs_review": True}, headers=MANAGER)
    ).json()
    assert flagged["total"] == 1
    detail = (
        await client.get(f"/api/v1/products/{flagged['items'][0]['id']}", headers=MANAGER)
    ).json()
    reason = next(r for r in detail["review_reasons"] if r["code"] == "POSSIBLE_DUPLICATE")
    assert reason["candidate_products"] == ["Hex bolt M10x50 A2 stainless"]
    assert await count(sessionmaker, Product) == 15


# ------------------------------------------------------------------ mapping & staleness
async def test_user_corrects_column_mapping_before_confirming(client: httpx.AsyncClient) -> None:
    csv = "Artikel;Nummer;Hersteller\nDichtung 50;D-50;Dichtwerk\n"
    job = (await upload(client, csv.encode())).json()
    pv = job["preview"]
    assert pv["options"]["delimiter"] == ";"
    assert "name" not in pv["mapping"] and pv["can_confirm"] is False
    url = f"/api/v1/imports/{job['id']}/preview"
    bad = await client.post(url, json={"mapping": {"name": "Missing"}}, headers=MANAGER)
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "IMPORT_MAPPING_INVALID"
    dup = await client.post(
        url, json={"mapping": {"name": "Artikel", "model": "Artikel"}}, headers=MANAGER
    )
    assert dup.status_code == 422
    ok = await client.post(
        url,
        json={
            "mapping": {"name": "Artikel", "product_code": "Nummer", "manufacturer": "Hersteller"}
        },
        headers=MANAGER,
    )
    assert ok.status_code == 200
    pv = ok.json()["preview"]
    assert pv["can_confirm"] and pv["counts"]["products_to_create"] == 1
    assert (await confirm(client, ok.json())).status_code == 200


async def test_stale_or_wrong_preview_hash_is_refused(client: httpx.AsyncClient) -> None:
    first = (await upload(client, CATALOG_CSV.encode())).json()
    other_csv = HEADER + "Gasket 80mm,GK-80,Seal Works,Sealing,pcs,,,,,,\n"
    second = (await upload(client, other_csv.encode(), name="o.csv")).json()
    assert (await confirm(client, second)).status_code == 200
    r = await confirm(client, first, sha="a" * 64)
    assert r.status_code == 409 and r.json()["error"]["code"] == "IMPORT_PREVIEW_STALE"
    # overlap with what was just imported changes the plan -> the old preview is stale
    overlap = (
        HEADER
        + "Gasket 80mm,GK-80,Seal Works,Sealing,pcs,,,,,,\n"
        + "Pin 5mm,PN-5,Pinco,Pins,pcs,,,,,,\n"
    )
    third_preview = (await upload(client, overlap.encode(), name="t.csv")).json()
    stale_sha = third_preview["preview"]["preview_sha256"]
    await confirm(
        client,
        (
            await upload(
                client, (HEADER + "Pin 5mm,PN-5,Pinco,Pins,pcs,,,,,,\n").encode(), name="p.csv"
            )
        ).json(),
    )
    r = await confirm(client, third_preview, sha=stale_sha)
    assert r.status_code == 409 and r.json()["error"]["code"] == "IMPORT_PREVIEW_STALE"
    refreshed = await client.post(
        f"/api/v1/imports/{third_preview['id']}/preview", json={}, headers=MANAGER
    )
    assert refreshed.json()["preview"]["counts"]["products_matched_existing"] == 2


async def test_cancel_blocks_confirm_and_confirmed_cannot_be_cancelled(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    job = (await upload(client, CATALOG_CSV.encode())).json()
    cancelled = await client.post(f"/api/v1/imports/{job['id']}/cancel", headers=MANAGER)
    assert cancelled.json()["status"] == "cancelled"
    r = await confirm(client, job)
    assert r.status_code == 409 and r.json()["error"]["code"] == "IMPORT_INVALID_STATE"
    assert await count(sessionmaker, Product) == 14
    reupload = (await upload(client, CATALOG_CSV.encode())).json()  # cancelled -> new preview
    assert reupload["id"] != job["id"] and reupload["status"] == "preview"
    await confirm(client, reupload)
    r = await client.post(f"/api/v1/imports/{reupload['id']}/cancel", headers=MANAGER)
    assert r.status_code == 409


async def test_concurrent_confirms_import_once(
    make_client: Any, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    a, b = make_client(), make_client()
    job = (await upload(a, CATALOG_CSV.encode())).json()
    results = await asyncio.gather(confirm(a, job), confirm(b, job))
    assert [r.status_code for r in results] == [200, 200]
    assert results[0].json()["summary"] == results[1].json()["summary"]
    assert await count(sessionmaker, Product) == 14 + 2
    assert await count(sessionmaker, HistoricalQuote) == 26 + 3 + 2
    assert await count(sessionmaker, SupplierProduct) >= 2


# ------------------------------------------------------------------ security
async def test_authorization_and_tenant_isolation(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    assert (
        await client.post("/api/v1/imports", files={"file": ("a.csv", b"x")})
    ).status_code == 401
    assert (await upload(client, CATALOG_CSV.encode(), headers=VIEWER)).status_code == 403
    assert (await client.get("/api/v1/imports", headers=VIEWER)).status_code == 403
    assert (await client.get("/api/v1/products", headers=VIEWER)).status_code == 200  # read-only
    job = (await upload(client, CATALOG_CSV.encode(), headers=BUYER)).json()  # buyer may import

    async with sessionmaker() as s, s.begin():
        other = Organization(name="Other Co", slug="other-co")
        s.add(other)
        await s.flush()
        perm = (
            await s.execute(select(Permission).where(Permission.code == "catalog.import"))
        ).scalar_one()
        read = (
            await s.execute(select(Permission).where(Permission.code == "catalog.read"))
        ).scalar_one()
        role = Role(organization_id=other.id, name="importer")
        user = User(email="eve@other.example", display_name="Eve")
        s.add_all([role, user])
        await s.flush()
        for p in (perm, read):
            await s.execute(
                text("INSERT INTO role_permissions (role_id, permission_id) VALUES (:r, :p)"),
                {"r": role.id, "p": p.id},
            )
        s.add(UserRoleAssignment(organization_id=other.id, user_id=user.id, role_id=role.id))
    eve = {"X-Dev-User": "eve@other.example"}
    assert (await client.get(f"/api/v1/imports/{job['id']}", headers=eve)).status_code == 404
    r = await client.post(
        f"/api/v1/imports/{job['id']}/confirm",
        json={"preview_sha256": job["preview"]["preview_sha256"]},
        headers=eve,
    )
    assert r.status_code == 404
    assert (await client.get("/api/v1/imports", headers=eve)).json() == []
    assert (await client.get("/api/v1/products", headers=eve)).json()["total"] == 0
    # the same bytes uploaded by another tenant are an independent document, not a duplicate
    theirs = (await upload(client, CATALOG_CSV.encode(), headers=eve)).json()
    assert theirs["id"] != job["id"] and not theirs["duplicate_of_confirmed_import"]


async def test_files_are_stored_privately_under_hash_names(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    job = (await upload(client, CATALOG_CSV.encode(), name="../../etc/passwd.csv")).json()
    assert job["filename"] == "passwd.csv"
    stored = [p for p in (tmp_path / "uploads").rglob("*") if p.is_file()]
    assert len(stored) == 1
    assert stored[0].name == f"{job['preview']['file']['sha256']}.csv"
    assert stored[0].resolve().is_relative_to((tmp_path / "uploads").resolve())
    assert not (tmp_path / "etc").exists()


# ------------------------------------------------------------------ catalog API
async def test_catalog_search_filters_pagination_and_escaping(client: httpx.AsyncClient) -> None:
    def get(**params: Any) -> Any:
        return client.get("/api/v1/products", params=params, headers=VIEWER)

    everything = (await get()).json()
    assert everything["total"] == 14 and everything["items"][0]["source_name"] == "Demo seed data"
    assert (await get(q="safety gloves")).json()["total"] == 1  # all tokens must match
    assert (await get(q="halden")).json()["total"] == 3  # manufacturer search
    assert (await get(q="FX-HN-M10")).json()["total"] == 1  # product code search
    assert (await get(category="Electrical")).json()["total"] == 3
    assert (await get(q="%")).json()["total"] == 0  # wildcard is literal, not "match all"
    assert (await get(q="'; DROP TABLE products;--")).json()["total"] == 0
    page2 = (await get(page=2, page_size=5)).json()
    assert len(page2["items"]) == 5 and page2["page"] == 2
    assert (await client.get("/api/v1/products/categories", headers=VIEWER)).json()[
        0
    ] == "Electrical"
    item = (await get(q="hex nut")).json()["items"][0]
    assert item["price_ranges"][0]["currency"] == "EUR" and item["supplier_count"] == 2
    detail = (await client.get(f"/api/v1/products/{item['id']}", headers=VIEWER)).json()
    assert len(detail["quotes"]) == 2 and detail["quotes"][0]["is_demo"] is True
    missing = await client.get(
        "/api/v1/products/00000000-0000-0000-0000-000000000000", headers=VIEWER
    )
    assert missing.status_code == 404


# ------------------------------------------------------------------ Persian catalog slice
async def _persian_flow(
    client: httpx.AsyncClient,
    sessionmaker: async_sessionmaker[AsyncSession],
    content: bytes,
    name: str,
) -> None:
    from tests.fixtures.persian_demo import HEADERS, MOTOR

    before = await count(sessionmaker, Product)
    job = (await upload(client, content, name=name)).json()
    pv = job["preview"]
    assert job["status"] == "preview"
    assert pv["mapping"]["name"] == HEADERS[0] and pv["unmapped_columns"] == []
    c = pv["counts"]
    assert c["rows_total"] == 9
    assert c["rows_rejected"] == 4  # no currency, no name, ambiguous 125,000, Jalali date
    assert c["rows_duplicate"] == 1
    assert (c["products_to_create"], c["quotes_to_create"], c["suppliers_unresolved"]) == (3, 3, 0)
    codes = {i["code"] for r in pv["rows"] for i in r["issues"]}
    assert {
        "CURRENCY_MISSING",
        "MISSING_REQUIRED_FIELD",
        "AMBIGUOUS_DECIMAL",
        "UNSUPPORTED_CALENDAR",
    } <= codes
    assert await count(sessionmaker, Product) == before  # preview wrote nothing

    refused = await confirm(client, job)
    assert refused.status_code >= 400  # rejected rows need explicit acknowledgement
    done = (await confirm(client, job, ack=True)).json()
    assert done["status"] == "confirmed" and done["summary"]["products_created"] == 3

    found = (
        await client.get("/api/v1/products", params={"q": "الکتروموتور"}, headers=MANAGER)
    ).json()
    assert found["total"] == 1
    motor = found["items"][0]
    assert motor["name"] == MOTOR and motor["source_name"] == name
    # Explicit Toman is stored as IRR (x10): 1,850,000 Toman == 18,500,000 IRR == the Rial quote.
    assert motor["price_ranges"] == [
        {"currency": "IRR", "lowest": "18500000.0000", "highest": "18500000.0000", "quotes": 2}
    ]
    valve = (await client.get("/api/v1/products", params={"q": "شير برقي"}, headers=MANAGER)).json()
    valve_range = valve["items"][0]["price_ranges"][
        0
    ]  # a query typed with Arabic yeh still matches
    assert valve_range["currency"] == "IRR" and valve_range["lowest"] == "24000000.0000"
    async with sessionmaker() as session:
        q = (
            await session.execute(
                select(HistoricalQuote).where(HistoricalQuote.unit_price == 24_000_000)
            )
        ).scalar_one()
    assert q.currency == "IRR" and q.raw_fields["raw"]["قیمت واحد"] == "2,400,000 تومان"
    cable = (await client.get("/api/v1/products", params={"q": "کابل"}, headers=MANAGER)).json()
    assert cable["items"][0]["needs_review"]


async def test_persian_csv_preview_validate_confirm_and_catalog(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    from tests.fixtures.persian_demo import csv_bytes

    await _persian_flow(client, sessionmaker, csv_bytes(), "fa_demo_catalog.csv")


async def test_persian_xlsx_preview_validate_confirm_and_catalog(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    from tests.fixtures.persian_demo import xlsx_bytes

    await _persian_flow(client, sessionmaker, xlsx_bytes(), "fa_demo_catalog.xlsx")


async def test_persian_cancel_saves_nothing(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    from tests.fixtures.persian_demo import csv_bytes

    before = await count(sessionmaker, Product)
    job = (await upload(client, csv_bytes(), name="fa_demo_catalog.csv")).json()
    cancelled = (
        await client.post(f"/api/v1/imports/{job['id']}/cancel", json={}, headers=MANAGER)
    ).json()
    assert cancelled["status"] == "cancelled"
    assert await count(sessionmaker, Product) == before


# ------------------------------------------------------------------ international slice (A1)
async def suppliers_snapshot(sm: async_sessionmaker[AsyncSession]) -> set[tuple[str, str]]:
    async with sm() as s:
        return {(str(i), n) for i, n in (await s.execute(select(Supplier.id, Supplier.name))).all()}


async def _intl_flow(
    client: httpx.AsyncClient, sm: async_sessionmaker[AsyncSession], content: bytes, name: str
) -> None:
    suppliers_before = await suppliers_snapshot(sm)
    products_before, quotes_before = await count(sm, Product), await count(sm, HistoricalQuote)
    job = (await upload(client, content, name=name)).json()
    pv = job["preview"]
    assert job["status"] == "preview" and pv["mapping"]["name"] == "Product Name"
    assert pv["unmapped_columns"] == []
    c = pv["counts"]
    assert c["rows_total"] == 13 and c["rows_rejected"] == 4 and c["rows_duplicate"] == 1
    assert c["products_to_create"] == 7 and c["quotes_to_create"] == 6
    assert c["quotes_blocked"] == 1 and c["suppliers_unresolved"] == 1
    assert c["rows_accepted"] + c["rows_review"] + c["rows_rejected"] + c["rows_duplicate"] == 13
    by_row = {r["row"]: r for r in pv["rows"]}
    assert by_row[8]["status"] == "review"  # unknown supplier: quote held back for a human
    assert {i["code"] for i in by_row[8]["issues"]} >= {"SUPPLIER_UNRESOLVED"}
    assert {r: by_row[r]["status"] for r in (9, 10, 11, 12)} == dict.fromkeys(
        (9, 10, 11, 12), "rejected"
    )
    assert by_row[8]["issues"] and by_row[8]["values"]["supplier_name"] == "Meridian Components LLC"
    codes = {i["code"] for r in pv["rows"] for i in r["issues"]}
    assert {
        "MISSING_REQUIRED_FIELD",
        "INVALID_DECIMAL",
        "CURRENCY_MISSING",
        "AMBIGUOUS_CURRENCY",
    } <= codes
    assert "TOMAN_CONVERTED" in codes
    assert await count(sm, Product) == products_before  # preview wrote nothing
    assert pv["requires_acknowledgement"]

    refused = await confirm(client, job)  # skipped rows must be acknowledged
    assert refused.status_code == 409
    done = (await confirm(client, job, ack=True)).json()
    assert done["status"] == "confirmed"
    assert done["summary"]["products_created"] == 7 and done["summary"]["quotes_created"] == 6
    assert done["summary"]["suppliers_created"] == 0
    assert done["summary"]["quotes_skipped_supplier_unresolved"] == 1
    assert await suppliers_snapshot(sm) == suppliers_before  # nothing created, nothing merged
    assert await count(sm, Product) == products_before + 7
    assert await count(sm, HistoricalQuote) == quotes_before + 6

    # Product with the unresolved supplier is in the catalog, without any quote.
    gland = (
        await client.get("/api/v1/products", params={"q": "DM-CG-M20"}, headers=MANAGER)
    ).json()
    assert gland["total"] == 1 and gland["items"][0]["price_ranges"] == []
    # Currencies stay separate: GBP and USD for the same product, no merged range.
    gloves = (
        await client.get("/api/v1/products", params={"q": "DM-GL-NIT-L"}, headers=MANAGER)
    ).json()
    ranges = {r["currency"]: r["lowest"] for r in gloves["items"][0]["price_ranges"]}
    assert ranges == {"GBP": "18.4000", "USD": "21.9000"}
    # Toman -> IRR x10; original text preserved in the stored raw row.
    async with sm() as session:
        q = (
            await session.execute(select(HistoricalQuote).where(HistoricalQuote.currency == "IRR"))
        ).scalar_one()
    assert q.unit_price == 15_000_000 and q.raw_fields["raw"]["Unit Price"] == "1,500,000"
    assert q.raw_fields["raw"]["Currency"] == "Toman"
    async with sm() as session:
        currencies = set((await session.execute(select(HistoricalQuote.currency))).scalars())
    assert "IRT" not in currencies


async def test_international_csv_end_to_end(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    from tests.fixtures.intl_demo import csv_bytes

    await _intl_flow(client, sessionmaker, csv_bytes(), "intl_demo_catalog.csv")


async def test_international_xlsx_end_to_end(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    from tests.fixtures.intl_demo import xlsx_bytes

    await _intl_flow(client, sessionmaker, xlsx_bytes(), "intl_demo_catalog.xlsx")


async def test_international_reconfirm_is_idempotent_and_reupload_is_a_duplicate_file(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    from tests.fixtures.intl_demo import csv_bytes

    job = (await upload(client, csv_bytes())).json()
    first = (await confirm(client, job, ack=True)).json()
    after = [await count(sessionmaker, m) for m in (Product, Supplier, HistoricalQuote)]
    again = (await confirm(client, job, ack=True)).json()
    assert again["summary"] == first["summary"]
    dup = (await upload(client, csv_bytes(), name="renamed.csv")).json()
    assert dup["duplicate_of_confirmed_import"] is True and dup["id"] == job["id"]
    assert [await count(sessionmaker, m) for m in (Product, Supplier, HistoricalQuote)] == after


async def test_international_cancel_persists_nothing(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    from tests.fixtures.intl_demo import csv_bytes

    before = [await count(sessionmaker, m) for m in (Product, Supplier, HistoricalQuote)]
    job = (await upload(client, csv_bytes())).json()
    r = await client.post(f"/api/v1/imports/{job['id']}/cancel", headers=MANAGER)
    assert r.json()["status"] == "cancelled"
    assert (await confirm(client, job, ack=True)).status_code == 409
    assert [await count(sessionmaker, m) for m in (Product, Supplier, HistoricalQuote)] == before


async def test_ambiguous_supplier_blocks_the_quote_and_links_nothing(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    async with sessionmaker() as session, session.begin():
        org_id = (await session.execute(select(Organization.id))).scalar_one()
        for name in ("Twin Supply Co", "TWIN supply co"):
            session.add(
                Supplier(
                    organization_id=org_id,
                    name=name,
                    normalized_name=normalize_name(name),
                    status=SupplierStatus.PENDING_REVIEW,
                )
            )
    csv = HEADER + "Widget A,WA-1,Acme,Parts,pcs,Twin Supply Co,2.50,USD,,,\n"
    job = (await upload(client, csv.encode())).json()
    row = job["preview"]["rows"][0]
    assert row["status"] == "review" and row["issues"][0]["code"] == "SUPPLIER_AMBIGUOUS"
    assert job["preview"]["counts"]["quotes_to_create"] == 0
    suppliers = await count(sessionmaker, Supplier)
    quotes, links = (
        await count(sessionmaker, HistoricalQuote),
        await count(sessionmaker, SupplierProduct),
    )
    done = (await confirm(client, job, ack=True)).json()
    assert done["summary"]["products_created"] == 1
    assert (await count(sessionmaker, Supplier), await count(sessionmaker, HistoricalQuote)) == (
        suppliers,
        quotes,
    )
    assert await count(sessionmaker, SupplierProduct) == links


async def test_supplier_of_another_organization_is_never_linked(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    async with sessionmaker() as session, session.begin():
        other = Organization(name="Other Corp", slug="other-corp")
        session.add(other)
        await session.flush()
        session.add(
            Supplier(
                organization_id=other.id,
                name="Foreign Only Supplier",
                normalized_name=normalize_name("Foreign Only Supplier"),
                status=SupplierStatus.APPROVED,
            )
        )
    csv = HEADER + "Widget B,WB-1,Acme,Parts,pcs,Foreign Only Supplier,2.50,USD,,,\n"
    row = (await upload(client, csv.encode())).json()["preview"]["rows"][0]
    assert row["status"] == "review" and row["issues"][0]["code"] == "SUPPLIER_UNRESOLVED"


async def test_organization_default_is_never_used_as_the_currency(
    client: httpx.AsyncClient,
) -> None:
    csv = HEADER + "Widget C,WC-1,Acme,Parts,pcs,Brandt Fasteners GmbH,2.50,,,,\n"
    row = (await upload(client, csv.encode())).json()["preview"]["rows"][0]
    assert row["status"] == "rejected" and row["issues"][0]["code"] == "CURRENCY_MISSING"


async def test_unlabelled_or_ambiguous_denomination_is_rejected(
    client: httpx.AsyncClient,
) -> None:
    csv = (
        HEADER
        + "Widget D,WD-1,Acme,Parts,pcs,Brandt Fasteners GmbH,2.50,Rial,,,\n"
        + "Widget E,WE-1,Acme,Parts,pcs,Brandt Fasteners GmbH,2.50 rials,,,,\n"
    )
    rows = (await upload(client, csv.encode())).json()["preview"]["rows"]
    assert [r["status"] for r in rows] == ["rejected", "rejected"]
    assert all(any(i["code"] == "AMBIGUOUS_CURRENCY" for i in r["issues"]) for r in rows)


# --------------------------------------------------------------------- detection (no side effects)


async def detect(
    client: httpx.AsyncClient,
    content: bytes,
    name: str = "catalog.csv",
    headers: dict[str, str] = MANAGER,
) -> httpx.Response:
    return await client.post(
        "/api/v1/imports/detect", files={"file": (name, content)}, headers=headers
    )


async def test_detect_describes_a_file_without_creating_a_job_or_data(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    jobs, products = await count(sessionmaker, ImportJob), await count(sessionmaker, Product)
    r = await detect(client, CATALOG_CSV.encode())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["filename"] == "catalog.csv" and body["kind"] == "csv"
    assert body["doc_type"] == "supplier_quotation"
    assert body["method"] == "rules" and body["ai"] is None
    assert body["counts"]["lines"] == 3
    assert body["counts"]["with_price"] == 2
    assert body["header_row"] == 1 and body["preamble_rows_skipped"] == 0
    assert body["mapping"]["name"] == "Name" and body["mapping"]["unit_price"] == "Unit Price"
    assert len(body["sha256"]) == 64 and body["text_excerpt"]
    # A reading is not an import: nothing was queued, no catalog row written, but it is audited.
    assert await count(sessionmaker, ImportJob) == jobs
    assert await count(sessionmaker, Product) == products
    async with sessionmaker() as s:
        actions = (
            (await s.execute(select(AuditLog.action).order_by(AuditLog.created_at.desc()).limit(1)))
            .scalars()
            .all()
        )
    assert list(actions) == ["import.detected"]


async def test_detect_enforces_the_same_file_policy_as_an_upload(make_client: Any) -> None:
    client = make_client(max_upload_bytes=2_000)
    extension = await detect(client, CATALOG_CSV.encode(), name="evil.exe")
    assert extension.status_code == 415
    assert extension.json()["error"]["code"] == "UNSUPPORTED_FILE_TYPE"
    oversized = await detect(client, CATALOG_CSV.encode() * 60, name="big.csv")
    assert oversized.status_code == 413
    assert oversized.json()["error"]["code"] == "FILE_TOO_LARGE"
    mismatch = await detect(client, CATALOG_CSV.encode(), name="fake.pdf")
    assert mismatch.status_code == 422
    assert mismatch.json()["error"]["code"] == "FILE_CONTENT_MISMATCH"


async def test_detect_requires_the_import_permission(client: httpx.AsyncClient) -> None:
    assert (await detect(client, CATALOG_CSV.encode(), headers=VIEWER)).status_code == 403


async def test_detect_of_an_image_without_a_vision_model_says_so(
    client: httpx.AsyncClient,
) -> None:
    r = await detect(client, PNG_1PX, name="scan.png")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["kind"] == "image"
    assert body["counts"]["lines"] == 0
    assert [issue["code"] for issue in body["issues"]] == ["IMAGE_REQUIRES_VISION"]
    assert body["method"] == "rules" and body["ai"]["outcome"] == "not_configured"


# ------------------------------------------------------- committing the reviewed rows


async def commit_reviewed(
    client: httpx.AsyncClient,
    content: bytes,
    lines: list[dict[str, Any]],
    *,
    name: str = "scan.png",
    sha: str | None = None,
    ack: bool = False,
    headers: dict[str, str] = MANAGER,
) -> httpx.Response:
    payload = {
        "sha256": sha or hashlib.sha256(content).hexdigest(),
        "lines": lines,
        "acknowledge_skipped": ack,
    }
    return await client.post(
        "/api/v1/imports/detect/commit",
        files={"file": (name, content)},
        data={"payload": json.dumps(payload)},
        headers=headers,
    )


REVIEWED_LINE = {
    "product_name": "Hex bolt M8x40",
    "technical_spec": "zinc plated",
    "maker_brand": "Brandt Fasteners",
    "part_number": "FX-HB-M8-40",
    "supplier_name": "Northern Bolt Co",
    "quantity": "2",
    "unit": "pcs",
    "unit_price": "10.00",
    "total_price": "30.00",  # deliberately wrong: the server recomputes it
    "currency": "EUR",
}


async def test_reviewed_rows_are_imported_through_the_normal_pipeline(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    products_before = await count(sessionmaker, Product)
    await detect(client, PNG_1PX, name="scan.png")  # the reading the reviewer approved
    r = await commit_reviewed(client, PNG_1PX, [REVIEWED_LINE])
    assert r.status_code == 201, r.text
    job = r.json()
    pv = job["preview"]

    assert job["status"] == "confirmed"
    assert job["filename"] == "scan.png"
    assert job["summary"]["products_created"] == 1 and job["summary"]["quotes_created"] == 1
    # The import is described as what it was, and it keeps the reviewed file as its source.
    assert pv["processing"]["method"] == "reviewed rows"
    assert pv["processing"]["llm_used"] is False
    assert pv["file"]["sha256"] == hashlib.sha256(PNG_1PX).hexdigest()
    assert pv["file"]["kind"] == "image"
    assert await count(sessionmaker, Product) == products_before + 1

    # The printed total disagreed with quantity x price; the row says so and the recomputed total
    # is what the preview shows (nothing is imported from a wrong total).
    [row] = pv["rows"]
    assert [issue["code"] for issue in row["issues"]] == ["TOTAL_MISMATCH"]
    assert row["values"]["unit_price"] == "10.00"

    async with sessionmaker() as s:
        quote = (
            await s.execute(
                select(HistoricalQuote).where(
                    HistoricalQuote.quantity == 2, HistoricalQuote.unit_price == 10
                )
            )
        ).scalar_one()
        raw = quote.raw_fields
    assert raw["import_job_id"] == job["id"]
    assert raw["raw"]["total_price"] == "20.0000"  # recomputed, not the printed 30.00

    # The rows are already in the catalog: a second commit has nothing to do and says so.
    again = await commit_reviewed(client, PNG_1PX, [REVIEWED_LINE])
    assert again.status_code == 409
    assert "nothing new" in again.json()["error"]["message"].lower()


async def test_reviewed_rows_must_belong_to_the_file_they_were_read_from(
    client: httpx.AsyncClient,
) -> None:
    r = await commit_reviewed(client, PNG_1PX, [REVIEWED_LINE], sha="0" * 64)
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "FILE_CONTENT_MISMATCH"


async def test_a_row_that_cannot_be_imported_needs_acknowledgement(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    products_before = await count(sessionmaker, Product)
    lines = [REVIEWED_LINE, {**REVIEWED_LINE, "product_name": None, "part_number": "NO-NAME"}]
    refused = await commit_reviewed(client, PNG_1PX, lines)
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "IMPORT_INVALID_STATE"
    assert "acknowledge" in refused.json()["error"]["message"]
    assert await count(sessionmaker, Product) == products_before  # nothing was written

    accepted = await commit_reviewed(client, PNG_1PX, lines, ack=True)
    assert accepted.status_code == 201, accepted.text
    assert accepted.json()["summary"]["rows_rejected"] == 1
    assert await count(sessionmaker, Product) == products_before + 1


async def test_reviewed_commit_requires_the_import_permission(client: httpx.AsyncClient) -> None:
    r = await commit_reviewed(client, PNG_1PX, [REVIEWED_LINE], headers=VIEWER)
    assert r.status_code == 403


async def test_reviewed_commit_refuses_a_payload_that_does_not_match_the_schema(
    client: httpx.AsyncClient,
) -> None:
    bad = await client.post(
        "/api/v1/imports/detect/commit",
        files={"file": ("scan.png", PNG_1PX)},
        data={"payload": json.dumps({"sha256": hashlib.sha256(PNG_1PX).hexdigest(), "lines": []})},
        headers=MANAGER,
    )
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "VALIDATION_FAILED"


async def test_the_reader_that_produced_the_rows_is_taken_from_the_audit_trail(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    """A client cannot claim AI provenance: the reader is looked up server-side."""
    sha = hashlib.sha256(PNG_1PX).hexdigest()
    async with sessionmaker() as s, s.begin():
        org_id = (await s.execute(select(Organization.id))).scalar_one()
        s.add(
            AuditLog(
                organization_id=org_id,
                actor_user_id=None,
                action="import.detected",
                entity_type="source_document",
                entity_id=None,
                details={
                    "kind": "image",
                    "sha256": sha,
                    "method": "ai",
                    "ai_model": "gpt-4o",
                    "ai_outcome": "accepted",
                    "prompt_version": "smart-detect/2",
                    "schema_version": "smart-detect-schema/2",
                },
            )
        )

    r = await commit_reviewed(client, PNG_1PX, [REVIEWED_LINE])
    assert r.status_code == 201, r.text
    assert r.json()["preview"]["processing"]["llm_used"] is True

    async with sessionmaker() as s:
        details = (
            await s.execute(
                select(AuditLog.details)
                .where(AuditLog.action == "import.confirmed")
                .order_by(AuditLog.created_at.desc())
                .limit(1)
            )
        ).scalar_one()
    assert details["source"] == "reviewed_rows"
    assert details["ai_model"] == "gpt-4o"
    assert details["rows_reviewed"] == 1
