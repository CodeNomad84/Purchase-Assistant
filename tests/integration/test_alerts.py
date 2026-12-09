# ruff: noqa: F811  (the `world` fixture is imported and used by name)
"""The follow-up board against a real PostgreSQL: determinism, scoping and exact decimals.

Every case injects ``today``, so the same stored rows always produce the same severities: the board
never reads the wall clock in a test and never predicts a date that was not stored.
"""

import hashlib
import uuid
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select, text

from procurement.api.deps import Principal
from procurement.core.clock import utcnow
from procurement.models import (
    ApprovalRequest,
    Comparison,
    Customer,
    CustomerQuote,
    CustomerQuoteRevision,
    Inquiry,
    LineItem,
    OrganizationMembership,
    Role,
    SalesRequest,
    User,
    UserRoleAssignment,
)
from procurement.models.enums import (
    CustomerQuoteStatus,
    InquiryReviewStatus,
    InquiryStatus,
    SalesRequestStatus,
)
from procurement.services.alerts.service import AlertService
from tests.integration.workflow_support import World, hdr, world  # noqa: F401 - fixture

ALERTS = "/api/v1/alerts"
TODAY = utcnow().date()  # the "stored date" origin for the fixtures below
MANAGER = "maria.keller@demo.example"  # category manager: every operational permission
VIEWER = "lena.novak@demo.example"  # read-only: no approval and no sales-write permission


async def principal_for(w: World, email: str) -> Principal:
    """The same principal the API would build for this user (org and permissions from the server)."""
    me = (await w.client.get("/api/v1/me", headers=hdr(email))).json()
    return Principal(
        user_id=uuid.UUID(me["user_id"]),
        email=me["email"],
        display_name=me["display_name"],
        organization_id=uuid.UUID(me["organization_id"]),
        organization_name=me["organization_name"],
        roles=frozenset(me["roles"]),
        permissions=frozenset(me["permissions"]),
        auth_mode=me["auth_mode"],
    )


async def new_inquiry(
    w: World,
    reference: str,
    *,
    needed_by: date | None,
    org: uuid.UUID | None = None,
    review_status: InquiryReviewStatus = InquiryReviewStatus.NOT_READY,
) -> uuid.UUID:
    async with w.sm() as s, s.begin():
        inquiry = Inquiry(
            organization_id=org or w.org,
            reference=reference,
            title=reference,
            status=InquiryStatus.OPEN,
            review_status=review_status,
        )
        s.add(inquiry)
        await s.flush()
        s.add(
            LineItem(
                organization_id=org or w.org,
                inquiry_id=inquiry.id,
                line_number=1,
                description="Hex bolt M10",
                quantity=Decimal("100"),
                unit="pcs",
                needed_by=needed_by,
            )
        )
        return inquiry.id


async def new_private_sales_quote(
    w: World, *, reference: str, valid_until: date, is_private: bool, owner: uuid.UUID | None
) -> uuid.UUID:
    async with w.sm() as s, s.begin():
        customer = Customer(
            organization_id=w.org, name=f"Customer {reference}", normalized_name=reference.lower()
        )
        s.add(customer)
        await s.flush()
        request = SalesRequest(
            organization_id=w.org,
            customer_id=customer.id,
            reference=f"SR-{reference}",
            title=reference,
            status=SalesRequestStatus.SENT,
            is_private=is_private,
            created_by_user_id=owner,
        )
        s.add(request)
        await s.flush()
        quote = CustomerQuote(
            organization_id=w.org,
            sales_request_id=request.id,
            status=CustomerQuoteStatus.SENT,
            reference=reference,
            created_by_user_id=owner,
        )
        s.add(quote)
        await s.flush()
        s.add(
            CustomerQuoteRevision(
                organization_id=w.org,
                customer_quote_id=quote.id,
                revision_number=1,
                currency="EUR",
                total_amount=Decimal("2500.1250"),
                valid_until=valid_until,
            )
        )
        return quote.id


async def collect(w: World, principal: Principal, *, within_days: int = 7, today: date = TODAY):
    async with w.sm() as s:
        return await AlertService(s, principal, today=today).collect(within_days=within_days)


