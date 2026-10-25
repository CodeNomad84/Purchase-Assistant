import asyncio
import io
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
from procurement.models import (
    AuditLog,
    HistoricalQuote,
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
    assert (c["products_to_create"], c["quotes_to_create"], c["suppliers_to_create"]) == (2, 2, 1)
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
