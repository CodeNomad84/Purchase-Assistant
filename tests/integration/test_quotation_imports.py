# ruff: noqa: F811  (the `world` fixture is imported and used by name)
"""Quotation CSV/XLSX import against real PostgreSQL: preview, confirm, idempotency, safety."""

import asyncio
import io
import uuid
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from sqlalchemy import func, select

from procurement.core.text import normalize_name
from procurement.models import (
    Approval,
    AuditLog,
    ImportJob,
    PurchaseOrder,
    Quote,
    QuoteRevision,
    SourceDocument,
    Supplier,
)
from tests.integration.test_quotations import QUO, body, rfq
from tests.integration.workflow_support import (
    ADMIN,
    BUYER,
    CMP,
    FUTURE,
    PAST,
    VIEWER,
    World,
    world,  # noqa: F401 - fixture
)

IMP = "/api/v1/quotation-imports"
HEADER = (
    "inquiry_reference,supplier_name,quotation_reference,quotation_date,valid_until,currency,"
    "payment_terms,lead_time_days,total_amount,line_number,quantity,unit,unit_price,line_total"
)


def row(
    rfq_ref: str = "RFQ-200",
    supplier: str = "Acme Fasteners",
    ref: str = "ACM-1",
    qdate: str = "",
    until: str = "",
    cur: str = "EUR",
    terms: str = "",
    lead: str = "",
    total: str = "",
    line: str = "1",
    qty: str = "100",
    unit: str = "pcs",
    price: str = "0.1234",
    line_total: str = "",
) -> str:
    cells = [rfq_ref, supplier, ref, qdate, until, cur, terms, lead, total, line, qty, unit, price]
    return ",".join([*cells, line_total])


def acme(ref: str = "ACM-1", price: str = "0.1234") -> list[str]:
    return [
        row(ref=ref, qdate=str(PAST), until=str(FUTURE), terms="Net 30", lead="14", price=price),
        row(ref=ref, line="2", qty="50", unit="m", price="1.5"),
    ]


def csv_of(*rows: str, header: str = HEADER) -> bytes:
    return ("\n".join([header, *rows]) + "\n").encode()


async def upload(
    w: World, data: bytes, name: str = "quotes.csv", headers: dict[str, str] = BUYER
) -> Any:
    return await w.client.post(IMP, headers=headers, files={"file": (name, data, "text/csv")})


async def confirm(
    w: World, job: dict[str, Any], headers: dict[str, str] = BUYER, **ack: bool
) -> Any:
    return await w.client.post(
        f"{IMP}/{job['id']}/confirm",
        headers=headers,
        json={"preview_sha256": job["preview"]["preview_sha256"], **ack},
    )


async def count(w: World, model: Any) -> int:
    async with w.sm() as s:
        return (await s.execute(select(func.count()).select_from(model))).scalar_one()


def groups(job: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        g["supplier_name"] + "/" + g["quotation_reference"]: g for g in job["preview"]["groups"]
    }


def codes(group: dict[str, Any]) -> set[str]:
    return {i["code"] for i in group["issues"]}


# ---------------------------------------------------------------------------- template
async def test_template_downloads_and_unchanged_template_imports_nothing(world: World) -> None:
    r = await world.client.get(f"{IMP}/template", headers=BUYER)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert r.text.splitlines()[0] == HEADER
    assert (await world.client.get(f"{IMP}/template", headers=VIEWER)).status_code == 403

    job = (await upload(world, r.content, "template.csv")).json()
    pv = job["preview"]
    assert pv["can_confirm"] is False  # example request/supplier do not exist
    assert {"INQUIRY_NOT_FOUND", "SUPPLIER_NOT_FOUND"} <= set(pv["issue_counts"])
    assert pv["missing_required"] == []
    assert (await confirm(world, job)).status_code == 409
    assert await count(world, Quote) == 0


