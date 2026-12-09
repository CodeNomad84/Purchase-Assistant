# ruff: noqa: F811  (the `world` fixture is imported and used by name)
"""Comparison workflow against a real PostgreSQL database."""

import asyncio
import uuid
from decimal import Decimal

from sqlalchemy import func, select, update

from procurement.models import AuditLog, Organization, PurchaseOrder, Quote
from procurement.schemas.organization_settings import default_settings_document
from tests.integration.workflow_support import (
    ADMIN,
    BUYER,
    CMP,
    FUTURE,
    MANAGER,
    OTHER_ADMIN,
    PAST,
    VIEWER,
    World,
    world,  # noqa: F401 - fixture
)


async def create(w: World, **body: object) -> dict:  # type: ignore[type-arg]
    r = await w.client.post(CMP, headers=BUYER, json={"inquiry_id": str(w.inquiry), **body})
    assert r.status_code == 201, r.text
    return r.json()


def entries(cmp: dict, currency: str | None = None) -> dict:  # type: ignore[type-arg]
    return {
        e["supplier_name"]: e
        for g in cmp["result"]["groups"]
        if currency in (None, g["currency"])
        for e in g["entries"]
    }


async def test_only_inquiries_with_quotations_are_offered_and_tenants_are_separate(
    world: World,
) -> None:
    empty = await world.new_inquiry("RFQ-EMPTY")
    await world.add_quote(world.inquiry, "Acme Fasteners", "100")
    r = await world.client.get(f"{CMP}/inquiries", headers=BUYER)
    assert [(i["reference"], i["quote_count"]) for i in r.json()] == [("RFQ-100", 1)]
    assert empty
    # another tenant's administrator carries the same permissions but sees only their own data
    assert (await world.client.get(f"{CMP}/inquiries", headers=OTHER_ADMIN)).json() == []


async def test_create_pins_latest_revisions_and_groups_currencies_separately(world: World) -> None:
    await world.add_quote(world.inquiry, "Acme Fasteners", "1000.50")
    await world.add_quote(world.inquiry, "Beta Metals", "900.00")
    await world.add_quote(world.inquiry, "Gamma Supply", "800.00", currency="USD")
    cmp = await create(world, title="Bolts Q3")
    assert cmp["version"] == 1 and cmp["status"] == "draft" and cmp["recommendation"] is None
    assert (
        cmp["inquiry_reference"] == "RFQ-100" and cmp["lines"][0]["description"] == "Hex bolt M10"
    )
    assert cmp["result"]["cross_currency"] is True
    assert [g["currency"] for g in cmp["result"]["groups"]] == ["EUR", "USD"]
    eur = entries(cmp, "EUR")
    assert eur["Beta Metals"]["rank"] == 1 and eur["Acme Fasteners"]["rank"] == 2
    usd = entries(cmp, "USD")["Gamma Supply"]
    assert usd["rank"] == 1 and "single_quote_in_currency" in usd["flags"]
    # source values come back unchanged and as exact decimal strings
    assert eur["Acme Fasteners"]["source"]["total_amount"] == "1000.5000"
    assert eur["Acme Fasteners"]["source"]["currency"] == "EUR"
    assert "supplier_not_approved" in usd["flags"]  # Gamma Supply is pending review


async def test_values_stay_pinned_until_an_explicit_refresh(world: World) -> None:
    acme = await world.add_quote(world.inquiry, "Acme Fasteners", "1000")
    await world.add_quote(world.inquiry, "Beta Metals", "1100")
    cmp = await create(world)
    await world.add_revision(acme, "1500")  # supplier re-quotes higher
    again = (await world.client.get(f"{CMP}/{cmp['id']}", headers=BUYER)).json()
    acme_entry = entries(again)["Acme Fasteners"]
    assert acme_entry["source"]["total_amount"] == "1000.0000"
    assert "superseded_revision" in acme_entry["flags"] and acme_entry["revision_number"] == 1
    r = await world.client.put(
        f"{CMP}/{cmp['id']}", headers=BUYER, json={"expected_version": 1, "refresh_revisions": True}
    )
    assert r.status_code == 200
    refreshed = entries(r.json())["Acme Fasteners"]
    assert refreshed["source"]["total_amount"] == "1500.0000" and refreshed["revision_number"] == 2
    assert r.json()["version"] == 2
    # nothing to refresh -> no version change
    r = await world.client.put(
        f"{CMP}/{cmp['id']}", headers=BUYER, json={"expected_version": 2, "refresh_revisions": True}
    )
    assert r.json()["version"] == 2


