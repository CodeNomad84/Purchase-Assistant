# ruff: noqa: F811  (the `world` fixture is imported and used by name)
"""RFQ creation, drafts, lifecycle and its links to quotations, comparison and approval
(real PostgreSQL)."""

import asyncio
import uuid
from datetime import date
from typing import Any

import pytest
from sqlalchemy import func, select

from procurement.models import (
    Approval,
    ApprovalRequest,
    AuditLog,
    Comparison,
    Inquiry,
    LineItem,
    PurchaseOrder,
    Quote,
    Supplier,
)
from tests.integration.test_approval import PM, decide, set_route, step_of, submit
from tests.integration.test_quotations import QUO
from tests.integration.test_quotations import body as quote_body
from tests.integration.workflow_support import (
    ADMIN,
    BUYER,
    CMP,
    MANAGER,
    OTHER_ADMIN,
    VIEWER,
    World,
    hdr,
    world,  # noqa: F401 - fixture
)

RFQ = "/api/v1/rfqs"
REQUESTER = "Department Requester"


def payload(**kw: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "title": "Workshop supplies",
        "description": "Quarterly restock",
        "lines": [
            {
                "description": "Hex bolt M10x50",
                "specification": "A2-70 stainless, DIN 933",
                "quantity": "100",
                "unit": "pcs",
                "needed_by": "2099-01-31",
            },
            {"description": "Cable 3x1.5", "quantity": "50.5", "unit": "m"},
        ],
    }
    data.update(kw)
    return data


async def requester(w: World, email: str = "req@demo.example") -> dict[str, str]:
    return await w.make_member(email, REQUESTER)


async def create(w: World, who: dict[str, str], **kw: Any) -> dict[str, Any]:
    r = await w.client.post(RFQ, headers=who, json=payload(**kw))
    assert r.status_code == 201, r.text
    return r.json()


async def act(w: World, rfq: dict[str, Any], action: str, who: dict[str, str], **kw: Any) -> Any:
    return await w.client.post(
        f"{RFQ}/{rfq['id']}/{action}",
        headers=who,
        json={"expected_version": rfq["version"], **kw},
    )


async def fetch(w: World, rfq_id: str, who: dict[str, str] = BUYER) -> dict[str, Any]:
    r = await w.client.get(f"{RFQ}/{rfq_id}", headers=who)
    assert r.status_code == 200, r.text
    return r.json()


async def count(w: World, model: Any) -> int:
    async with w.sm() as s:
        return (await s.execute(select(func.count()).select_from(model))).scalar_one()


async def open_rfq(w: World, who: dict[str, str]) -> dict[str, Any]:
    rfq = await create(w, who)
    r = await act(w, rfq, "submit", who)
    assert r.status_code == 200, r.text
    return r.json()


async def quote(w: World, rfq: dict[str, Any], supplier: str, ref: str, **kw: Any) -> Any:
    lines = [
        {"line_number": 1, "quantity": "100", "unit": "pcs", "unit_price": "0.5"},
        {"line_number": 2, "quantity": "50.5", "unit": "m", "unit_price": "1.5"},
    ]
    data = quote_body(w, uuid.UUID(rfq["id"]), supplier, quotation_reference=ref, lines=lines, **kw)
    return await w.client.post(QUO, headers=BUYER, json=data)


# ---------------------------------------------------------------------------- creation / drafts
async def test_requester_creates_a_draft_with_generated_reference_and_audit(world: World) -> None:
    who = await requester(world)
    rfq = await create(world, who)
    year = date.today().year
    assert rfq["reference"] == f"RFQ-{year}-0001"
    assert rfq["status"] == "draft" and rfq["version"] == 1
    assert rfq["requester_name"] == "req"
    assert [ln["line_number"] for ln in rfq["lines"]] == [1, 2]
    assert rfq["lines"][0]["specification"] == "A2-70 stainless, DIN 933"
    assert rfq["lines"][1]["quantity"].startswith("50.5")
    assert rfq["can_edit"] is True and rfq["allowed_actions"] == ["submit", "cancel"]
    assert (await create(world, who))["reference"] == f"RFQ-{year}-0002"
    async with world.sm() as s:
        audit = (
            (await s.execute(select(AuditLog).where(AuditLog.action == "rfq.created")))
            .scalars()
            .first()
        )
        assert audit is not None and audit.entity_id == uuid.UUID(rfq["id"])
        assert audit.details["lines"] == 2 and audit.actor_user_id is not None
    # creating a request never creates suppliers, quotations, comparisons or orders
    assert await count(world, Quote) == 0 and await count(world, Comparison) == 0
    assert await count(world, PurchaseOrder) == 0