async def new_aging_approval(w: World, *, reference: str, age_days: int) -> uuid.UUID:
    """A pending approval stored ``age_days`` ago, so its age is the only variable under test."""
    created = utcnow() - timedelta(days=age_days)
    async with w.sm() as s, s.begin():
        inquiry_id = (
            await s.execute(
                select(Inquiry.id).where(
                    Inquiry.organization_id == w.org, Inquiry.reference == reference
                )
            )
        ).scalar_one()
        buyer = (
            await s.execute(select(User.id).where(User.email == "omar.haddad@demo.example"))
        ).scalar_one()
        comparison = Comparison(
            organization_id=w.org,
            inquiry_id=inquiry_id,
            title=reference,
            price_weight=Decimal("60.00"),
            lead_time_weight=Decimal("40.00"),
            created_by_user_id=buyer,
        )
        s.add(comparison)
        await s.flush()
        approval = ApprovalRequest(
            organization_id=w.org,
            comparison_id=comparison.id,
            comparison_version=comparison.version,
            payload={"reference": reference},
            payload_sha256=hashlib.sha256(b"{}").hexdigest(),
            policy_version=1,
            block_self_approval=True,
            requested_by_user_id=buyer,
            created_at=created,
        )
        s.add(approval)
        await s.flush()
        return approval.id


async def make_roleless_member(w: World, email: str) -> dict[str, str]:
    """A member of the demo organization holding no permission at all."""
    async with w.sm() as s, s.begin():
        s.add(Role(organization_id=w.org, name="alerts_none"))
        user = User(email=email, display_name=email.split("@")[0])
        s.add(user)
        await s.flush()
        role_id = (
            await s.execute(
                select(Role.id).where(Role.organization_id == w.org, Role.name == "alerts_none")
            )
        ).scalar_one()
        s.add(OrganizationMembership(organization_id=w.org, user_id=user.id))
        s.add(UserRoleAssignment(organization_id=w.org, user_id=user.id, role_id=role_id))
    return hdr(email)


async def test_a_due_date_comes_from_the_stored_row_and_nowhere_else(world: World) -> None:
    mgr = await principal_for(world, MANAGER)
    due = await new_inquiry(world, "RFQ-DUE-SOON", needed_by=TODAY + timedelta(days=1))
    await new_inquiry(world, "RFQ-OVERDUE", needed_by=TODAY - timedelta(days=2))
    await new_inquiry(world, "RFQ-FAR-AWAY", needed_by=TODAY + timedelta(days=30))
    await new_inquiry(world, "RFQ-NO-DATE", needed_by=None)

    out = await collect(world, mgr)
    by_reference = {item.reference: item for item in out.items}

    soon = by_reference["RFQ-DUE-SOON"]
    assert soon.kind == "rfq_no_quotes"  # a stored date with no quotation yet
    assert soon.severity == "warning" and soon.days_remaining == 1
    assert soon.href == f"/rfqs/{due}" and soon.due_on == TODAY + timedelta(days=1)
    assert soon.message.endswith("(due in 1 day).")

    late = by_reference["RFQ-OVERDUE"]
    assert late.severity == "critical" and late.days_remaining == -2
    assert "(overdue by 2 days)" in late.message

    # Outside the window, or with no stored date at all: no alert. Nothing is inferred.
    assert "RFQ-FAR-AWAY" not in by_reference
    assert "RFQ-NO-DATE" not in by_reference
    assert out.counts.critical == 1 and out.counts.warning == 1 and out.counts.info == 0
    rank = {"critical": 0, "warning": 1, "info": 2}
    assert [rank[i.severity] for i in out.items] == sorted(rank[i.severity] for i in out.items)


async def test_an_expiring_quotation_keeps_its_stored_amount_exactly(world: World) -> None:
    mgr = await principal_for(world, MANAGER)
    inquiry_id = await new_inquiry(world, "RFQ-QUOTED", needed_by=None)
    await world.add_quote(
        inquiry_id, "Acme Fasteners", "1234.5678", valid_until=TODAY + timedelta(days=2)
    )
    expired = await world.new_inquiry("RFQ-EXPIRED")
    await world.add_quote(expired, "Beta Metals", "0.1000", valid_until=TODAY - timedelta(days=1))

    out = await collect(world, mgr)
    quotes = {item.kind: item for item in out.items if item.entity_type == "quote"}
    expiring = quotes["supplier_quote_expiring"]
    assert expiring.amount == Decimal("1234.5678")  # not a float, not rounded
    assert "EUR 1234.5678" in expiring.message
    assert expiring.currency == "EUR" and expiring.counterparty == "Acme Fasteners"
    assert expiring.severity == "warning" and expiring.days_remaining == 2

    gone = quotes["supplier_quote_expired"]
    assert gone.severity == "critical" and gone.days_remaining == -1
    assert "expired on" in gone.message and "EUR 0.1000" in gone.message


