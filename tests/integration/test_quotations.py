# ruff: noqa: F811  (the `world` fixture is imported and used by name)
"""Manual quotation entry, revisions and Comparison integration against real PostgreSQL."""

import asyncio
import uuid
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import DBAPIError

from procurement.models import (
    Approval,
    AuditLog,
    Inquiry,
    LineItem,
    PurchaseOrder,
    Quote,
    QuoteRevision,
)
from procurement.models.enums import InquiryStatus, QuoteStatus
from tests.integration.workflow_support import (
    ADMIN,
    BUYER,
    CMP,
    FUTURE,
    OTHER_ADMIN,
    PAST,
    VIEWER,
    World,
    world,  # noqa: F401 - fixture
)

QUO = "/api/v1/quotations"


async def rfq(w: World, reference: str = "RFQ-200") -> uuid.UUID:
    """A two-line request: 100 pcs bolts, 50 m cable."""
    inquiry_id = await w.new_inquiry(reference)
    async with w.sm() as s, s.begin():
        s.add(
            LineItem(
                organization_id=w.org,
                inquiry_id=inquiry_id,
                line_number=2,
                description="Cable 3x1.5",
                quantity=Decimal("50"),
                unit="m",
            )
        )
    return inquiry_id


def body(
    w: World, inquiry: uuid.UUID, supplier: str = "Acme Fasteners", **kw: Any
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "inquiry_id": str(inquiry),
        "supplier_id": str(w.suppliers[supplier]),
        "quotation_reference": f"Q-{supplier[:3].upper()}-1",
        "currency": "EUR",
        "quoted_on": str(PAST),
        "valid_until": str(FUTURE),
        "lead_time_days": 14,
        "payment_terms": "Net 30",
        "lines": [
            {"line_number": 1, "quantity": "100", "unit": "pcs", "unit_price": "0.1234"},
            {"line_number": 2, "quantity": "50", "unit": "m", "unit_price": "1.5"},
        ],
    }
    data.update(kw)
    return data


async def post(w: World, data: dict[str, Any], headers: dict[str, str] = BUYER) -> Any:
    return await w.client.post(QUO, headers=headers, json=data)


async def revise(w: World, quote_id: str, headers: dict[str, str] = BUYER, **kw: Any) -> Any:
    data = {
        "expected_revision": 1,
        "reason": "Supplier lowered the price",
        "currency": "EUR",
        "lines": [
            {"line_number": 1, "quantity": "100", "unit": "pcs", "unit_price": "0.1"},
            {"line_number": 2, "quantity": "50", "unit": "m", "unit_price": "1.5"},
        ],
    }
    data.update(kw)
    return await w.client.post(f"{QUO}/{quote_id}/revisions", headers=headers, json=data)


# ---------------------------------------------------------------------------- creation
async def test_manual_entry_creates_quote_and_immutable_revision_one(world: World) -> None:
    inquiry = await rfq(world)
    r = await post(world, body(world, inquiry))
    assert r.status_code == 201, r.text
    quote = r.json()
    assert quote["quotation_reference"] == "Q-ACM-1"
    assert quote["status"] == "received"  # never auto-accepted
    [rev] = quote["revisions"]
    assert rev["revision_number"] == 1
    assert rev["total_amount"] == "87.3400"  # 100*0.1234 + 50*1.5, exact Decimal
    assert rev["source_kind"] == "manual"
    assert rev["lines_missing"] == []
    assert quote["warnings"] == []

    async with world.sm() as s:
        row = (await s.execute(select(QuoteRevision))).scalars().all()
        assert [x.total_amount for x in row if x.id == uuid.UUID(rev["id"])] == [Decimal("87.3400")]
        audit = (
            await s.execute(select(AuditLog).where(AuditLog.action == "quotation.created"))
        ).scalar_one()
        assert audit.entity_id == uuid.UUID(quote["id"])
        assert audit.details["revision_number"] == 1
        assert audit.details["source_kind"] == "manual"
        assert audit.actor_user_id is not None
        assert "payment_terms" not in audit.details  # no document content in audit