# ---------------------------------------------------------------------------- happy path
async def test_preview_then_confirm_persists_through_the_shared_service(world: World) -> None:
    inquiry = await rfq(world)
    data = csv_of(*acme(), row(supplier="Beta Metals", ref="BM-7", cur="USD", price="2"))
    up = await upload(world, data)
    assert up.status_code == 201, up.text
    job = up.json()
    pv = job["preview"]
    assert pv["processing"] == {
        "method": "deterministic parser",
        "ocr_used": False,
        "llm_used": False,
        "malware_scan": pv["processing"]["malware_scan"],
    }
    assert pv["counts"]["quotations_to_create"] == 2 and pv["can_confirm"] is True
    g = groups(job)
    assert g["Acme Fasteners/ACM-1"]["total_amount"] == "87.3400"
    assert g["Beta Metals/BM-7"]["currency"] == "USD"
    assert await count(world, Quote) == 0  # nothing persisted before confirmation

    r = await confirm(world, job, acknowledge_rejected=True)  # BM-7 covers 1 of 2 lines: warning
    assert r.status_code == 200, r.text
    done = r.json()
    assert done["status"] == "confirmed"
    assert done["summary"]["quotations_created"] == 2
    assert done["summary"]["suppliers_created"] == 0
    assert done["summary"]["purchase_orders_created"] == 0

    async with world.sm() as s:
        quotes = (await s.execute(select(Quote))).scalars().all()
        assert {q.quotation_reference for q in quotes} == {"ACM-1", "BM-7"}
        rev = (
            await s.execute(
                select(QuoteRevision)
                .join(Quote, Quote.id == QuoteRevision.quote_id)
                .where(Quote.quotation_reference == "ACM-1")
            )
        ).scalar_one()
        assert rev.total_amount == Decimal("87.3400")
        assert rev.quoted_on == PAST and rev.valid_until == FUTURE
        assert rev.lead_time_days == 14 and rev.payload["payment_terms"] == "Net 30"
        assert rev.source_document_id is not None  # source file preserved and linked
        src = rev.payload["source"]
        assert src["kind"] == "import" and src["rows"] == [2, 3]
        assert src["raw_rows"][0]["values"]["supplier_name"] == "Acme Fasteners"  # original values
        doc = (
            await s.execute(
                select(SourceDocument).where(SourceDocument.sha256 == src["file_sha256"])
            )
        ).scalar_one()
        assert doc.sha256 == src["file_sha256"] and doc.storage_uri
        actions = (await s.execute(select(AuditLog.action))).scalars().all()
        assert actions.count("quotation.created") == 2
        assert "quotation_import.confirmed" in actions
        created = (
            (await s.execute(select(AuditLog).where(AuditLog.action == "quotation.created")))
            .scalars()
            .first()
        )
        assert created is not None and created.details["source_kind"] == "import"
    assert await count(world, PurchaseOrder) == 0 and await count(world, Approval) == 0

    # same domain objects as manual entry: visible through the quotation API and Comparison
    listed = (
        await world.client.get(QUO, params={"inquiry_id": str(inquiry)}, headers=BUYER)
    ).json()
    assert len(listed) == 2
    cmp = (await world.client.post(CMP, headers=BUYER, json={"inquiry_id": str(inquiry)})).json()
    assert {g["currency"] for g in cmp["result"]["groups"]} == {"EUR", "USD"}  # never converted
    beta = next(
        e
        for gr in cmp["result"]["groups"]
        for e in gr["entries"]
        if e["supplier_name"] == "Beta Metals"
    )
    assert beta["complete"] is False and beta["recommendable"] is False  # partial coverage


async def test_confirmation_is_idempotent_and_concurrency_safe(world: World) -> None:
    await rfq(world)
    job = (await upload(world, csv_of(*acme()))).json()
    results = await asyncio.gather(*[confirm(world, job) for _ in range(5)])
    assert [r.status_code for r in results] == [200] * 5
    assert {r.json()["confirmed_at"] for r in results}.__len__() == 1  # one confirmation
    assert await count(world, Quote) == 1 and await count(world, QuoteRevision) == 1
    again = await confirm(world, job)
    assert again.status_code == 200 and again.json()["status"] == "confirmed"
    assert await count(world, QuoteRevision) == 1


