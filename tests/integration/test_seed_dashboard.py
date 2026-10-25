import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from procurement.api.app import create_app
from procurement.core.config import Settings
from procurement.models import (
    HistoricalQuote,
    Inquiry,
    InquiryApproval,
    Organization,
    Permission,
    Product,
    Role,
    Supplier,
    User,
    UserRoleAssignment,
)
from procurement.models.enums import InquiryStatus
from procurement.seed.run import seed

MANAGER = "maria.keller@demo.example"
VIEWER = "lena.novak@demo.example"


def settings_for(url: str, **kw: object) -> Settings:
    return Settings(database_url=url, _env_file=None, **kw)  # type: ignore[arg-type,call-arg]


@pytest.fixture
async def seeded(sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    async with sessionmaker() as session, session.begin():
        assert await seed(session) is True


@pytest.fixture
async def client(
    database_url: str, engine: AsyncEngine, seeded: None
) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(settings_for(database_url), engine=engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        yield c


async def count(sm: async_sessionmaker[AsyncSession], model: type) -> int:
    async with sm() as s:
        return int((await s.execute(select(func.count()).select_from(model))).scalar_one())


async def test_seed_meets_demo_requirements_and_is_idempotent(
    sessionmaker: async_sessionmaker[AsyncSession], seeded: None
) -> None:
    assert await count(sessionmaker, Product) >= 12
    assert await count(sessionmaker, Supplier) >= 6
    assert await count(sessionmaker, HistoricalQuote) >= 10
    async with sessionmaker() as s:
        statuses = set((await s.execute(select(Inquiry.review_status))).scalars())
        assert {"pending_review", "approved", "rejected"} <= {x.value for x in statuses}
        assert (
            await s.execute(select(func.count()).where(Product.is_demo.is_(False)))
        ).scalar_one() == 0
    before = [await count(sessionmaker, m) for m in (Product, Supplier, Inquiry, User, Permission)]
    async with sessionmaker() as session, session.begin():
        assert await seed(session) is False
    after = [await count(sessionmaker, m) for m in (Product, Supplier, Inquiry, User, Permission)]
    assert before == after


async def test_approvals_are_immutable(
    sessionmaker: async_sessionmaker[AsyncSession], seeded: None
) -> None:
    async with sessionmaker() as s:
        with pytest.raises(DBAPIError):
            await s.execute(text("UPDATE inquiry_approvals SET rationale = 'edited'"))
    async with sessionmaker() as s:
        with pytest.raises(DBAPIError):
            await s.execute(text("DELETE FROM inquiry_approvals"))
    assert await count(sessionmaker, InquiryApproval) == 2


async def test_dashboard_reports_seeded_numbers(client: httpx.AsyncClient) -> None:
    r = await client.get("/api/v1/dashboard", headers={"X-Dev-User": MANAGER})
    assert r.status_code == 200
    body = r.json()
    assert body["is_demo_environment"] is True
    assert body["total_requests"] == 6
    assert body["pending_approvals"] == 2
    assert body["awaiting_review"] == 3  # 2 pending + 1 clarification requested
    assert body["supplier_candidates"] == 2
    assert body["recent_activity"] and len(body["recent_activity"]) <= 10
    spreads = body["price_spreads"]
    assert spreads and all(s["supplier_count"] >= 2 for s in spreads)
    # EUR-only comparison for the hex bolt must not be polluted by the USD quote.
    bolt = next(
        s for s in spreads if s["product_name"].startswith("Hex bolt") and s["currency"] == "USD"
    )
    assert bolt["supplier_count"] == 2


async def test_requires_authentication(client: httpx.AsyncClient) -> None:
    assert (await client.get("/api/v1/dashboard")).status_code == 401
    r = await client.get("/api/v1/dashboard", headers={"X-Dev-User": "nobody@demo.example"})
    assert r.status_code == 401 and r.json()["error"]["code"] == "UNAUTHENTICATED"


async def test_user_without_membership_or_permission_is_forbidden(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    async with sessionmaker() as s, s.begin():
        s.add(User(email="drifter@demo.example", display_name="Drifter"))
        org_id = (await s.execute(select(Organization.id))).scalar_one()
        role = Role(organization_id=org_id, name="no_permissions")
        s.add(role)
        s.add(User(email="empty-role@demo.example", display_name="Empty"))
        await s.flush()
        empty = (
            await s.execute(select(User.id).where(User.email == "empty-role@demo.example"))
        ).scalar_one()
        s.add(UserRoleAssignment(organization_id=org_id, user_id=empty, role_id=role.id))
    for email in ("drifter@demo.example", "empty-role@demo.example"):
        r = await client.get("/api/v1/dashboard", headers={"X-Dev-User": email})
        assert r.status_code == 403 and r.json()["error"]["code"] == "FORBIDDEN"


async def test_organization_is_derived_server_side_and_tenants_are_isolated(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    async with sessionmaker() as s, s.begin():
        other = Organization(name="Other Co", slug="other-co")
        s.add(other)
        await s.flush()
        s.add(Inquiry(organization_id=other.id, reference="X-1", status=InquiryStatus.OPEN))
        perm = (
            await s.execute(select(Permission).where(Permission.code == "catalog.read"))
        ).scalar_one()
        role = Role(organization_id=other.id, name="reader")
        user = User(email="outsider@other.example", display_name="Outsider")
        s.add_all([role, user])
        await s.flush()
        await s.execute(
            text("INSERT INTO role_permissions (role_id, permission_id) VALUES (:r, :p)"),
            {"r": role.id, "p": perm.id},
        )
        s.add(UserRoleAssignment(organization_id=other.id, user_id=user.id, role_id=role.id))
    r = await client.get(
        "/api/v1/dashboard",
        headers={"X-Dev-User": "outsider@other.example"},
        params={"organization_id": str(uuid.uuid4())},  # ignored: never trusted
    )
    body = r.json()
    assert r.status_code == 200
    assert body["total_requests"] == 1 and body["products"] == 0
    assert body["is_demo_environment"] is False
    me = (await client.get("/api/v1/me", headers={"X-Dev-User": MANAGER})).json()
    assert me["organization_name"].endswith("(DEMO)") and "inquiry.approve" in me["permissions"]
    viewer = (await client.get("/api/v1/me", headers={"X-Dev-User": VIEWER})).json()
    assert "inquiry.approve" not in viewer["permissions"]


async def test_dev_auth_can_be_disabled_and_is_refused_in_production(
    database_url: str, engine: AsyncEngine, seeded: None
) -> None:
    app = create_app(settings_for(database_url, dev_auth_enabled=False), engine=engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        assert (await c.get("/api/v1/dev/users")).status_code == 404
        assert (
            await c.get("/api/v1/dashboard", headers={"X-Dev-User": MANAGER})
        ).status_code == 401
    with pytest.raises(ValueError, match="DEV_AUTH_ENABLED"):
        settings_for(database_url, app_env="production")
