# ruff: noqa: F811  (the `world` fixture is imported and used by name)
"""Review & approval workflow against a real PostgreSQL database."""

import asyncio
import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from procurement.models import (
    ApprovalRequest,
    ApprovalStepDecision,
    AuditLog,
    PurchaseOrder,
)
from tests.integration.workflow_support import (
    ADMIN,
    APR,
    BUYER,
    CMP,
    MANAGER,
    OTHER_ADMIN,
    VIEWER,
    World,
    hdr,
    world,  # noqa: F401 - fixture
)

PM = "Procurement Manager"
FIN = "Finance / Budget Approver"
CEO = "CEO / Executive Approver"


async def recommended(w: World, *, who: dict[str, str] = BUYER) -> dict[str, Any]:
    """A comparison with a recommendation, ready to submit."""
    acme = await w.add_quote(w.inquiry, "Acme Fasteners", "1000")
    await w.add_quote(w.inquiry, "Beta Metals", "1200")
    cmp = (await w.client.post(CMP, headers=who, json={"inquiry_id": str(w.inquiry)})).json()
    r = await w.client.post(
        f"{CMP}/{cmp['id']}/recommendation",
        headers=who,
        json={"expected_version": 1, "quote_id": str(acme), "rationale": "Lowest price"},
    )
    assert r.status_code == 200, r.text
    return r.json()


async def submit(
    w: World, cmp: dict[str, Any], who: dict[str, str] = BUYER, **extra: Any
) -> httpx.Response:
    return await w.client.post(
        APR,
        headers={**who, **extra.pop("headers", {})},
        json={"comparison_id": cmp["id"], "expected_version": cmp["version"], **extra},
    )


async def decide(
    w: World,
    req: dict[str, Any],
    step: int,
    who: dict[str, str],
    decision: str = "approved",
    comment: str | None = None,
    sha: str | None = None,
) -> httpx.Response:
    return await w.client.post(
        f"{APR}/{req['id']}/steps/{req['steps'][step]['id']}/decision",
        headers=who,
        json={
            "decision": decision,
            "comment": comment,
            "payload_sha256": sha or req["payload_sha256"],
        },
    )


async def set_route(
    w: World, steps: list[dict[str, Any]], *, block_self: bool = True, version: int | None = None
) -> httpx.Response:
    return await w.client.put(
        f"{APR}/policy",
        headers=MANAGER,
        json={
            "name": "Test route",
            "block_self_approval": block_self,
            "steps": steps,
            "expected_version": version,
        },
    )


async def step_of(w: World, role: str, stage: int = 1, **extra: Any) -> dict[str, Any]:
    return {
        "name": role,
        "stage": stage,
        "role_id": str(await w.role_id(role)),
        **extra,
    }


async def get(w: World, req_id: str, who: dict[str, str]) -> dict[str, Any]:
    r = await w.client.get(f"{APR}/{req_id}", headers=who)
    assert r.status_code == 200, r.text
    return r.json()


# --- submission ---------------------------------------------------------------------------------


async def test_submit_needs_a_recommendation_permission_and_a_reviewer(world: World) -> None:
    await world.add_quote(world.inquiry, "Acme Fasteners", "1000")
    cmp = (
        await world.client.post(CMP, headers=BUYER, json={"inquiry_id": str(world.inquiry)})
    ).json()
    r = await submit(world, cmp)
    assert r.status_code == 409 and "recommendation" in r.json()["error"]["message"].lower()
    cmp = await recommended_from(world, cmp)
    assert (await submit(world, cmp, VIEWER)).status_code == 403
    # an organization admin may submit (approval.submit is operational), but has no review duty,
    # so it hits the same "no eligible reviewer" wall as anyone else while no reviewer exists
    r = await submit(world, cmp, ADMIN)
    assert r.status_code == 409 and "eligible reviewer" in r.json()["error"]["message"]
    # the default route needs a Procurement Manager; none exists yet
    r = await submit(world, cmp)
    assert r.status_code == 409 and "eligible reviewer" in r.json()["error"]["message"]
    await world.make_member("pm@demo.example", PM)
    r = await submit(world, cmp)
    assert r.status_code == 201, r.text
    req = r.json()
    assert req["status"] == "pending" and req["comparison_version"] == cmp["version"]
    assert [(s["name"], s["status"]) for s in req["steps"]] == [(PM, "active")]
    assert req["payload"]["recommendation"]["supplier_name"] == "Acme Fasteners"
    assert req["creates_purchase_order"] is False and len(req["payload_sha256"]) == 64
    fresh = (await world.client.get(f"{CMP}/{cmp['id']}", headers=BUYER)).json()
    assert [(a["status"], a["is_current"]) for a in fresh["approvals"]] == [("pending", True)]