async def test_creation_never_approves_or_creates_a_purchase_order(world: World) -> None:
    inquiry = await rfq(world)
    assert (await post(world, body(world, inquiry))).status_code == 201
    async with world.sm() as s:
        assert (await s.execute(select(func.count()).select_from(PurchaseOrder))).scalar_one() == 0
        assert (await s.execute(select(func.count()).select_from(Approval))).scalar_one() == 0
        status = (await s.execute(select(Quote.status))).scalar_one()
        assert status is QuoteStatus.RECEIVED


async def test_total_only_quotation_and_total_mismatch(world: World) -> None:
    inquiry = await rfq(world)
    r = await post(world, body(world, inquiry, lines=[], total_amount="500.5"))
    assert r.status_code == 201, r.text
    assert r.json()["revisions"][0]["total_amount"] == "500.5000"
    assert r.json()["revisions"][0]["lines"] is None
    assert "not_itemized" in r.json()["warnings"]

    bad = await post(
        world, body(world, inquiry, "Beta Metals", total_amount="1.0")
    )  # lines sum to 87.34
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "QUOTATION_INVALID"
    assert "does not equal" in bad.json()["error"]["message"]


@pytest.mark.parametrize(
    "patch",
    [
        {"lines": [{"line_number": 7, "quantity": "1", "unit": "pcs", "unit_price": "1"}]},
        {"currency": "eur"},
        {"currency": None},
        {"quotation_reference": "   "},
        {"valid_until": "2000-01-01", "quoted_on": "2001-01-01"},
        {"organization_id": str(uuid.uuid4())},
        {"status": "accepted"},
        {"lines": [{"line_number": 1, "quantity": "1", "unit_price": "0.12345"}]},
    ],
)
async def test_invalid_payloads_are_rejected_without_side_effects(
    world: World, patch: dict[str, Any]
) -> None:
    inquiry = await rfq(world)
    r = await post(world, {**body(world, inquiry), **patch})
    assert r.status_code == 422, r.text
    async with world.sm() as s:
        assert (await s.execute(select(func.count()).select_from(Quote))).scalar_one() == 0


async def test_quantity_and_unit_deviations_are_shown_not_hidden(world: World) -> None:
    inquiry = await rfq(world)
    lines = [
        {"line_number": 1, "quantity": "80", "unit": "box", "unit_price": "1"},
        {"line_number": 2, "quantity": "50", "unit": "m", "unit_price": "1"},
    ]
    r = await post(world, body(world, inquiry, lines=lines))
    assert r.status_code == 201, r.text
    assert {"quantity_differs", "unit_differs"} <= set(r.json()["warnings"])
    first = r.json()["revisions"][0]["lines"][0]
    assert Decimal(first["requested_quantity"]) == 100
    assert Decimal(first["quantity"]) == 80
    assert first["quantity_differs"] and first["unit_differs"]


async def test_one_quotation_per_supplier_and_request_and_unique_references(world: World) -> None:
    a, b = await rfq(world, "RFQ-A"), await rfq(world, "RFQ-B")
    assert (await post(world, body(world, a))).status_code == 201
    again = await post(world, body(world, a, quotation_reference="OTHER"))
    assert again.status_code == 409 and again.json()["error"]["code"] == "QUOTATION_CONFLICT"
    assert "revision" in again.json()["error"]["message"]
    # same supplier + same reference (any case) on another request: refused
    dup = await post(world, body(world, b, quotation_reference="q-acm-1"))
    assert dup.status_code == 409
    # the same reference from a different supplier is a different quotation
    assert (
        await post(world, body(world, b, "Beta Metals", quotation_reference="Q-ACM-1"))
    ).status_code == 201