async def test_same_file_again_returns_the_confirmed_import(world: World) -> None:
    await rfq(world)
    data = csv_of(*acme())
    docs = await count(world, SourceDocument)
    job = (await upload(world, data)).json()
    assert (await confirm(world, job)).status_code == 200
    dup = (await upload(world, data, "renamed.csv")).json()
    assert dup["duplicate_of_confirmed_import"] is True and dup["id"] == job["id"]
    assert await count(world, ImportJob) == 1
    assert await count(world, SourceDocument) == docs + 1  # one stored file, not two


async def test_resent_identical_content_in_a_different_file_is_unchanged_not_duplicated(
    world: World,
) -> None:
    await rfq(world)
    first = (await upload(world, csv_of(*acme()))).json()
    assert (await confirm(world, first)).status_code == 200
    # different bytes (extra whitespace, decimals written differently), identical terms
    again = (
        await upload(
            world,
            csv_of(
                row(
                    ref="acm-1",
                    qdate=str(PAST),
                    until=str(FUTURE),
                    terms="Net 30",
                    lead="14",
                    qty="100.0",
                    price="0.12340",
                ),
                row(ref="acm-1", line="2", qty="50", unit="M", price="1.50"),
            ),
            "resend.csv",
        )
    ).json()
    g = groups(again)["Acme Fasteners/acm-1"]
    assert g["action"] == "unchanged" and g["status"] == "skipped"
    assert again["preview"]["can_confirm"] is False
    assert (await confirm(world, again)).status_code == 409
    assert await count(world, QuoteRevision) == 1


async def test_changed_terms_with_same_reference_add_a_revision_after_acknowledgement(
    world: World,
) -> None:
    inquiry = await rfq(world)
    assert (await upload(world, csv_of(*acme()))).status_code == 201
    first = (await upload(world, csv_of(*acme()), "a.csv")).json()
    assert (await confirm(world, first)).status_code == 200
    cmp = (await world.client.post(CMP, headers=BUYER, json={"inquiry_id": str(inquiry)})).json()

    changed = (await upload(world, csv_of(*acme(price="0.1")), "b.csv")).json()
    g = groups(changed)["Acme Fasteners/ACM-1"]
    assert g["action"] == "revise" and g["status"] == "review"
    assert g["existing_revision"] == 1 and g["previous_total"] == "87.3400"
    assert g["total_amount"] == "85.0000"
    assert changed["preview"]["requires_revision_acknowledgement"] is True
    refused = await confirm(world, changed)
    assert refused.status_code == 409 and "revision" in refused.json()["error"]["message"]
    assert await count(world, QuoteRevision) == 1
    ok = await confirm(world, changed, acknowledge_revisions=True)
    assert ok.status_code == 200 and ok.json()["summary"]["quotations_revised"] == 1

    async with world.sm() as s:
        revs = (
            (await s.execute(select(QuoteRevision).order_by(QuoteRevision.revision_number)))
            .scalars()
            .all()
        )
        assert [r.revision_number for r in revs] == [1, 2]
        assert revs[0].total_amount == Decimal("87.3400")  # history preserved
        assert revs[1].total_amount == Decimal("85.0000")
    after = (await world.client.get(f"{CMP}/{cmp['id']}", headers=BUYER)).json()
    entry = next(e for g2 in after["result"]["groups"] for e in g2["entries"])
    assert entry["revision_number"] == 1 and "superseded_revision" in entry["flags"]