async def recommended_from(w: World, cmp: dict[str, Any]) -> dict[str, Any]:
    quote = cmp["result"]["groups"][0]["entries"][0]["quote_id"]
    r = await w.client.post(
        f"{CMP}/{cmp['id']}/recommendation",
        headers=BUYER,
        json={"expected_version": cmp["version"], "quote_id": quote, "rationale": "ok"},
    )
    assert r.status_code == 200, r.text
    return r.json()


async def test_repeated_and_concurrent_submissions_create_exactly_one_request(world: World) -> None:
    await world.make_member("pm@demo.example", PM)
    cmp = await recommended(world)
    results = await asyncio.gather(*(submit(world, cmp) for _ in range(5)))
    assert sorted(r.status_code for r in results) == [200, 200, 200, 200, 201]
    assert len({r.json()["id"] for r in results}) == 1
    again = await submit(world, cmp)
    assert again.status_code == 200
    async with world.sm() as s:
        assert (
            await s.execute(select(func.count()).select_from(ApprovalRequest))
        ).scalar_one() == 1


async def test_idempotency_key_returns_the_original_even_after_completion(world: World) -> None:
    pm = await world.make_member("pm@demo.example", PM)
    cmp = await recommended(world)
    first = await submit(world, cmp, headers={"Idempotency-Key": "abc-1"})
    assert first.status_code == 201
    req = first.json()
    assert (await decide(world, req, 0, pm)).status_code == 200  # approved -> completed
    again = await submit(world, cmp, headers={"Idempotency-Key": "abc-1"})
    assert again.status_code == 200 and again.json()["id"] == req["id"]
    assert again.json()["status"] == "approved"
    other = await world.client.post(
        APR,
        headers={**BUYER, "Idempotency-Key": "abc-1"},
        json={"comparison_id": str(uuid.uuid4()), "expected_version": 1},
    )
    assert other.status_code in (404, 409)