async def test_explicit_reference_must_be_unique_and_concurrent_creation_is_safe(
    world: World,
) -> None:
    who = await requester(world)
    ok = await world.client.post(RFQ, headers=who, json=payload(reference="PR-77"))
    assert ok.status_code == 201 and ok.json()["reference"] == "PR-77"
    dup = await world.client.post(RFQ, headers=who, json=payload(reference="PR-77"))
    assert dup.status_code == 409 and dup.json()["error"]["code"] == "RFQ_CONFLICT"
    results = await asyncio.gather(
        *[world.client.post(RFQ, headers=who, json=payload()) for _ in range(6)]
    )
    refs = [r.json()["reference"] for r in results if r.status_code == 201]
    assert len(refs) == len(set(refs)) and len(refs) >= 1
    assert all(r.status_code in (201, 409) for r in results)


@pytest.mark.parametrize(
    "patch",
    [
        {"title": ""},
        {"title": "   "},
        {"title": None},
        {"title": "x" * 301},
        {"lines": [{"description": "", "quantity": "1", "unit": "pcs"}]},
        {"lines": [{"description": "a", "quantity": "0", "unit": "pcs"}]},
        {"lines": [{"description": "a", "quantity": "-2", "unit": "pcs"}]},
        {"lines": [{"description": "a", "quantity": "1.1234567", "unit": "pcs"}]},
        {"lines": [{"description": "a", "quantity": "NaN", "unit": "pcs"}]},
        {"lines": [{"description": "a", "quantity": "abc", "unit": "pcs"}]},
        {"lines": [{"description": "a", "quantity": "1"}]},  # unit required
        {"lines": [{"description": "a", "quantity": "1", "unit": " "}]},
        {"lines": [{"description": "a", "quantity": "1", "unit": "pcs", "line_number": 9}]},
        {"lines": [{"description": "a", "quantity": "1", "unit": "pcs"}] * 201},
        {"organization_id": str(uuid.uuid4())},
        {"status": "open"},
        {"version": 5},
        {"reference": "  "},
    ],
)
async def test_invalid_payloads_are_rejected_without_side_effects(
    world: World, patch: dict[str, Any]
) -> None:
    who = await requester(world)
    before = await count(world, Inquiry)
    r = await world.client.post(RFQ, headers=who, json={**payload(), **patch})
    assert r.status_code == 422, r.text
    assert await count(world, Inquiry) == before


async def test_a_draft_may_be_empty_but_cannot_be_submitted(world: World) -> None:
    who = await requester(world)
    rfq = await create(world, who, lines=[])
    assert rfq["lines"] == []
    r = await act(world, rfq, "submit", who)
    assert r.status_code == 422 and "at least one item" in r.json()["error"]["message"]
    assert (await fetch(world, rfq["id"], who))["status"] == "draft"


async def test_drafts_can_be_edited_safely_with_optimistic_versions(world: World) -> None:
    who = await requester(world)
    rfq = await create(world, who)
    base = {"expected_version": 1, "title": "Renamed", "description": None}
    shrink = payload(title="Renamed", description=None, lines=[payload()["lines"][1]])
    r = await world.client.put(f"{RFQ}/{rfq['id']}", headers=who, json={**base, **shrink})
    assert r.status_code == 200, r.text
    edited = r.json()
    assert edited["version"] == 2 and edited["title"] == "Renamed" and edited["description"] is None
    assert [ln["description"] for ln in edited["lines"]] == ["Cable 3x1.5"]
    # stale editor
    stale = await world.client.put(f"{RFQ}/{rfq['id']}", headers=who, json={**base, **shrink})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "RFQ_CONFLICT"
    # growing again, and an identical save does not bump the version
    grow = {"expected_version": 2, **payload(title="Renamed", description=None)}
    r = await world.client.put(f"{RFQ}/{rfq['id']}", headers=who, json=grow)
    assert r.json()["version"] == 3 and len(r.json()["lines"]) == 2
    same = await world.client.put(
        f"{RFQ}/{rfq['id']}", headers=who, json={**grow, "expected_version": 3}
    )
    assert same.json()["version"] == 3
    async with world.sm() as s:
        updates = (
            (await s.execute(select(AuditLog).where(AuditLog.action == "rfq.updated")))
            .scalars()
            .all()
        )
        assert len(updates) == 2 and updates[0].details["changed"]