# ---------------------------------------------------------------------------- validation
async def test_row_and_quotation_errors_are_reported_and_bad_quotations_are_never_partial(
    world: World,
) -> None:
    await rfq(world)
    rows = [
        *acme("OK-1"),
        row(supplier="Nobody Ltd", ref="X-1"),  # unknown supplier: never created
        row(rfq_ref="RFQ-NOPE", ref="X-2"),  # unknown request
        row(supplier="Delta Blocked", ref="X-3"),  # blocked supplier
        row(supplier="Beta Metals", ref="X-4", cur=""),  # no currency
        row(supplier="Beta Metals", ref="X-5", qty="abc"),  # bad quantity
        row(supplier="Beta Metals", ref="X-6", price="0.12345"),  # precision refused, not rounded
        row(supplier="Beta Metals", ref="X-7", price="1.234"),  # ambiguous decimal
        row(supplier="Beta Metals", ref="X-8", line="9"),  # line not on the request
        row(supplier="Beta Metals", ref="X-9", total="5"),  # total != sum of lines
        row(supplier="Beta Metals", ref="X-10", line_total="1"),  # line total mismatch
        row(supplier="Beta Metals", ref="X-11", price="1"),  # first line fine ...
        row(supplier="Beta Metals", ref="X-11", price="2"),  # ... duplicate line 1
        row(supplier="Gamma Supply", ref="X-12", cur="EUR"),
        row(
            supplier="Gamma Supply", ref="X-12", line="2", qty="50", cur="USD", unit="m"
        ),  # header conflict
        row(supplier="Epsilon Corp", ref="X-13", price="1"),  # good first line ...
        row(supplier="Epsilon Corp", ref="X-13", line="2", qty="", unit="m"),  # ... bad second
    ]
    job = (await upload(world, csv_of(*rows))).json()
    g = groups(job)
    assert g["Acme Fasteners/OK-1"]["action"] == "create"
    assert "SUPPLIER_NOT_FOUND" in codes(g["Nobody Ltd/X-1"])
    assert "INQUIRY_NOT_FOUND" in codes(g["Acme Fasteners/X-2"])
    assert "SUPPLIER_BLOCKED" in codes(g["Delta Blocked/X-3"])
    assert "CURRENCY_MISSING" in codes(g["Beta Metals/X-4"])
    for key in ("X-4", "X-5", "X-6", "X-7"):
        assert g[f"Beta Metals/{key}"]["action"] == "rejected"
    assert "PRECISION_EXCEEDED" in {i["code"] for r in job["preview"]["rows"] for i in r["issues"]}
    assert "AMBIGUOUS_DECIMAL" in {i["code"] for r in job["preview"]["rows"] for i in r["issues"]}
    assert "UNKNOWN_LINE" in codes(g["Beta Metals/X-8"])
    assert "TOTAL_MISMATCH" in codes(g["Beta Metals/X-9"])
    assert "LINE_TOTAL_MISMATCH" in codes(g["Beta Metals/X-10"])
    assert "DUPLICATE_LINE" in codes(g["Beta Metals/X-11"])
    assert "HEADER_CONFLICT" in codes(g["Gamma Supply/X-12"])
    bad = g["Epsilon Corp/X-13"]
    assert bad["action"] == "rejected" and "ROW_REJECTED" in codes(bad)  # no partial import
    assert job["preview"]["requires_acknowledgement"] is True

    refused = await confirm(world, job)
    assert refused.status_code == 409 and "acknowledge" in refused.json()["error"]["message"]
    assert await count(world, Quote) == 0
    ok = await confirm(world, job, acknowledge_rejected=True)
    assert ok.status_code == 200
    async with world.sm() as s:
        refs = (await s.execute(select(Quote.quotation_reference))).scalars().all()
        assert list(refs) == ["OK-1"]  # only the fully valid quotation
        names = (await s.execute(select(Supplier.name))).scalars().all()
        assert "Nobody Ltd" not in names  # imports never create suppliers


async def test_reference_rules_across_requests_and_within_the_file(world: World) -> None:
    await rfq(world, "RFQ-200")
    await rfq(world, "RFQ-300")
    first = (await upload(world, csv_of(*acme("SHARED")))).json()
    assert (await confirm(world, first)).status_code == 200
    job = (
        await upload(
            world,
            csv_of(
                row(rfq_ref="RFQ-300", ref="shared"),  # same supplier + reference, other request
                row(rfq_ref="RFQ-300", supplier="Beta Metals", ref="B-1"),
                row(rfq_ref="RFQ-300", supplier="Beta Metals", ref="B-2"),  # 2nd for the pair
                row(rfq_ref="RFQ-200", ref="OTHER"),  # existing pair, different reference
            ),
            "refs.csv",
        )
    ).json()
    g = groups(job)
    assert "REFERENCE_IN_USE" in codes(g["Acme Fasteners/shared"])
    assert g["Beta Metals/B-1"]["action"] == "create"
    assert "DUPLICATE_QUOTATION_IN_FILE" in codes(g["Beta Metals/B-2"])
    assert "REFERENCE_MISMATCH" in codes(g["Acme Fasteners/OTHER"])