async def test_stale_comparison_version_cannot_be_submitted(world: World) -> None:
    await world.make_member("pm@demo.example", PM)
    cmp = await recommended(world)
    r = await world.client.post(
        APR,
        headers=BUYER,
        json={"comparison_id": cmp["id"], "expected_version": cmp["version"] - 1},
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "COMPARISON_CONFLICT"


# --- decisions ----------------------------------------------------------------------------------


async def test_single_step_approval_completes_audited_and_creates_no_purchase_order(
    world: World,
) -> None:
    pm = await world.make_member("pm@demo.example", PM)
    cmp = await recommended(world)
    req = (await submit(world, cmp)).json()
    r = await decide(world, req, 0, pm, comment="Looks good")
    assert r.status_code == 200, r.text
    done = r.json()
    assert done["status"] == "approved" and done["completed_at"] is not None
    assert done["steps"][0]["status"] == "approved" and done["steps"][0]["approvals"] == 1
    d = done["steps"][0]["decisions"][0]
    assert d["actor_name"] == "pm" and d["comment"] == "Looks good"
    assert d["payload_sha256"] == req["payload_sha256"]
    assert [e["kind"] for e in done["history"]] == ["submitted", "decision", "completed"]
    assert (await decide(world, req, 0, pm)).status_code == 409  # finished
    async with world.sm() as s:
        assert (await s.execute(select(func.count()).select_from(PurchaseOrder))).scalar_one() == 0
        actions = {a.action for a in (await s.execute(select(AuditLog))).scalars()}
        assert {
            "approval.request.submitted",
            "approval.decision.recorded",
            "approval.request.approved",
        } <= actions
        with pytest.raises(DBAPIError):
            await s.execute(text("UPDATE approval_step_decisions SET comment = 'edited'"))
    async with world.sm() as s:
        with pytest.raises(DBAPIError):
            await s.execute(text("DELETE FROM approval_step_decisions"))


async def test_reject_and_request_changes_need_a_comment_and_end_the_request(world: World) -> None:
    pm = await world.make_member("pm@demo.example", PM)
    cmp = await recommended(world)
    req = (await submit(world, cmp)).json()
    for decision in ("rejected", "changes_requested"):
        for comment in (None, "", "   "):
            assert (await decide(world, req, 0, pm, decision, comment)).status_code == 422
    r = await decide(world, req, 0, pm, "changes_requested", "Need a second quote in USD")
    assert r.status_code == 200 and r.json()["status"] == "changes_requested"
    assert r.json()["steps"][0]["status"] == "closed"
    # the buyer revises and resubmits: a NEW request, the old one stays on record
    fresh = (await world.client.get(f"{CMP}/{cmp['id']}", headers=BUYER)).json()
    r = await world.client.put(
        f"{CMP}/{cmp['id']}",
        headers=BUYER,
        json={
            "expected_version": fresh["version"],
            "refresh_revisions": False,
            "criteria": {"price_weight": "80", "lead_time_weight": "20"},
        },
    )
    revised = await recommended_from(world, r.json())
    second = await submit(world, revised)
    assert second.status_code == 201 and second.json()["id"] != req["id"]
    old = await get(world, req["id"], BUYER)
    assert old["status"] == "changes_requested" and len(old["steps"][0]["decisions"]) == 1


async def test_reject_is_final(world: World) -> None:
    pm = await world.make_member("pm@demo.example", PM)
    other_pm = await world.make_member("pm2@demo.example", PM)
    cmp = await recommended(world)
    req = (await submit(world, cmp)).json()
    r = await decide(world, req, 0, pm, "rejected", "Supplier concentration risk")
    assert r.json()["status"] == "rejected"
    assert (await decide(world, req, 0, other_pm)).status_code == 409


# --- who may decide -------------------------------------------------------------------------------


async def test_unauthorized_actors_cannot_decide(world: World) -> None:
    pm = await world.make_member("pm@demo.example", PM)
    fin = await world.make_member("fin@demo.example", FIN)
    cmp = await recommended(world)
    req = (await submit(world, cmp)).json()
    assert (await decide(world, req, 0, VIEWER)).status_code == 403  # no approval.review
    assert (await decide(world, req, 0, BUYER)).status_code == 403
    assert (await decide(world, req, 0, ADMIN)).status_code == 403
    # a reviewer the route does not name cannot even see the request (404, nothing disclosed)...
    assert (await decide(world, req, 0, fin)).status_code == 404
    # ...while someone who can see it (read-all) but is not assigned to the step is refused
    wrong_role = await decide(world, req, 0, MANAGER)
    assert wrong_role.status_code == 403
    assert wrong_role.json()["error"]["code"] == "APPROVAL_NOT_ELIGIBLE"
    # another tenant sees nothing at all
    assert (await decide(world, req, 0, OTHER_ADMIN)).status_code in (403, 404)
    other_pm = await world.make_member("boss2@other.example", PM, org=world.other_org)
    assert (await decide(world, req, 0, other_pm)).status_code == 404
    assert (await world.client.get(f"{APR}/{req['id']}", headers=other_pm)).status_code == 404
    assert (await get(world, req["id"], BUYER))["status"] == "pending"
    assert (await decide(world, req, 0, pm)).status_code == 200


async def test_requester_cannot_approve_their_own_request_when_policy_forbids_it(
    world: World,
) -> None:
    both = await world.make_member("both@demo.example", PM)  # PM can submit AND review
    await world.make_member("pm2@demo.example", PM)
    cmp = await recommended(world, who=both)
    req = (await submit(world, cmp, both)).json()
    r = await decide(world, req, 0, both)
    assert r.status_code == 403 and r.json()["error"]["code"] == "APPROVAL_NOT_ELIGIBLE"
    listing = (await world.client.get(f"{APR}?scope=pending_for_me", headers=both)).json()
    assert listing == []
    # when the route explicitly allows it, the same person may decide
    done = await decide(world, req, 0, hdr("pm2@demo.example"))
    assert done.status_code == 200


async def test_self_approval_can_be_allowed_by_the_route(world: World) -> None:
    both = await world.make_member("both@demo.example", PM)
    assert (await set_route(world, [await step_of(world, PM)], block_self=False)).status_code == 200
    cmp = await recommended(world, who=both)
    req = (await submit(world, cmp, both)).json()
    assert req["block_self_approval"] is False
    assert (await decide(world, req, 0, both)).status_code == 200


async def test_deactivated_reviewer_loses_the_ability_to_decide(world: World) -> None:
    pm = await world.make_member("pm@demo.example", PM)
    await world.make_member("pm2@demo.example", PM)
    cmp = await recommended(world)
    req = (await submit(world, cmp)).json()
    admin_users = (await world.client.get("/api/v1/organization/members", headers=ADMIN)).json()
    uid = next(m["user_id"] for m in admin_users if m["email"] == "pm@demo.example")
    assert (
        await world.client.post(f"/api/v1/organization/members/{uid}/deactivate", headers=ADMIN)
    ).status_code == 200
    assert (await decide(world, req, 0, pm)).status_code == 403


async def test_decision_must_reference_the_exact_payload_reviewed(world: World) -> None:
    pm = await world.make_member("pm@demo.example", PM)
    cmp = await recommended(world)
    req = (await submit(world, cmp)).json()
    r = await decide(world, req, 0, pm, sha="0" * 64)
    assert r.status_code == 409
    bad = await world.client.post(
        f"{APR}/{req['id']}/steps/{req['steps'][0]['id']}/decision",
        headers=pm,
        json={"decision": "approved", "payload_sha256": "nope"},
    )
    assert bad.status_code == 422
    assert (await decide(world, req, 0, pm)).status_code == 200


# --- routes: stages, parallel steps, quorum, departments --------------------------------------------


async def test_sequential_then_parallel_stages(world: World) -> None:
    pm = await world.make_member("pm@demo.example", PM)
    fin = await world.make_member("fin@demo.example", FIN)
    ceo = await world.make_member("ceo@demo.example", CEO)
    ok = await set_route(
        world,
        [await step_of(world, PM, 1), await step_of(world, FIN, 2), await step_of(world, CEO, 2)],
    )
    assert ok.status_code == 200, ok.text
    cmp = await recommended(world)
    req = (await submit(world, cmp)).json()
    assert [s["status"] for s in req["steps"]] == ["active", "waiting", "waiting"]
    early = await decide(world, req, 1, fin)  # stage 2 is not open yet
    assert early.status_code == 409
    after_pm = (await decide(world, req, 0, pm)).json()
    assert after_pm["status"] == "pending"
    assert [s["status"] for s in after_pm["steps"]] == ["approved", "active", "active"]
    mid = (await decide(world, req, 1, fin)).json()
    assert mid["status"] == "pending" and mid["steps"][1]["status"] == "approved"
    final = (await decide(world, req, 2, ceo)).json()
    assert final["status"] == "approved"
    assert (await decide(world, req, 2, ceo)).status_code == 409


async def test_quorum_requires_distinct_approvers(world: World) -> None:
    a = await world.make_member("pm1@demo.example", PM)
    b = await world.make_member("pm2@demo.example", PM)
    await set_route(world, [await step_of(world, PM, 1, required_approvals=2)])
    cmp = await recommended(world)
    req = (await submit(world, cmp)).json()
    first = (await decide(world, req, 0, a)).json()
    assert first["status"] == "pending" and first["steps"][0]["approvals"] == 1
    again = await decide(world, req, 0, a)
    assert again.status_code == 409 and again.json()["error"]["code"] == "DUPLICATE_DECISION"
    assert (await decide(world, req, 0, b)).json()["status"] == "approved"


async def test_route_needing_more_reviewers_than_exist_is_refused_at_submission(
    world: World,
) -> None:
    await world.make_member("pm1@demo.example", PM)
    await set_route(world, [await step_of(world, PM, 1, required_approvals=2)])
    cmp = await recommended(world)
    r = await submit(world, cmp)
    assert r.status_code == 409 and "needs 2" in r.json()["error"]["message"]


async def test_department_restricts_who_can_decide(world: World) -> None:
    ops = await world.make_member("ops@demo.example", FIN)
    fin = await world.make_member("fin@demo.example", FIN)
    for email, dept in (("ops@demo.example", "Operations"), ("fin@demo.example", "finance")):
        uid = next(
            m["user_id"]
            for m in (await world.client.get("/api/v1/organization/members", headers=ADMIN)).json()
            if m["email"] == email
        )
        r = await world.client.put(
            f"/api/v1/organization/members/{uid}", headers=ADMIN, json={"department": dept}
        )
        assert r.status_code == 200
    await set_route(world, [await step_of(world, FIN, 1, department="Finance")])
    cmp = await recommended(world)
    req = (await submit(world, cmp)).json()
    assert (await decide(world, req, 0, ops)).status_code == 404  # right role, wrong department
    wrong = await decide(world, req, 0, MANAGER)  # can see everything, but not assigned
    assert wrong.status_code == 403 and wrong.json()["error"]["code"] == "APPROVAL_NOT_ELIGIBLE"
    assert (await decide(world, req, 0, fin)).status_code == 200  # case-insensitive match


# --- concurrency ------------------------------------------------------------------------------------


async def test_conflicting_concurrent_decisions_resolve_to_exactly_one_outcome(
    world: World,
) -> None:
    a = await world.make_member("pm1@demo.example", PM)
    b = await world.make_member("pm2@demo.example", PM)
    cmp = await recommended(world)
    req = (await submit(world, cmp)).json()
    results = await asyncio.gather(
        decide(world, req, 0, a, "approved"),
        decide(world, req, 0, b, "rejected", "No"),
    )
    assert sorted(r.status_code for r in results) == [200, 409]
    final = await get(world, req["id"], BUYER)
    assert final["status"] in ("approved", "rejected")
    assert sum(len(s["decisions"]) for s in final["steps"]) == 1  # the loser left no trace


async def test_double_click_by_the_same_reviewer_records_one_decision(world: World) -> None:
    pm = await world.make_member("pm1@demo.example", PM)
    await world.make_member("pm2@demo.example", PM)
    await set_route(world, [await step_of(world, PM, 1, required_approvals=2)])
    cmp = await recommended(world)
    req = (await submit(world, cmp)).json()
    results = await asyncio.gather(*(decide(world, req, 0, pm) for _ in range(4)))
    assert sorted(r.status_code for r in results) == [200, 409, 409, 409]
    async with world.sm() as s:
        count = (
            await s.execute(select(func.count()).select_from(ApprovalStepDecision))
        ).scalar_one()
        assert count == 1


# --- editing, superseding, history ------------------------------------------------------------------


async def test_editing_the_comparison_supersedes_the_request_but_keeps_decisions(
    world: World,
) -> None:
    pm = await world.make_member("pm@demo.example", PM)
    fin = await world.make_member("fin@demo.example", FIN)
    await set_route(world, [await step_of(world, PM, 1), await step_of(world, FIN, 2)])
    cmp = await recommended(world)
    req = (await submit(world, cmp)).json()
    assert (await decide(world, req, 0, pm, comment="fine so far")).status_code == 200
    r = await world.client.put(
        f"{CMP}/{cmp['id']}",
        headers=BUYER,
        json={
            "expected_version": cmp["version"],
            "criteria": {"price_weight": "50", "lead_time_weight": "50"},
        },
    )
    assert r.status_code == 200
    old = await get(world, req["id"], BUYER)
    assert old["status"] == "superseded" and old["comparison_is_current"] is False
    assert [s["status"] for s in old["steps"]] == ["approved", "closed"]  # decision kept as-is
    assert old["steps"][0]["decisions"][0]["comment"] == "fine so far"
    assert "superseded" in [e["kind"] for e in old["history"]]
    stale = await decide(world, req, 1, fin)
    assert stale.status_code == 409
    async with world.sm() as s:
        assert (
            await s.execute(select(func.count()).select_from(ApprovalStepDecision))
        ).scalar_one() == 1
    # the (cleared) recommendation must be redone before resubmitting
    fresh = (await world.client.get(f"{CMP}/{cmp['id']}", headers=BUYER)).json()
    assert (await submit(world, fresh)).status_code == 409


async def test_recommending_again_supersedes_a_pending_request(world: World) -> None:
    await world.make_member("pm@demo.example", PM)
    cmp = await recommended(world)
    req = (await submit(world, cmp)).json()
    other = cmp["result"]["groups"][0]["entries"][1]["quote_id"]
    r = await world.client.post(
        f"{CMP}/{cmp['id']}/recommendation",
        headers=BUYER,
        json={
            "expected_version": cmp["version"],
            "quote_id": other,
            "rationale": "changed my mind",
        },
    )
    assert r.status_code == 200
    assert (await get(world, req["id"], BUYER))["status"] == "superseded"
    resubmitted = await submit(world, r.json())
    assert resubmitted.status_code == 201 and resubmitted.json()["id"] != req["id"]


async def test_policy_changes_do_not_alter_a_running_request(world: World) -> None:
    pm = await world.make_member("pm@demo.example", PM)
    await world.make_member("fin@demo.example", FIN)
    cmp = await recommended(world)
    req = (await submit(world, cmp)).json()
    assert [s["name"] for s in req["steps"]] == [PM]
    r = await set_route(world, [await step_of(world, FIN, 1)])
    assert r.status_code == 200
    same = await get(world, req["id"], BUYER)
    assert [s["name"] for s in same["steps"]] == [PM]
    assert (await decide(world, req, 0, pm)).json()["status"] == "approved"


# --- visibility --------------------------------------------------------------------------------------


async def test_listing_and_visibility_scopes(world: World) -> None:
    pm = await world.make_member("pm@demo.example", PM)
    cmp = await recommended(world)
    req = (await submit(world, cmp)).json()
    mine = (await world.client.get(f"{APR}?scope=requested_by_me", headers=BUYER)).json()
    assert [i["id"] for i in mine] == [req["id"]] and mine[0]["supplier_name"] == "Acme Fasteners"
    todo = (await world.client.get(f"{APR}?scope=pending_for_me", headers=pm)).json()
    assert [i["id"] for i in todo] == [req["id"]] and todo[0]["can_act"] is True
    assert (await world.client.get(f"{APR}?scope=pending_for_me", headers=BUYER)).json() == []
    # an unrelated member sees neither the list entry nor the detail
    assert (await world.client.get(APR, headers=VIEWER)).json() == []
    assert (await world.client.get(f"{APR}/{req['id']}", headers=VIEWER)).status_code == 404
    assert (await world.client.get(f"{APR}?scope=all", headers=VIEWER)).status_code == 403
    # read-all holders (auditor-type access) can see everything
    auditor = await world.make_member("aud@demo.example", "Auditor / Read-only")
    assert [
        i["id"] for i in (await world.client.get(f"{APR}?scope=all", headers=auditor)).json()
    ] == [req["id"]]
    detail = await world.client.get(f"{APR}/{req['id']}", headers=auditor)
    assert detail.status_code == 200 and all(
        s["can_decide"] is False for s in detail.json()["steps"]
    )
    assert (await world.client.get(f"{APR}?scope=bogus", headers=pm)).status_code == 422


# --- policy administration ----------------------------------------------------------------------------


async def test_policy_validation_permissions_and_concurrency(world: World) -> None:
    default = (await world.client.get(f"{APR}/policy", headers=MANAGER)).json()
    assert default["configured"] is False and default["steps"][0]["role_name"] == PM
    assert (await world.client.get(f"{APR}/policy", headers=BUYER)).status_code == 403
    pm_step = await step_of(world, PM)
    assert (
        await world.client.put(f"{APR}/policy", headers=BUYER, json={"steps": [pm_step]})
    ).status_code == 403
    buyer_role = await step_of(world, "Buyer / Purchaser")  # cannot review: would be a dead step
    assert (await set_route(world, [buyer_role])).status_code == 422
    unknown = {**pm_step, "role_id": str(uuid.uuid4())}
    assert (await set_route(world, [unknown])).status_code == 404
    gap = await step_of(world, FIN, 3)
    assert (await set_route(world, [pm_step, gap])).status_code == 422
    first = await set_route(world, [pm_step])
    assert first.status_code == 200 and first.json()["version"] == 1
    again_new = await set_route(world, [pm_step])  # no expected_version once one exists
    assert again_new.status_code == 409
    second = await set_route(world, [pm_step, await step_of(world, FIN, 2)], version=1)
    assert second.json()["version"] == 2 and len(second.json()["steps"]) == 2
    stale = await set_route(world, [pm_step], version=1)
    assert stale.status_code == 409
    # another tenant's role ids are unusable
    other_roles = (
        await world.client.get("/api/v1/organization/roles", headers=OTHER_ADMIN)
    ).json()["roles"]
    foreign = {**pm_step, "role_id": other_roles[0]["id"]}
    assert (await set_route(world, [foreign])).status_code == 404
    assert any(a.action == "approval.policy.updated" for a in await audit(world))


async def audit(w: World) -> list[AuditLog]:
    async with w.sm() as s:
        return list((await s.execute(select(AuditLog))).scalars())