async def test_supplier_eligibility_and_request_state(world: World) -> None:
    inquiry = await rfq(world)
    blocked = await post(world, body(world, inquiry, "Delta Blocked"))
    assert blocked.status_code == 422 and "blocked" in blocked.json()["error"]["message"]
    pending = await post(world, body(world, inquiry, "Gamma Supply"))
    assert pending.status_code == 201  # not approved is allowed, and flagged
    assert "supplier_not_approved" in pending.json()["warnings"]
    async with world.sm() as s, s.begin():
        await s.execute(
            update(Inquiry).where(Inquiry.id == inquiry).values(status=InquiryStatus.CLOSED)
        )
    closed = await post(world, body(world, inquiry, "Beta Metals"))
    assert closed.status_code == 422 and "closed" in closed.json()["error"]["message"]


async def test_options_list_only_eligible_open_work_for_the_form(world: World) -> None:
    closed = await rfq(world, "RFQ-CLOSED")
    async with world.sm() as s, s.begin():
        await s.execute(
            update(Inquiry).where(Inquiry.id == closed).values(status=InquiryStatus.CANCELLED)
        )
    await rfq(world, "RFQ-OPEN")
    r = await world.client.get(f"{QUO}/options", headers=BUYER)
    assert r.status_code == 200
    refs = {i["reference"] for i in r.json()["inquiries"]}
    assert "RFQ-OPEN" in refs and "RFQ-CLOSED" not in refs
    sup = {s["name"]: s["eligible"] for s in r.json()["suppliers"]}
    assert sup["Delta Blocked"] is False and sup["Acme Fasteners"] is True


# ---------------------------------------------------------------------------- tenancy / RBAC
async def test_other_tenant_cannot_reference_or_read_our_data(world: World) -> None:
    inquiry = await rfq(world)
    quote_id = (await post(world, body(world, inquiry))).json()["id"]
    outsider = await world.make_member(
        "buyer@other.example", "Buyer / Purchaser", org=world.other_org
    )

    assert (await world.client.get(f"{QUO}/{quote_id}", headers=outsider)).status_code == 404
    assert (await world.client.get(QUO, headers=outsider)).json() == []
    assert (await revise(world, quote_id, outsider)).status_code == 404
    cross = await post(world, body(world, inquiry), outsider)  # our inquiry + supplier ids
    assert cross.status_code == 404
    # an organization id in the body is never an authorization input
    smuggled = await post(
        world, {**body(world, inquiry), "organization_id": str(world.org)}, outsider
    )
    assert smuggled.status_code == 422


async def test_supplier_from_another_tenant_is_not_usable(world: World) -> None:
    inquiry = await rfq(world)
    outsider = await world.make_member(
        "buyer2@other.example", "Buyer / Purchaser", org=world.other_org
    )
    async with world.sm() as s, s.begin():
        from procurement.models import Supplier

        foreign = Supplier(
            organization_id=world.other_org, name="Foreign Ltd", normalized_name="foreign ltd"
        )
        s.add(foreign)
        await s.flush()
        foreign_id = foreign.id
    r = await post(world, body(world, inquiry, supplier_id=str(foreign_id)))
    assert r.status_code == 404 and r.json()["error"]["message"] == "Supplier not found"
    assert outsider  # silence unused


async def test_permissions_viewer_reads_but_cannot_write_and_admins_stay_tenant_scoped(
    world: World,
) -> None:
    inquiry = await rfq(world)
    quote_id = (await post(world, body(world, inquiry))).json()["id"]
    assert (await world.client.get(f"{QUO}/{quote_id}", headers=VIEWER)).status_code == 200
    assert (await world.client.get(QUO, headers=VIEWER)).status_code == 200
    assert (await post(world, body(world, inquiry, "Beta Metals"), VIEWER)).status_code == 403
    assert (await revise(world, quote_id, VIEWER)).status_code == 403
    # an organization admin carries the operational quotation permissions by default ...
    assert (await world.client.get(QUO, headers=ADMIN)).status_code == 200
    # ... but another tenant's admin only ever sees that tenant's (empty) list
    assert (await world.client.get(QUO, headers=OTHER_ADMIN)).json() == []
    assert (await world.client.get(QUO)).status_code in (401, 403)
    async with world.sm() as s:  # nothing changed
        assert (await s.execute(select(func.count()).select_from(QuoteRevision))).scalar_one() == 1