async def test_incomplete_quotation_is_flagged_not_filled_in_and_cannot_be_recommended(
    world: World,
) -> None:
    await world.add_quote(world.inquiry, "Acme Fasteners", "1000", lead=12)
    await world.add_quote(world.inquiry, "Beta Metals", "900", lead=None)
    cmp = await create(world, criteria={"price_weight": "60", "lead_time_weight": "40"})
    beta = entries(cmp)["Beta Metals"]
    assert beta["complete"] is False and beta["weighted_score"] is None and beta["rank"] is None
    assert "missing_lead_time" in beta["flags"] and beta["source"]["lead_time_days"] is None
    assert cmp["result"]["incomplete_count"] == 1
    assert entries(cmp)["Acme Fasteners"]["weighted_score"] == "100.0000"  # weights not rescaled
    r = await world.client.post(
        f"{CMP}/{cmp['id']}/recommendation",
        headers=BUYER,
        json={"expected_version": 1, "quote_id": beta["quote_id"], "rationale": "cheapest"},
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "NOT_RECOMMENDABLE"
    # with all weight on price the same quotation is complete and rankable
    r = await world.client.put(
        f"{CMP}/{cmp['id']}",
        headers=BUYER,
        json={"expected_version": 1, "criteria": {"price_weight": "100", "lead_time_weight": "0"}},
    )
    assert entries(r.json())["Beta Metals"]["rank"] == 1


async def test_invalid_weights_are_rejected(world: World) -> None:
    await world.add_quote(world.inquiry, "Acme Fasteners", "1000")
    for criteria in (
        {"price_weight": "60", "lead_time_weight": "30"},
        {"price_weight": "110", "lead_time_weight": "-10"},
        {"price_weight": "50", "lead_time_weight": "50", "other": "1"},
    ):
        r = await world.client.post(
            CMP, headers=BUYER, json={"inquiry_id": str(world.inquiry), "criteria": criteria}
        )
        assert r.status_code == 422, criteria


async def test_recommendation_is_not_an_approved_decision_and_creates_no_purchase_order(
    world: World,
) -> None:
    acme = await world.add_quote(world.inquiry, "Acme Fasteners", "1000")
    await world.add_quote(world.inquiry, "Beta Metals", "1200")
    cmp = await create(world)
    for rationale in ("", "   "):
        r = await world.client.post(
            f"{CMP}/{cmp['id']}/recommendation",
            headers=BUYER,
            json={"expected_version": 1, "quote_id": str(acme), "rationale": rationale},
        )
        assert r.status_code == 422
    r = await world.client.post(
        f"{CMP}/{cmp['id']}/recommendation",
        headers=BUYER,
        json={
            "expected_version": 1,
            "quote_id": str(acme),
            "rationale": "Lowest total, approved supplier",
        },
    )
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["status"] == "recommended" and out["version"] == 2
    rec = out["recommendation"]
    assert rec["supplier_name"] == "Acme Fasteners" and rec["is_approved_decision"] is False
    assert rec["rationale"] == "Lowest total, approved supplier"
    assert out["approvals"] == []
    async with world.sm() as s:
        assert (await s.execute(select(func.count()).select_from(PurchaseOrder))).scalar_one() == 0
        quote_status = (await s.execute(select(Quote.status).where(Quote.id == acme))).scalar_one()
        assert quote_status.value == "received"  # the quotation itself is not "accepted"
        actions = [a.action for a in (await s.execute(select(AuditLog))).scalars()]
        assert "comparison.created" in actions and "comparison.recommended" in actions


async def test_blocked_expired_and_foreign_quotations_cannot_be_recommended(world: World) -> None:
    blocked = await world.add_quote(world.inquiry, "Delta Blocked", "500")
    expired = await world.add_quote(world.inquiry, "Epsilon Corp", "600", valid_until=PAST)
    ok = await world.add_quote(world.inquiry, "Acme Fasteners", "700", valid_until=FUTURE)
    other_inquiry = await world.new_inquiry("RFQ-OTHER")
    elsewhere = await world.add_quote(other_inquiry, "Beta Metals", "10")
    cmp = await create(world)
    for quote, code in ((blocked, 409), (expired, 409), (elsewhere, 404), (uuid.uuid4(), 404)):
        r = await world.client.post(
            f"{CMP}/{cmp['id']}/recommendation",
            headers=BUYER,
            json={"expected_version": 1, "quote_id": str(quote), "rationale": "x"},
        )
        assert r.status_code == code, (quote, r.text)
    e = entries(cmp)
    assert "supplier_blocked" in e["Delta Blocked"]["flags"]
    assert "quote_expired" in e["Epsilon Corp"]["flags"]
    r = await world.client.post(
        f"{CMP}/{cmp['id']}/recommendation",
        headers=BUYER,
        json={"expected_version": 1, "quote_id": str(ok), "rationale": "valid and approved"},
    )
    assert r.status_code == 200


async def test_stale_version_is_rejected_and_concurrent_recommendations_serialize(
    world: World,
) -> None:
    acme = await world.add_quote(world.inquiry, "Acme Fasteners", "1000")
    beta = await world.add_quote(world.inquiry, "Beta Metals", "1100")
    cmp = await create(world)
    results = await asyncio.gather(
        *(
            world.client.post(
                f"{CMP}/{cmp['id']}/recommendation",
                headers=BUYER,
                json={"expected_version": 1, "quote_id": str(q), "rationale": "mine"},
            )
            for q in (acme, beta)
        )
    )
    assert sorted(r.status_code for r in results) == [200, 409]
    loser = next(r for r in results if r.status_code == 409)
    assert loser.json()["error"]["code"] == "COMPARISON_CONFLICT"
    final = (await world.client.get(f"{CMP}/{cmp['id']}", headers=BUYER)).json()
    assert final["version"] == 2
    r = await world.client.put(
        f"{CMP}/{cmp['id']}", headers=BUYER, json={"expected_version": 1, "title": "stale"}
    )
    assert r.status_code == 409


async def test_editing_the_criteria_clears_the_recommendation(world: World) -> None:
    acme = await world.add_quote(world.inquiry, "Acme Fasteners", "1000", lead=10)
    await world.add_quote(world.inquiry, "Beta Metals", "1100", lead=5)
    cmp = await create(world)
    await world.client.post(
        f"{CMP}/{cmp['id']}/recommendation",
        headers=BUYER,
        json={"expected_version": 1, "quote_id": str(acme), "rationale": "cheapest"},
    )
    r = await world.client.put(
        f"{CMP}/{cmp['id']}",
        headers=BUYER,
        json={"expected_version": 2, "criteria": {"price_weight": "30", "lead_time_weight": "70"}},
    )
    out = r.json()
    assert out["recommendation"] is None and out["status"] == "draft" and out["version"] == 3
    assert entries(out)["Beta Metals"]["rank"] == 1
    async with world.sm() as s:
        actions = [a.action for a in (await s.execute(select(AuditLog))).scalars()]
        assert "comparison.recommendation_cleared" in actions
    # a title change alone is not an outcome change
    r = await world.client.put(
        f"{CMP}/{cmp['id']}", headers=BUYER, json={"expected_version": 3, "title": "Renamed"}
    )
    assert r.json()["version"] == 3 and r.json()["title"] == "Renamed"


async def test_permissions_capability_and_tenant_isolation(world: World) -> None:
    await world.add_quote(world.inquiry, "Acme Fasteners", "1000")
    cmp = await create(world)
    url = f"{CMP}/{cmp['id']}"
    # viewer may read but not change
    assert (await world.client.get(url, headers=VIEWER)).status_code == 200
    assert (
        await world.client.post(CMP, headers=VIEWER, json={"inquiry_id": str(world.inquiry)})
    ).status_code == 403
    assert (
        await world.client.put(url, headers=VIEWER, json={"expected_version": 1, "title": "x"})
    ).status_code == 403
    # an organization admin carries the operational permissions by default (no review authority)
    assert (await world.client.get(url, headers=ADMIN)).status_code == 200
    assert [c["id"] for c in (await world.client.get(CMP, headers=ADMIN)).json()] == [cmp["id"]]
    # another tenant cannot see it, and cannot use this tenant's inquiry
    other = await world.make_member(
        "other.buyer@other.example", "Buyer / Purchaser", org=world.other_org
    )
    assert (await world.client.get(url, headers=other)).status_code == 404
    r = await world.client.post(CMP, headers=other, json={"inquiry_id": str(world.inquiry)})
    assert r.status_code == 404
    assert (await world.client.get(CMP, headers=other)).json() == []
    # client-supplied organization ids are rejected, not trusted
    r = await world.client.post(
        CMP,
        headers=BUYER,
        json={"inquiry_id": str(world.inquiry), "organization_id": str(world.other_org)},
    )
    assert r.status_code == 422
    # the organization's procurement capability switch is honoured
    doc = default_settings_document()
    doc["business_capabilities"]["procurement_enabled"] = False
    async with world.sm() as s, s.begin():
        await s.execute(
            update(Organization).where(Organization.id == world.org).values(settings=doc)
        )
    r = await world.client.get(CMP, headers=MANAGER)
    assert r.status_code == 403 and r.json()["error"]["code"] == "CAPABILITY_DISABLED"


async def test_creating_without_quotations_or_unknown_inquiry_fails_cleanly(world: World) -> None:
    r = await world.client.post(CMP, headers=BUYER, json={"inquiry_id": str(world.inquiry)})
    assert r.status_code == 422
    r = await world.client.post(CMP, headers=BUYER, json={"inquiry_id": str(uuid.uuid4())})
    assert r.status_code == 404
    assert (await world.client.get(f"{CMP}/{uuid.uuid4()}", headers=BUYER)).status_code == 404


async def test_money_is_exact_decimal(world: World) -> None:
    await world.add_quote(world.inquiry, "Acme Fasteners", "0.1")
    await world.add_quote(world.inquiry, "Beta Metals", "0.3")
    cmp = await create(world)
    totals = {n: Decimal(e["source"]["total_amount"]) for n, e in entries(cmp).items()}
    assert totals == {"Acme Fasteners": Decimal("0.1"), "Beta Metals": Decimal("0.3")}