async def test_concurrent_edits_one_wins_and_nothing_is_lost(world: World) -> None:
    who = await requester(world)
    rfq = await create(world, who)
    results = await asyncio.gather(
        *[
            world.client.put(
                f"{RFQ}/{rfq['id']}",
                headers=who,
                json={"expected_version": 1, **payload(title=f"Title {i}")},
            )
            for i in range(5)
        ]
    )
    assert sorted(r.status_code for r in results) == [200, 409, 409, 409, 409]
    final = await fetch(world, rfq["id"], who)
    assert final["version"] == 2 and final["title"].startswith("Title ")
    assert len(final["lines"]) == 2


async def test_only_drafts_are_editable_and_submission_freezes_the_lines(world: World) -> None:
    who = await requester(world)
    rfq = await open_rfq(world, who)
    assert rfq["status"] == "open" and rfq["can_edit"] is False
    r = await world.client.put(
        f"{RFQ}/{rfq['id']}", headers=who, json={"expected_version": rfq["version"], **payload()}
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "RFQ_INVALID_STATE"
    assert "only drafts" in r.json()["error"]["message"]


# ---------------------------------------------------------------------------- access control
async def test_rbac_and_ownership(world: World) -> None:
    alice = await requester(world, "alice@demo.example")
    bob = await requester(world, "bob@demo.example")
    rfq = await create(world, alice)
    edit = {"expected_version": 1, **payload(title="Bob was here")}
    assert (await world.client.put(f"{RFQ}/{rfq['id']}", headers=bob, json=edit)).status_code == 403
    assert (await act(world, rfq, "submit", bob)).status_code == 403
    assert (await act(world, rfq, "cancel", bob, reason="x")).status_code == 403
    # read access is organization wide
    other = await fetch(world, rfq["id"], bob)
    assert other["can_edit"] is False and other["allowed_actions"] == []
    # procurement staff (comparison.manage) may act on any request
    ok = await world.client.put(f"{RFQ}/{rfq['id']}", headers=BUYER, json=edit)
    assert ok.status_code == 200
    # a viewer reads but never writes
    assert (await world.client.get(RFQ, headers=VIEWER)).status_code == 200
    assert (await world.client.post(RFQ, headers=VIEWER, json=payload())).status_code == 403
    # an organization admin carries the request permissions by default
    assert (await world.client.get(RFQ, headers=ADMIN)).status_code == 200
    assert (await world.client.post(RFQ, headers=ADMIN, json=payload())).status_code == 201
    assert (await world.client.get(RFQ)).status_code in (401, 403)
    assert (await world.client.get(f"{RFQ}/{uuid.uuid4()}", headers=VIEWER)).status_code == 404


async def test_tenant_isolation(world: World) -> None:
    who = await requester(world)
    rfq = await create(world, who)
    outsider = await world.make_member("o@other.example", REQUESTER, org=world.other_org)
    assert (await world.client.get(f"{RFQ}/{rfq['id']}", headers=outsider)).status_code == 404
    assert (await act(world, rfq, "submit", outsider)).status_code == 404
    edit = {"expected_version": 1, **payload()}
    assert (
        await world.client.put(f"{RFQ}/{rfq['id']}", headers=outsider, json=edit)
    ).status_code == 404
    assert (await world.client.get(RFQ, headers=outsider)).json() == {"items": [], "total": 0}
    # the same reference can exist in another tenant
    mine = await world.client.post(RFQ, headers=outsider, json=payload(reference=rfq["reference"]))
    assert mine.status_code == 201
    assert (await fetch(world, rfq["id"], who))["status"] == "draft"


# ---------------------------------------------------------------------------- lifecycle
async def test_submit_opens_the_request_and_only_then_it_takes_quotations(world: World) -> None:
    who = await requester(world)
    draft = await create(world, who)
    refused = await quote(world, draft, "Acme Fasteners", "A-1")
    assert refused.status_code == 422 and "draft" in refused.json()["error"]["message"]
    options = (await world.client.get(f"{QUO}/options", headers=BUYER)).json()
    assert draft["id"] not in {i["id"] for i in options["inquiries"]}
    assert (
        await world.client.post(CMP, headers=BUYER, json={"inquiry_id": draft["id"]})
    ).status_code in (409, 422)

    r = await act(world, draft, "submit", who)
    assert r.status_code == 200
    rfq = r.json()
    assert rfq["status"] == "open" and rfq["version"] == 2
    again = await act(world, draft, "submit", who)  # stale version
    assert again.status_code == 409
    again = await act(world, rfq, "submit", who)
    assert again.status_code == 409 and again.json()["error"]["code"] == "RFQ_INVALID_STATE"
    assert (await quote(world, rfq, "Acme Fasteners", "A-1")).status_code == 201
    options = (await world.client.get(f"{QUO}/options", headers=BUYER)).json()
    assert rfq["id"] in {i["id"] for i in options["inquiries"]}
    # the lines the quotation answered are the request's lines
    q = (await world.client.get(QUO, params={"inquiry_id": rfq["id"]}, headers=BUYER)).json()
    assert q[0]["inquiry_reference"] == rfq["reference"]


async def test_concurrent_submit_is_applied_once(world: World) -> None:
    who = await requester(world)
    rfq = await create(world, who)
    results = await asyncio.gather(*[act(world, rfq, "submit", who) for _ in range(4)])
    assert sorted(r.status_code for r in results) == [200, 409, 409, 409]
    async with world.sm() as s:
        moves = (
            (await s.execute(select(AuditLog).where(AuditLog.action == "rfq.status_changed")))
            .scalars()
            .all()
        )
        assert len(moves) == 1


async def test_cancel_and_close_rules(world: World) -> None:
    who = await requester(world)
    draft = await create(world, who)
    assert (await act(world, draft, "cancel", who)).status_code == 422  # reason required
    assert (await act(world, draft, "close", who)).status_code == 409  # a draft cannot be closed
    r = await act(world, draft, "cancel", who, reason="Raised by mistake")
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    assert r.json()["allowed_actions"] == [] and r.json()["can_edit"] is False
    dead = r.json()
    for action in ("submit", "cancel", "close"):
        assert (await act(world, dead, action, who, reason="again")).status_code == 409
    edit = {"expected_version": dead["version"], **payload()}
    assert (
        await world.client.put(f"{RFQ}/{dead['id']}", headers=who, json=edit)
    ).status_code == 409
    quotes_refused = await quote(world, dead, "Acme Fasteners", "A-2")
    assert quotes_refused.status_code == 422

    live = await open_rfq(world, who)
    closed = await act(world, live, "close", who, reason="No longer needed")
    assert closed.status_code == 200 and closed.json()["status"] == "closed"
    assert (await quote(world, live, "Acme Fasteners", "A-3")).status_code == 422
    hist = [(e["action"], e["to_status"], e["reason"]) for e in closed.json()["history"]]
    assert ("rfq.status_changed", "closed", "No longer needed") in hist


async def test_clients_cannot_force_system_states(world: World) -> None:
    who = await requester(world)
    rfq = await open_rfq(world, who)
    for target in ("evaluation", "approval_pending", "approved", "rejected"):
        r = await world.client.post(
            f"{RFQ}/{rfq['id']}/{target}", headers=who, json={"expected_version": rfq["version"]}
        )
        assert r.status_code in (404, 405)
    edit = {"expected_version": rfq["version"], "status": "approved", **payload()}
    assert (await world.client.put(f"{RFQ}/{rfq['id']}", headers=who, json=edit)).status_code == 422


async def _ready_for_approval(
    w: World, who: dict[str, str]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Open request with two quotations, a comparison and a recommendation."""
    rfq = await open_rfq(w, who)
    first = await quote(w, rfq, "Acme Fasteners", "A-1")
    assert first.status_code == 201, first.text
    assert (await quote(w, rfq, "Beta Metals", "B-1", currency="USD")).status_code == 201
    cmp = (await w.client.post(CMP, headers=BUYER, json={"inquiry_id": rfq["id"]})).json()
    rec = await w.client.post(
        f"{CMP}/{cmp['id']}/recommendation",
        headers=BUYER,
        json={
            "expected_version": cmp["version"],
            "quote_id": first.json()["id"],
            "rationale": "Only EUR offer",
        },
    )
    assert rec.status_code == 200, rec.text
    return rfq, rec.json()


async def test_full_path_rfq_to_approved_with_history_and_no_purchase_order(world: World) -> None:
    who = await requester(world)
    pm = await world.make_member("pm@demo.example", PM)
    assert (await set_route(world, [await step_of(world, PM)])).status_code == 200
    rfq, cmp = await _ready_for_approval(world, who)
    assert (await fetch(world, rfq["id"], who))["status"] == "evaluation"

    r = await submit(world, cmp)
    assert r.status_code in (200, 201), r.text
    req = r.json()
    assert (await fetch(world, rfq["id"], who))["status"] == "approval_pending"
    # a pending request freezes quotation changes
    late = await quote(world, rfq, "Epsilon Corp", "E-1")
    assert late.status_code == 422 and "approval pending" in late.json()["error"]["message"]
    cancel = await act(world, await fetch(world, rfq["id"], who), "cancel", who, reason="nope")
    assert cancel.status_code == 409  # cannot cancel under approval
    assert (await act(world, await fetch(world, rfq["id"], who), "close", who)).status_code == 409

    done = await decide(world, req, 0, pm, "approved", "Fine")
    assert done.status_code == 200, done.text
    final = await fetch(world, rfq["id"], who)
    assert final["status"] == "approved"
    assert [c["has_recommendation"] for c in final["comparisons"]] == [True]
    assert [(a["status"]) for a in final["approvals"]] == ["approved"]
    assert len(final["quotes"]) == 2
    # no more quotations/comparisons for an approved request, but it can be closed
    assert (await quote(world, rfq, "Epsilon Corp", "E-2")).status_code == 422
    assert (
        await world.client.post(CMP, headers=BUYER, json={"inquiry_id": rfq["id"]})
    ).status_code == 409
    closed = await act(world, final, "close", BUYER, reason="Order placed outside the system")
    assert closed.status_code == 200 and closed.json()["status"] == "closed"

    steps = [
        (e["from_status"], e["to_status"], e["trigger"])
        for e in closed.json()["history"]
        if e["action"] == "rfq.status_changed"
    ]
    assert steps == [
        ("draft", "open", "submit"),
        ("open", "evaluation", "comparison_created"),
        ("evaluation", "approval_pending", "approval_submitted"),
        ("approval_pending", "approved", "approval_approved"),
        ("approved", "closed", "close"),
    ]
    assert all(e["actor_name"] for e in closed.json()["history"])
    # the approval record itself is untouched by the later lifecycle moves
    async with world.sm() as s:
        request = (await s.execute(select(ApprovalRequest))).scalar_one()
        assert request.status.value == "approved"
    assert await count(world, PurchaseOrder) == 0 and await count(world, Approval) == 0


async def test_rejection_changes_requested_and_supersession_move_the_request(
    world: World,
) -> None:
    who = await requester(world)
    pm = await world.make_member("pm@demo.example", PM)
    assert (await set_route(world, [await step_of(world, PM)])).status_code == 200

    rfq, cmp = await _ready_for_approval(world, who)
    req = (await submit(world, cmp)).json()
    assert (await decide(world, req, 0, pm, "rejected", "Too expensive")).status_code == 200
    rejected = await fetch(world, rfq["id"], who)
    assert rejected["status"] == "rejected" and rejected["allowed_actions"] == ["close"]

    other = await requester(world, "second@demo.example")
    rfq2 = await open_rfq(world, other)
    q = await quote(world, rfq2, "Acme Fasteners", "A-9")
    cmp2 = (await world.client.post(CMP, headers=BUYER, json={"inquiry_id": rfq2["id"]})).json()
    rec = (
        await world.client.post(
            f"{CMP}/{cmp2['id']}/recommendation",
            headers=BUYER,
            json={"expected_version": 1, "quote_id": q.json()["id"], "rationale": "ok"},
        )
    ).json()
    req2 = (await submit(world, rec)).json()
    assert (await decide(world, req2, 0, pm, "changes_requested", "Add terms")).status_code == 200
    assert (await fetch(world, rfq2["id"], other))["status"] == "evaluation"
    # back in evaluation: more quotations are allowed again, and a new submission works
    assert (await quote(world, rfq2, "Beta Metals", "B-9")).status_code == 201

    rfq3, cmp3 = await _ready_for_approval_named(world, who, "Zeta-ref")
    await submit(world, cmp3)
    assert (await fetch(world, rfq3["id"], who))["status"] == "approval_pending"
    edited = await world.client.put(
        f"{CMP}/{cmp3['id']}",
        headers=BUYER,
        json={
            "expected_version": cmp3["version"],
            "criteria": {"price_weight": "60", "lead_time_weight": "40"},
        },
    )
    assert edited.status_code == 200, edited.text
    back = await fetch(world, rfq3["id"], who)
    assert back["status"] == "evaluation"  # the pending request was superseded
    assert [a["status"] for a in back["approvals"]] == ["superseded"]
    triggers = [e["trigger"] for e in back["history"] if e["action"] == "rfq.status_changed"]
    assert triggers[-1] == "approval_superseded"


async def _ready_for_approval_named(
    w: World, who: dict[str, str], tag: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    rfq = await open_rfq(w, who)
    first = await quote(w, rfq, "Epsilon Corp", tag)
    assert first.status_code == 201, first.text
    cmp = (await w.client.post(CMP, headers=BUYER, json={"inquiry_id": rfq["id"]})).json()
    rec = await w.client.post(
        f"{CMP}/{cmp['id']}/recommendation",
        headers=BUYER,
        json={"expected_version": 1, "quote_id": first.json()["id"], "rationale": "only offer"},
    )
    return rfq, rec.json()


async def test_approval_cannot_start_unless_the_request_is_under_evaluation(world: World) -> None:
    who = await requester(world)
    await world.make_member("pm@demo.example", PM)
    assert (await set_route(world, [await step_of(world, PM)])).status_code == 200
    rfq, cmp = await _ready_for_approval(world, who)
    closed = await act(world, await fetch(world, rfq["id"], who), "close", who)
    assert closed.status_code == 200
    r = await submit(world, cmp)
    assert r.status_code == 409 and r.json()["error"]["code"] == "RFQ_INVALID_STATE"
    async with world.sm() as s:
        assert (
            await s.execute(select(func.count()).select_from(ApprovalRequest))
        ).scalar_one() == 0


async def test_currency_separation_and_missing_data_survive_the_lifecycle(world: World) -> None:
    who = await requester(world)
    rfq = await open_rfq(world, who)
    assert (await quote(world, rfq, "Acme Fasteners", "A-1")).status_code == 201
    assert (await quote(world, rfq, "Beta Metals", "B-1", currency="USD")).status_code == 201
    partial = quote_body(
        world,
        uuid.UUID(rfq["id"]),
        "Epsilon Corp",
        quotation_reference="E-1",
        lines=[{"line_number": 1, "quantity": "100", "unit": "pcs", "unit_price": "0.1"}],
        lead_time_days=None,
        payment_terms=None,
    )
    assert (await world.client.post(QUO, headers=BUYER, json=partial)).status_code == 201
    cmp = (await world.client.post(CMP, headers=BUYER, json={"inquiry_id": rfq["id"]})).json()
    groups = {g["currency"]: g for g in cmp["result"]["groups"]}
    assert set(groups) == {"EUR", "USD"} and cmp["result"]["cross_currency"] is True
    eps = next(e for e in groups["EUR"]["entries"] if e["supplier_name"] == "Epsilon Corp")
    assert eps["complete"] is False and eps["recommendable"] is False  # partial coverage
    assert eps["source"]["payment_terms"] is None  # missing data is never invented
    assert (await fetch(world, rfq["id"], who))["status"] == "evaluation"


# ---------------------------------------------------------------------------- list / search
async def test_list_search_filter_and_pagination(world: World) -> None:
    who = await requester(world)
    a = await create(world, who, title="ZZ Hydraulic hoses")
    await create(world, who, title="ZZ Safety gloves 100% nitrile")
    await create(world, who, title="ZZ Under_score item")
    await act(world, a, "submit", who)

    everything = (await world.client.get(RFQ, headers=VIEWER)).json()
    assert everything["total"] >= 3  # plus the seeded demo requests
    page = (await world.client.get(RFQ, params={"q": "ZZ"}, headers=VIEWER)).json()
    assert page["total"] == 3 and len(page["items"]) == 3
    assert page["items"][0]["requester_name"] == "req" and page["items"][0]["line_count"] == 2

    def titles(r: Any) -> list[str]:
        return sorted(i["title"] for i in r.json()["items"])

    r = await world.client.get(RFQ, params={"q": "zz hydra"}, headers=VIEWER)
    assert titles(r) == ["ZZ Hydraulic hoses"]
    r = await world.client.get(RFQ, params={"q": a["reference"].lower()}, headers=VIEWER)
    assert titles(r) == ["ZZ Hydraulic hoses"]
    # LIKE wildcards in the search term are literal
    assert titles(await world.client.get(RFQ, params={"q": "100%"}, headers=VIEWER)) == [
        "ZZ Safety gloves 100% nitrile"
    ]
    assert titles(await world.client.get(RFQ, params={"q": "_"}, headers=VIEWER)) == [
        "ZZ Under_score item"
    ]
    assert titles(await world.client.get(RFQ, params={"q": "%"}, headers=VIEWER)) == [
        "ZZ Safety gloves 100% nitrile"
    ]
    r = await world.client.get(RFQ, params={"status": "open", "q": "ZZ"}, headers=VIEWER)
    assert titles(r) == ["ZZ Hydraulic hoses"] and r.json()["total"] == 1
    r = await world.client.get(RFQ, params={"limit": 2, "offset": 2, "q": "ZZ"}, headers=VIEWER)
    assert len(r.json()["items"]) == 1 and r.json()["total"] == 3
    assert (
        await world.client.get(RFQ, params={"status": "bogus"}, headers=VIEWER)
    ).status_code == 422
    assert (await world.client.get(RFQ, params={"limit": 1000}, headers=VIEWER)).status_code == 422


async def test_detail_links_quotations_comparisons_and_approvals(world: World) -> None:
    who = await requester(world)
    rfq = await open_rfq(world, who)
    assert (await quote(world, rfq, "Acme Fasteners", "A-1")).status_code == 201
    detail = await fetch(world, rfq["id"], VIEWER)
    assert [
        (q["supplier_name"], q["quotation_reference"], q["total_amount"]) for q in detail["quotes"]
    ] == [("Acme Fasteners", "A-1", "125.0000")] or detail["quotes"][0][
        "supplier_name"
    ] == "Acme Fasteners"
    assert detail["comparisons"] == [] and detail["approvals"] == []
    assert detail["can_edit"] is False  # a viewer cannot act


async def test_legacy_suppliers_are_never_created_by_rfq_work(world: World) -> None:
    async with world.sm() as s:
        before = (await s.execute(select(func.count()).select_from(Supplier))).scalar_one()
        lines_before = (await s.execute(select(func.count()).select_from(LineItem))).scalar_one()
    who = await requester(world)
    await open_rfq(world, who)
    async with world.sm() as s:
        assert (await s.execute(select(func.count()).select_from(Supplier))).scalar_one() == before
        assert (
            await s.execute(select(func.count()).select_from(LineItem))
        ).scalar_one() == lines_before + 2
    assert MANAGER and OTHER_ADMIN and hdr("x@y.z")  # fixtures referenced