# ---------------------------------------------------------------------------- revisions
async def test_revision_preserves_history_and_is_audited(world: World) -> None:
    inquiry = await rfq(world)
    created = (await post(world, body(world, inquiry))).json()
    r = await revise(world, created["id"])
    assert r.status_code == 201, r.text
    revs = r.json()["revisions"]
    assert [x["revision_number"] for x in revs] == [1, 2]
    assert revs[0] == created["revisions"][0]  # revision 1 is byte-for-byte unchanged
    assert revs[1]["total_amount"] == "85.0000"
    assert revs[1]["revision_reason"] == "Supplier lowered the price"
    async with world.sm() as s:
        audit = (
            await s.execute(select(AuditLog).where(AuditLog.action == "quotation.revised"))
        ).scalar_one()
        assert audit.details["revision_number"] == 2
        assert audit.details["reason"] == "Supplier lowered the price"


async def test_revisions_cannot_be_updated_or_deleted_even_by_sql(world: World) -> None:
    inquiry = await rfq(world)
    created = (await post(world, body(world, inquiry))).json()
    rid = created["revisions"][0]["id"]
    async with world.sm() as s:
        with pytest.raises(DBAPIError):
            await s.execute(
                text("UPDATE quote_revisions SET total_amount = 1 WHERE id = :i"), {"i": rid}
            )
            await s.commit()
    async with world.sm() as s:
        with pytest.raises(DBAPIError):
            await s.execute(text("DELETE FROM quote_revisions WHERE id = :i"), {"i": rid})
            await s.commit()


async def test_revision_requires_current_revision_a_reason_and_a_real_change(world: World) -> None:
    inquiry = await rfq(world)
    created = (await post(world, body(world, inquiry))).json()
    qid = created["id"]
    stale = await revise(world, qid, expected_revision=5)
    assert stale.status_code == 409 and "revision 1" in stale.json()["error"]["message"]
    assert (await revise(world, qid, reason="  ")).status_code == 422
    same = await revise(
        world,
        qid,
        lines=[
            {"line_number": 1, "quantity": "100", "unit": "pcs", "unit_price": "0.1234"},
            {"line_number": 2, "quantity": "50", "unit": "m", "unit_price": "1.5"},
        ],
        quoted_on=str(PAST),
        valid_until=str(FUTURE),
        lead_time_days=14,
        payment_terms="Net 30",
    )
    assert same.status_code == 422 and "Nothing changed" in same.json()["error"]["message"]
    assert (await revise(world, qid)).status_code == 201
    again = await revise(world, qid)  # now stale (expects 1, is 2)
    assert again.status_code == 409


async def test_reference_is_immutable_and_cannot_be_sent_with_a_revision(world: World) -> None:
    inquiry = await rfq(world)
    qid = (await post(world, body(world, inquiry))).json()["id"]
    r = await revise(world, qid, quotation_reference="CHANGED")
    assert r.status_code == 422  # extra field forbidden: the reference never changes


async def test_concurrent_revisions_serialize_and_numbers_stay_gapless(world: World) -> None:
    inquiry = await rfq(world)
    qid = (await post(world, body(world, inquiry))).json()["id"]
    results = await asyncio.gather(
        *[
            revise(
                world,
                qid,
                lines=[
                    {"line_number": 1, "quantity": "100", "unit": "pcs", "unit_price": f"0.{i}"},
                    {"line_number": 2, "quantity": "50", "unit": "m", "unit_price": "1.5"},
                ],
            )
            for i in range(1, 6)
        ]
    )
    codes = sorted(r.status_code for r in results)
    assert codes == [201, 409, 409, 409, 409]  # exactly one writer wins the same base revision
    async with world.sm() as s:
        numbers = (
            (
                await s.execute(
                    select(QuoteRevision.revision_number).order_by(QuoteRevision.revision_number)
                )
            )
            .scalars()
            .all()
        )
        assert list(numbers) == [1, 2]