async def test_a_private_sales_request_is_seen_only_by_its_creator_and_the_executive(
    world: World,
) -> None:
    await world.make_member("alerts.owner@demo.example", "buyer")
    await world.make_member("alerts.peer@demo.example", "buyer")
    await world.make_member("alerts.boss@demo.example", "category_manager")  # confidential.read_all
    owner_id = (await principal_for(world, "alerts.owner@demo.example")).user_id
    valid_until = TODAY + timedelta(days=3)

    await new_private_sales_quote(
        world, reference="CQ-PRIVATE-1", valid_until=valid_until, is_private=True, owner=owner_id
    )
    await new_private_sales_quote(
        world, reference="CQ-OPEN-1", valid_until=valid_until, is_private=False, owner=owner_id
    )

    async def seen(email: str) -> set[str]:
        out = await collect(world, await principal_for(world, email))
        return {item.reference for item in out.items}

    owner = await seen("alerts.owner@demo.example")
    peer = await seen("alerts.peer@demo.example")
    boss = await seen("alerts.boss@demo.example")

    # The row exists for everyone in the tenant; the confidential one is filtered per caller.
    assert {"CQ-PRIVATE-1", "CQ-OPEN-1"} <= owner
    assert "CQ-PRIVATE-1" not in peer and "CQ-OPEN-1" in peer
    assert {"CQ-PRIVATE-1", "CQ-OPEN-1"} <= boss


async def test_another_tenant_never_appears(world: World) -> None:
    mgr = await principal_for(world, MANAGER)
    foreign = await new_inquiry(
        world, "OTHER-RFQ-DUE", needed_by=TODAY + timedelta(days=1), org=world.other_org
    )
    out = await collect(world, mgr)
    assert "OTHER-RFQ-DUE" not in {item.reference for item in out.items}
    assert foreign not in {item.entity_id for item in out.items}
    # Every remaining row is this tenant's: the seeded request plus nothing foreign.
    assert all(not item.reference.startswith("OTHER-") for item in out.items)


async def test_approval_ageing_needs_the_approval_permission(world: World) -> None:
    await new_aging_approval(world, reference="RFQ-100", age_days=10)
    mgr = await principal_for(world, MANAGER)
    viewer = await principal_for(world, VIEWER)

    aging = [item for item in (await collect(world, mgr)).items if item.kind == "approval_aging"]
    assert len(aging) == 1
    assert aging[0].severity == "critical" and aging[0].age_days == 10
    assert aging[0].due_on is None and aging[0].href == "/review"

    # The same board, one caller later: no approval section without an approval permission.
    assert "approval.review" in mgr.permissions and "approval.review" not in viewer.permissions
    viewer_items = (await collect(world, viewer)).items
    assert not [item for item in viewer_items if item.kind == "approval_aging"]
    # ...but the sections they do hold a read permission for still answer.
    assert {"inquiry.read", "quote.read", "customer_quote.read"} <= viewer.permissions


async def test_http_endpoint_is_scoped_validated_and_permission_gated(world: World) -> None:
    assert (await world.client.get(ALERTS)).status_code == 401

    r = await world.client.get(ALERTS, headers=hdr(MANAGER))
    assert r.status_code == 200
    body = r.json()
    assert body["within_days"] == 7 and body["total"] == len(body["items"])
    assert set(body["counts"]) == {"critical", "warning", "info"}

    assert (
        await world.client.get(ALERTS, headers=hdr(MANAGER), params={"within_days": 0})
    ).status_code == 422
    assert (
        await world.client.get(ALERTS, headers=hdr(MANAGER), params={"within_days": 61})
    ).status_code == 422

    await make_roleless_member(world, "alerts.nobody@demo.example")
    denied = await world.client.get(ALERTS, headers=hdr("alerts.nobody@demo.example"))
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "FORBIDDEN"


async def test_the_board_reads_and_never_writes(world: World) -> None:
    mgr = await principal_for(world, MANAGER)
    await new_inquiry(world, "RFQ-STABLE", needed_by=TODAY)
    first = await collect(world, mgr)
    async with world.sm() as s:
        before = (await s.execute(text("SELECT count(*) FROM audit_logs"))).scalar_one()
    second = await collect(world, mgr)
    async with world.sm() as s:
        after = (await s.execute(text("SELECT count(*) FROM audit_logs"))).scalar_one()
    assert [(i.id, i.severity) for i in first.items] == [(i.id, i.severity) for i in second.items]
    assert before == after  # computing the board stores nothing and audits nothing