async def test_stale_preview_is_refused_when_data_changed_in_between(world: World) -> None:
    inquiry = await rfq(world)
    job = (await upload(world, csv_of(*acme()))).json()
    manual = await world.client.post(QUO, headers=BUYER, json=body(world, inquiry))  # same pair
    assert manual.status_code == 201
    r = await confirm(world, job)
    assert r.status_code == 409 and r.json()["error"]["code"] == "IMPORT_PREVIEW_STALE"
    assert await count(world, QuoteRevision) == 1


async def test_blocked_after_preview_is_caught_at_confirmation(world: World) -> None:
    await rfq(world)
    job = (await upload(world, csv_of(*acme()))).json()
    async with world.sm() as s, s.begin():
        sup = (
            await s.execute(select(Supplier).where(Supplier.name == "Acme Fasteners"))
        ).scalar_one()
        from procurement.models.enums import SupplierStatus

        sup.status = SupplierStatus.BLOCKED
    r = await confirm(world, job)
    assert r.status_code == 409 and r.json()["error"]["code"] == "IMPORT_PREVIEW_STALE"
    assert await count(world, Quote) == 0


# ---------------------------------------------------------------------------- mapping / formats
async def test_supplier_specific_headers_map_by_alias_and_manual_mapping_fixes_the_rest(
    world: World,
) -> None:
    await rfq(world)
    header = "RFQ,Vendor,Offer No,Offer date,Expires,Ccy,Terms of payment,Delivery days,Pos,Qty,UoM,Price,Mystery"
    data = csv_of(
        "RFQ-200,Acme Fasteners,V-1,2026-01-05,2099-01-01,EUR,Net 45,10,1,100,pcs,0.2,x",
        "RFQ-200,Acme Fasteners,V-1,,,,,,2,50,m,1.5,y",
        header=header,
    )
    job = (await upload(world, data)).json()
    m = job["preview"]["mapping"]
    assert m["supplier_name"] == "Vendor" and m["quotation_reference"] == "Offer No"
    assert job["preview"]["unmapped_columns"] == ["Mystery"]
    assert job["preview"]["can_confirm"] is True

    odd = csv_of(
        "RFQ-200,Acme Fasteners,V-2,EUR,1,100,0.2",
        header="Req,Firm,Code,Money,Line,Amount,Rate",
    )
    job2 = (await upload(world, odd, "odd.csv")).json()
    assert set(job2["preview"]["missing_required"]) >= {"supplier_name", "unit_price"}
    assert job2["preview"]["can_confirm"] is False
    fixed = await world.client.post(
        f"{IMP}/{job2['id']}/preview",
        headers=BUYER,
        json={
            "mapping": {
                "inquiry_reference": "Req",
                "supplier_name": "Firm",
                "quotation_reference": "Code",
                "currency": "Money",
                "line_number": "Line",
                "quantity": "Amount",
                "unit_price": "Rate",
            }
        },
    )
    assert fixed.status_code == 200 and fixed.json()["preview"]["can_confirm"] is True
    bad = await world.client.post(
        f"{IMP}/{job2['id']}/preview", headers=BUYER, json={"mapping": {"supplier_name": "Nope"}}
    )
    assert bad.status_code == 422