async def test_concurrent_creation_of_the_same_quotation_yields_one(world: World) -> None:
    inquiry = await rfq(world)
    results = await asyncio.gather(*[post(world, body(world, inquiry)) for _ in range(4)])
    assert sorted(r.status_code for r in results) == [201, 409, 409, 409]
    async with world.sm() as s:
        assert (await s.execute(select(func.count()).select_from(Quote))).scalar_one() == 1
        assert (await s.execute(select(func.count()).select_from(QuoteRevision))).scalar_one() == 1


async def test_accepted_or_rejected_quotation_cannot_be_revised(world: World) -> None:
    inquiry = await rfq(world)
    qid = (await post(world, body(world, inquiry))).json()["id"]
    async with world.sm() as s, s.begin():
        await s.execute(
            update(Quote).where(Quote.id == uuid.UUID(qid)).values(status=QuoteStatus.REJECTED)
        )
    r = await revise(world, qid)
    assert r.status_code == 409 and "rejected" in r.json()["error"]["message"]


# ---------------------------------------------------------------------------- comparison
def cmp_entries(cmp: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {e["supplier_name"]: e for g in cmp["result"]["groups"] for e in g["entries"]}


async def test_comparison_pins_exact_revisions_and_new_revisions_do_not_rewrite_it(
    world: World,
) -> None:
    inquiry = await rfq(world)
    first = (await post(world, body(world, inquiry))).json()
    await post(world, body(world, inquiry, "Beta Metals", lines=[]), BUYER)  # rejected: no total
    assert (
        await post(world, body(world, inquiry, "Beta Metals", lines=[], total_amount="120"))
    ).status_code == 201

    r = await world.client.post(CMP, headers=BUYER, json={"inquiry_id": str(inquiry)})
    assert r.status_code == 201, r.text
    cmp = r.json()
    acme = cmp_entries(cmp)["Acme Fasteners"]
    assert acme["quotation_reference"] == "Q-ACM-1"
    assert acme["quote_revision_id"] == first["revisions"][0]["id"]
    assert acme["source"]["total_amount"] == "87.3400"
    assert acme["source"]["quoted_on"] == str(PAST)
    assert Decimal(acme["lines"][0]["quoted_quantity"]) == 100
    version = cmp["version"]

    assert (await revise(world, first["id"])).status_code == 201
    after = (await world.client.get(f"{CMP}/{cmp['id']}", headers=BUYER)).json()
    acme2 = cmp_entries(after)["Acme Fasteners"]
    assert acme2["quote_revision_id"] == first["revisions"][0]["id"]  # still revision 1
    assert acme2["revision_number"] == 1
    assert acme2["source"]["total_amount"] == "87.3400"
    assert "superseded_revision" in acme2["flags"]
    assert after["version"] == version  # nothing silently changed

    refreshed = await world.client.put(
        f"{CMP}/{cmp['id']}",
        headers=BUYER,
        json={"expected_version": version, "refresh_revisions": True},
    )
    assert cmp_entries(refreshed.json())["Acme Fasteners"]["revision_number"] == 2
    assert refreshed.json()["version"] == version + 1  # explicit, versioned, audited


async def test_currencies_stay_separate_and_are_never_converted(world: World) -> None:
    inquiry = await rfq(world)
    assert (await post(world, body(world, inquiry, currency="EUR"))).status_code == 201
    usd = await post(world, body(world, inquiry, "Beta Metals", currency="USD"))
    assert usd.status_code == 201
    cmp = (await world.client.post(CMP, headers=BUYER, json={"inquiry_id": str(inquiry)})).json()
    assert cmp["result"]["cross_currency"] is True
    groups = {g["currency"]: g for g in cmp["result"]["groups"]}
    assert set(groups) == {"EUR", "USD"}
    assert [e["supplier_name"] for e in groups["USD"]["entries"]] == ["Beta Metals"]
    assert groups["USD"]["entries"][0]["source"]["total_amount"] == "87.3400"  # unconverted


async def test_incomplete_expired_and_blocked_quotations_cannot_be_recommended(
    world: World,
) -> None:
    inquiry = await rfq(world)
    partial_lines = [{"line_number": 1, "quantity": "100", "unit": "pcs", "unit_price": "0.01"}]
    ok = (await post(world, body(world, inquiry))).json()
    partial = (await post(world, body(world, inquiry, "Beta Metals", lines=partial_lines))).json()
    expired = (
        await post(
            world,
            body(world, inquiry, "Epsilon Corp", valid_until=str(PAST), quoted_on=str(PAST)),
        )
    ).json()
    assert "partial_line_coverage" in partial["warnings"] and "quote_expired" in expired["warnings"]
    assert partial["revisions"][0]["lines_missing"] == [2]

    cmp = (await world.client.post(CMP, headers=BUYER, json={"inquiry_id": str(inquiry)})).json()
    e = cmp_entries(cmp)
    assert e["Beta Metals"]["complete"] is False
    assert e["Beta Metals"]["rank"] is None  # the cheapest total is NOT silently ranked first
    assert "partial_line_coverage" in e["Beta Metals"]["flags"]
    assert e["Beta Metals"]["recommendable"] is False
    assert "quote_expired" in e["Epsilon Corp"]["flags"]
    assert e["Epsilon Corp"]["recommendable"] is False
    assert e["Acme Fasteners"]["recommendable"] is True

    for entry in ("Beta Metals", "Epsilon Corp"):
        r = await world.client.post(
            f"{CMP}/{cmp['id']}/recommendation",
            headers=BUYER,
            json={
                "expected_version": cmp["version"],
                "quote_id": e[entry]["quote_id"],
                "rationale": "cheapest",
            },
        )
        assert r.status_code == 409 and r.json()["error"]["code"] == "NOT_RECOMMENDABLE"
    assert ok["id"] == e["Acme Fasteners"]["quote_id"]


async def test_recommendation_is_not_an_approval_and_makes_no_purchase_order(world: World) -> None:
    inquiry = await rfq(world)
    q = (await post(world, body(world, inquiry))).json()
    cmp = (await world.client.post(CMP, headers=BUYER, json={"inquiry_id": str(inquiry)})).json()
    rec = await world.client.post(
        f"{CMP}/{cmp['id']}/recommendation",
        headers=BUYER,
        json={"expected_version": cmp["version"], "quote_id": q["id"], "rationale": "only offer"},
    )
    assert rec.status_code == 200
    assert rec.json()["recommendation"]["is_approved_decision"] is False
    async with world.sm() as s:
        assert (await s.execute(select(func.count()).select_from(PurchaseOrder))).scalar_one() == 0
        assert (await s.execute(select(func.count()).select_from(Approval))).scalar_one() == 0


async def test_list_and_get_expose_latest_revision_and_filter_by_request(world: World) -> None:
    a, b = await rfq(world, "RFQ-A"), await rfq(world, "RFQ-B")
    qa = (await post(world, body(world, a))).json()
    await post(world, body(world, b, "Beta Metals"))
    await revise(world, qa["id"])
    all_items = (await world.client.get(QUO, headers=BUYER)).json()
    assert len(all_items) == 2
    only_a = (await world.client.get(QUO, params={"inquiry_id": str(a)}, headers=BUYER)).json()
    assert [(i["inquiry_reference"], i["revision_count"], i["total_amount"]) for i in only_a] == [
        ("RFQ-A", 2, "85.0000")
    ]
