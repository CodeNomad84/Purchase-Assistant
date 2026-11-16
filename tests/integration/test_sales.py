# ruff: noqa: F811  (the `world` fixture is imported and used by name)
"""Customer-facing sales: customers, requests, quotations and document generation (real PostgreSQL)."""

import io
import re
import zipfile
from datetime import date
from typing import Any

from sqlalchemy import text

from procurement.models import Customer
from tests.integration.workflow_support import World, world  # noqa: F401 - fixture

CUSTOMERS = "/api/v1/customers"
REQUESTS = "/api/v1/sales-requests"
QUOTES = "/api/v1/customer-quotes"
BUYER_ROLE = "Buyer / Purchaser"
PM_ROLE = "Procurement Manager"


async def buyer(w: World) -> dict[str, str]:
    return await w.make_member("sales.buyer@demo.example", BUYER_ROLE)


async def pm(w: World) -> dict[str, str]:
    return await w.make_member("sales.pm@demo.example", PM_ROLE)


def quote_body(request_id: str, **kw: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "sales_request_id": request_id,
        "reference": "Q-1001",
        "first_revision": {
            "currency": "EUR",
            "valid_until": "2099-12-31",
            "lines": [
                {"description": "Widget A", "quantity": "10", "unit": "pcs", "unit_price": "2.5"},
                {"description": "Widget B", "quantity": "3", "unit": "pcs", "unit_price": "7"},
            ],
        },
    }
    data.update(kw)
    return data


async def test_sales_lifecycle_send_permission_document_and_immutability(world: World) -> None:
    b = await buyer(world)
    m = await pm(world)

    # --- customer
    r = await world.client.post(
        CUSTOMERS,
        headers=b,
        json={
            "name": "Acme Trading",
            "email": "a@acme.test",
            "currency": "EUR",
            "country_code": "DE",
        },
    )
    assert r.status_code == 201, r.text
    customer = r.json()
    assert customer["name"] == "Acme Trading"

    # --- request
    r = await world.client.post(
        REQUESTS, headers=b, json={"customer_id": customer["id"], "title": "Widgets"}
    )
    assert r.status_code == 201, r.text
    request = r.json()
    # The seeded demo organization already holds SR-<year>-0201..; any numeric sequence is fine.
    assert re.fullmatch(rf"SR-{date.today().year}-\d{{4}}", request["reference"]), request[
        "reference"
    ]
    assert request["status"] == "draft" and request["version"] == 1
    assert request["customer_name"] == "Acme Trading"

    # draft is editable; foreign fields are ignored
    r = await world.client.put(
        f"{REQUESTS}/{request['id']}",
        headers=b,
        json={"expected_version": 1, "title": "Widgets updated"},
    )
    assert r.status_code == 200, r.text
    request = r.json()
    assert request["version"] == 2 and request["title"] == "Widgets updated"

    # --- submit
    r = await world.client.post(
        f"{REQUESTS}/{request['id']}/submit", headers=b, json={"expected_version": 2}
    )
    assert r.status_code == 200, r.text
    request = r.json()
    assert request["status"] == "open"

    # --- quote
    r = await world.client.post(QUOTES, headers=b, json=quote_body(request["id"]))
    assert r.status_code == 201, r.text
    quote = r.json()
    assert quote["status"] == "draft" and quote["version"] == 1
    rev = quote["revisions"][0]
    assert rev["total_amount"] == "46.0000"  # 10*2.5 + 3*7, recomputed server-side
    assert rev["lines"][0]["line_total"] == "25.0000"

    # ready then send: buyer cannot send (no customer_quote.send)
    r = await world.client.post(f"{QUOTES}/{quote['id']}/ready", headers=b)
    assert r.status_code == 200, r.text
    r = await world.client.post(
        f"{REQUESTS}/{request['id']}/send", headers=b, json={"expected_version": request["version"]}
    )
    assert r.status_code == 403, r.text  # buyer lacks customer_quote.send

    # a procurement manager can send (human approval)
    r = await world.client.post(
        f"{REQUESTS}/{request['id']}/send", headers=m, json={"expected_version": request["version"]}
    )
    assert r.status_code == 200, r.text
    request = r.json()
    assert request["status"] == "sent"
    assert request["quotes"][0]["status"] == "sent"

    # --- document generation
    r = await world.client.get(f"{QUOTES}/{quote['id']}/document", headers=b)
    assert r.status_code == 200, r.text
    assert r.content.startswith(b"%PDF")
    assert "Q-1001.pdf" in r.headers.get("content-disposition", "")

    # --- Word document generation: same authorization, tenant scoping and content
    r = await world.client.get(
        f"{QUOTES}/{quote['id']}/document", headers=b, params={"format": "docx"}
    )
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    assert r.content.startswith(b"PK")  # a .docx is a zip archive
    assert "Q-1001.docx" in r.headers.get("content-disposition", "")
    with zipfile.ZipFile(io.BytesIO(r.content)) as archive:
        body = archive.read("word/document.xml").decode("utf-8")
    assert "Widget A" in body and "46.0000" in body

    # an unsupported format is rejected by validation before anything is rendered
    r = await world.client.get(
        f"{QUOTES}/{quote['id']}/document", headers=b, params={"format": "txt"}
    )
    assert r.status_code == 422, r.text

    # --- revisions are immutable at the database level
    async with world.sm() as s:
        blocked = False
        try:
            await s.execute(text("UPDATE customer_quote_revisions SET total_amount = 0"))
            await s.commit()
        except Exception:
            blocked = True
            await s.rollback()
        assert blocked, "customer_quote_revisions UPDATE must be blocked by the trigger"


async def test_foreign_customer_is_not_found(world: World) -> None:
    b = await buyer(world)
    async with world.sm() as s, s.begin():
        other = Customer(
            organization_id=world.other_org, name="Other Co", normalized_name="other co"
        )
        s.add(other)
        await s.flush()
        other_id = other.id
    r = await world.client.post(
        REQUESTS, headers=b, json={"customer_id": str(other_id), "title": "x"}
    )
    assert r.status_code == 404, r.text