async def test_xlsx_with_native_dates_and_persian_text_and_digits(world: World) -> None:
    await rfq(world)
    async with world.sm() as s, s.begin():
        s.add(
            Supplier(
                organization_id=world.org,
                name="تأمین‌کننده نمونه الف",
                normalized_name=normalize_name("تأمین‌کننده نمونه الف"),
            )
        )
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(HEADER.split(","))
    ws.append(
        [
            "RFQ-200",
            "تأمین‌کننده نمونه الف",
            "ف-۱",
            date(2026, 1, 5),
            date(2099, 1, 1),
            "EUR",
            "Net 30",
            7,
            None,
            1,
            "۱۰۰",
            "pcs",
            "۰٫۲۵",
            None,
        ]
    )
    ws.append(
        [
            "RFQ-200",
            "تأمین‌کننده نمونه الف",
            "ف-۱",
            None,
            None,
            None,
            None,
            None,
            None,
            2,
            50,
            "m",
            1.5,
            None,
        ]
    )
    buf = io.BytesIO()
    wb.save(buf)
    r = await world.client.post(
        IMP, headers=BUYER, files={"file": ("q.xlsx", buf.getvalue(), "application/octet-stream")}
    )
    assert r.status_code == 201, r.text
    job = r.json()
    g = next(iter(groups(job).values()))
    assert g["action"] == "create", (g["issues"], [r["issues"] for r in job["preview"]["rows"]])
    assert g["total_amount"] == "100.0000"  # 100 x 0.25 + 50 x 1.5 with Persian digits parsed
    assert (await confirm(world, job)).status_code == 200
    async with world.sm() as s:
        q = (await s.execute(select(Quote))).scalar_one()
        assert q.quotation_reference == "ف-۱"  # reference stored exactly as written


async def test_pdf_and_unknown_types_are_refused(world: World) -> None:
    docs = await count(world, SourceDocument)
    r = await upload(world, b"%PDF-1.4 x", "quote.pdf")
    assert r.status_code == 415
    assert (await upload(world, b"x", "quote.exe")).status_code == 415
    assert await count(world, SourceDocument) == docs  # nothing stored


# ---------------------------------------------------------------------------- access control
async def test_permissions_tenancy_and_isolation_from_product_imports(
    world: World, tmp_path: Path
) -> None:
    await rfq(world)
    job = (await upload(world, csv_of(*acme()))).json()
    jid = job["id"]
    # a viewer may not upload, read, list, confirm or cancel quotation imports
    assert (await upload(world, csv_of(*acme()), headers=VIEWER)).status_code == 403
    assert (await world.client.get(f"{IMP}/{jid}", headers=VIEWER)).status_code == 403
    assert (await world.client.get(IMP, headers=VIEWER)).status_code == 403
    assert (await confirm(world, job, VIEWER)).status_code == 403
    assert (await world.client.post(f"{IMP}/{jid}/cancel", headers=VIEWER)).status_code == 403
    # the organization admin holds the operational permissions by default: no 403 wall
    admin_job = await upload(world, csv_of(*acme("ACM-ADMIN", "0.5")), headers=ADMIN)
    assert admin_job.status_code == 201, admin_job.text
    assert (await world.client.get(f"{IMP}/{jid}", headers=ADMIN)).status_code == 200
    assert jid in {j["id"] for j in (await world.client.get(IMP, headers=ADMIN)).json()}
    outsider = await world.make_member("b@other.example", "Buyer / Purchaser", org=world.other_org)
    assert (await world.client.get(f"{IMP}/{jid}", headers=outsider)).status_code == 404
    assert (await confirm(world, job, outsider)).status_code == 404
    assert (await world.client.get(IMP, headers=outsider)).json() == []
    # the outsider's own upload of the SAME bytes is a separate document in their tenant
    mine = await upload(world, csv_of(*acme()), headers=outsider)
    assert mine.status_code == 201 and mine.json()["id"] != jid
    assert mine.json()["preview"]["counts"]["quotations_rejected"] == 1  # no such request there
    assert await count(world, Quote) == 0

    # product import endpoints neither list nor open quotation jobs
    assert (await world.client.get(f"/api/v1/imports/{jid}", headers=BUYER)).status_code == 404
    assert jid not in {
        j["id"] for j in (await world.client.get("/api/v1/imports", headers=BUYER)).json()
    }
    listed = (await world.client.get(IMP, headers=BUYER)).json()
    assert jid in {j["id"] for j in listed}
    assert (await world.client.post(f"{IMP}/{jid}/cancel", headers=BUYER)).json()[
        "status"
    ] == "cancelled"
    assert (await confirm(world, job)).status_code == 409  # cancelled: cannot be confirmed
    assert uuid.UUID(jid)
