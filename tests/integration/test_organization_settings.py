import asyncio
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from procurement.api.app import create_app
from procurement.api.organization import require_capability
from procurement.core.config import Settings
from procurement.models import (
    AuditLog,
    Organization,
    Permission,
    Role,
    RolePermission,
    User,
    UserRoleAssignment,
)
from procurement.schemas.organization_settings import (
    Capability,
    OperatingProfile,
    default_settings_document,
    dual_profile_preset,
    preset_for,
)
from procurement.seed.run import seed

MANAGER = {"X-Dev-User": "maria.keller@demo.example"}  # category_manager: organization.configure
BUYER = {"X-Dev-User": "omar.haddad@demo.example"}
VIEWER = {"X-Dev-User": "lena.novak@demo.example"}
OTHER = {"X-Dev-User": "admin@other.example"}
URL = "/api/v1/organization/settings"


def body(version: int, **override: Any) -> dict[str, Any]:
    return {"expected_version": version, "settings": {**default_settings_document(), **override}}


@pytest.fixture
async def app_and_client(
    database_url: str,
    engine: AsyncEngine,
    sessionmaker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> AsyncIterator[tuple[Any, httpx.AsyncClient]]:
    async with sessionmaker() as session, session.begin():
        await seed(session)
        other = Organization(name="Other Corp", slug="other-corp")
        session.add(other)
        await session.flush()
        role = Role(organization_id=other.id, name="category_manager")
        user = User(email="admin@other.example", display_name="Other Admin")
        session.add_all([role, user])
        await session.flush()
        perm = (
            await session.execute(
                select(Permission).where(Permission.code == "organization.configure")
            )
        ).scalar_one()
        session.add(RolePermission(role_id=role.id, permission_id=perm.id))
        session.add(UserRoleAssignment(organization_id=other.id, user_id=user.id, role_id=role.id))
    settings = Settings(database_url=database_url, _env_file=None, storage_dir=str(tmp_path / "u"))
    app = create_app(settings, engine=engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        yield app, c


@pytest.fixture
def client(app_and_client: tuple[Any, httpx.AsyncClient]) -> httpx.AsyncClient:
    return app_and_client[1]


async def audit_rows(sm: async_sessionmaker[AsyncSession]) -> list[AuditLog]:
    async with sm() as s:
        return list(
            (
                await s.execute(
                    select(AuditLog)
                    .where(AuditLog.action == "organization.settings.updated")
                    .order_by(AuditLog.created_at)
                )
            ).scalars()
        )


# ------------------------------------------------------------------ defaults and reads
async def test_existing_and_new_organizations_default_to_international(
    client: httpx.AsyncClient,
) -> None:
    r = await client.get(URL, headers=MANAGER)
    assert r.status_code == 200
    out = r.json()
    assert out["settings"] == default_settings_document() and out["version"] == 1
    assert out["direction"] == "ltr"
    assert (await client.get(URL, headers=OTHER)).json()["settings"] == default_settings_document()


async def test_every_member_may_read_but_unauthenticated_may_not(client: httpx.AsyncClient) -> None:
    for who in (MANAGER, BUYER, VIEWER):
        assert (await client.get(URL, headers=who)).status_code == 200
    assert (await client.get(URL)).status_code == 401


async def test_presets_endpoint_matches_the_documented_profiles(client: httpx.AsyncClient) -> None:
    presets = (await client.get(URL + "/presets", headers=VIEWER)).json()["presets"]
    assert set(presets) == {"international", "iran", "iran_retail", "custom"}
    assert presets["iran"] == preset_for(OperatingProfile.IRAN).model_dump(mode="json")
    assert presets["iran_retail"]["price_denomination"] == "toman"
    assert presets["international"]["default_currency"] == "USD"


# ------------------------------------------------------------------ updates
async def test_iran_profile_and_custom_settings_can_be_saved(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    iran = preset_for(OperatingProfile.IRAN).model_dump(mode="json")
    r = await client.put(URL, json={"expected_version": 1, "settings": iran}, headers=MANAGER)
    assert r.status_code == 200
    out = r.json()
    assert out["version"] == 2 and out["direction"] == "rtl" and out["settings"] == iran
    custom = {
        **iran,
        "operating_profile": "custom",
        "language": "en",
        "default_currency": "EUR",
        "business_capabilities": {"sales_enabled": False, "procurement_enabled": True},
    }
    r = await client.put(URL, json={"expected_version": 2, "settings": custom}, headers=MANAGER)
    assert r.status_code == 200 and r.json()["direction"] == "ltr"
    assert (await client.get(URL, headers=MANAGER)).json()["settings"] == custom
    # Other organizations are untouched.
    assert (await client.get(URL, headers=OTHER)).json()["settings"] == default_settings_document()


async def test_two_business_profiles_can_run_together_and_bad_pairings_are_refused(
    client: httpx.AsyncClient,
) -> None:
    dual = dual_profile_preset().model_dump(mode="json")
    r = await client.put(URL, json={"expected_version": 1, "settings": dual}, headers=MANAGER)
    assert r.status_code == 200, r.text
    out = r.json()["settings"]
    assert (out["operating_profile"], out["second_profile"]) == ("custom", "iran_retail")
    assert out["price_denomination"] == "toman"
    # The stored document round-trips unchanged: Toman is display only, no amount is converted.
    assert (await client.get(URL, headers=MANAGER)).json()["settings"] == dual

    duplicated = {**dual, "operating_profile": "iran_retail"}
    r = await client.put(URL, json={"expected_version": 2, "settings": duplicated}, headers=MANAGER)
    assert r.status_code == 422, r.text

    toman_abroad = {
        **dual,
        "operating_profile": "international",
        "second_profile": None,
        "price_denomination": "toman",
    }
    r = await client.put(
        URL, json={"expected_version": 2, "settings": toman_abroad}, headers=MANAGER
    )
    assert r.status_code == 422, r.text
    # Nothing was written by either rejected attempt.
    assert (await client.get(URL, headers=MANAGER)).json()["version"] == 2


async def test_changing_profile_does_not_rewrite_quote_currencies(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    from procurement.models import HistoricalQuote

    async with sessionmaker() as s:
        before = sorted(
            (await s.execute(select(HistoricalQuote.id, HistoricalQuote.currency))).all()
        )
    iran = preset_for(OperatingProfile.IRAN).model_dump(mode="json")
    assert (
        await client.put(URL, json={"expected_version": 1, "settings": iran}, headers=MANAGER)
    ).status_code == 200
    async with sessionmaker() as s:
        after = sorted(
            (await s.execute(select(HistoricalQuote.id, HistoricalQuote.currency))).all()
        )
    assert before == after and {c for _, c in after} >= {"EUR", "USD", "GBP"}


async def test_identical_resubmission_is_a_noop_without_version_bump_or_audit(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    r = await client.put(URL, json=body(1), headers=MANAGER)
    assert r.status_code == 200 and r.json()["version"] == 1
    assert await audit_rows(sessionmaker) == []


@pytest.mark.parametrize(
    "override",
    [
        {"time_zone": "Mars/Base"},
        {"default_currency": "usd"},
        {"default_currency": "IRT"},
        {"language": "de"},
        {"region": "USA"},
        {"business_capabilities": {"sales_enabled": False, "procurement_enabled": False}},
        {"business_capabilities": {"sales_enabled": "yes", "procurement_enabled": True}},
        {"direction": "rtl"},
        {"organization_id": str(uuid.uuid4())},
        {"schema_version": 2},
    ],
)
async def test_invalid_settings_are_rejected_and_nothing_changes(
    client: httpx.AsyncClient,
    sessionmaker: async_sessionmaker[AsyncSession],
    override: dict[str, Any],
) -> None:
    r = await client.put(URL, json=body(1, **override), headers=MANAGER)
    assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_FAILED"
    assert (await client.get(URL, headers=MANAGER)).json()["version"] == 1
    assert await audit_rows(sessionmaker) == []


async def test_client_supplied_organization_id_is_never_accepted(
    client: httpx.AsyncClient,
) -> None:
    payload = body(1, default_currency="EUR")
    payload["organization_id"] = str(uuid.uuid4())
    assert (await client.put(URL, json=payload, headers=MANAGER)).status_code == 422
    payload.pop("organization_id")
    payload["settings"]["organization_id"] = str(uuid.uuid4())
    assert (await client.put(URL, json=payload, headers=MANAGER)).status_code == 422


# ------------------------------------------------------------------ authorization / tenancy
async def test_updates_require_the_configure_permission(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    for who in (BUYER, VIEWER):
        r = await client.put(URL, json=body(1, default_currency="EUR"), headers=who)
        assert r.status_code == 403 and r.json()["error"]["code"] == "FORBIDDEN"
    assert (await client.put(URL, json=body(1, default_currency="EUR"))).status_code == 401
    assert (await client.get(URL, headers=MANAGER)).json()["settings"]["default_currency"] == "USD"
    assert await audit_rows(sessionmaker) == []


async def test_tenant_isolation_of_settings_updates_and_versions(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    assert (
        await client.put(URL, json=body(1, default_currency="EUR"), headers=OTHER)
    ).status_code == 200
    mine = (await client.get(URL, headers=MANAGER)).json()
    assert mine["settings"]["default_currency"] == "USD" and mine["version"] == 1
    theirs = (await client.get(URL, headers=OTHER)).json()
    assert theirs["settings"]["default_currency"] == "EUR" and theirs["version"] == 2
    rows = await audit_rows(sessionmaker)
    async with sessionmaker() as s:
        other_id = (
            await s.execute(select(Organization.id).where(Organization.slug == "other-corp"))
        ).scalar_one()
    assert [r.organization_id for r in rows] == [other_id]


# ------------------------------------------------------------------ audit
async def test_changes_are_audited_with_actor_and_field_level_diff(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    caps = {"sales_enabled": False, "procurement_enabled": True}
    r = await client.put(
        URL,
        json=body(1, default_currency="EUR", language="fa", business_capabilities=caps),
        headers=MANAGER,
    )
    assert r.status_code == 200
    [row] = await audit_rows(sessionmaker)
    async with sessionmaker() as s:
        maria = (
            await s.execute(select(User.id).where(User.email == MANAGER["X-Dev-User"]))
        ).scalar_one()
    assert row.actor_user_id == maria and row.entity_type == "organization"
    assert row.details["from_version"] == 1 and row.details["to_version"] == 2
    assert row.details["changes"] == {
        "default_currency": {"from": "USD", "to": "EUR"},
        "language": {"from": "en", "to": "fa"},
        "business_capabilities.sales_enabled": {"from": True, "to": False},
    }


# ------------------------------------------------------------------ concurrency
async def test_stale_version_is_rejected_with_409(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    assert (
        await client.put(URL, json=body(1, default_currency="EUR"), headers=MANAGER)
    ).status_code == 200
    r = await client.put(URL, json=body(1, default_currency="GBP"), headers=MANAGER)
    assert r.status_code == 409 and r.json()["error"]["code"] == "SETTINGS_CONFLICT"
    assert (await client.get(URL, headers=MANAGER)).json()["settings"]["default_currency"] == "EUR"
    assert len(await audit_rows(sessionmaker)) == 1


async def test_concurrent_updates_exactly_one_wins(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    currencies = ["EUR", "GBP", "CHF", "JPY", "CAD", "AUD"]
    results = await asyncio.gather(
        *(client.put(URL, json=body(1, default_currency=c), headers=MANAGER) for c in currencies)
    )
    codes = sorted(r.status_code for r in results)
    assert codes == [200] + [409] * (len(currencies) - 1)
    winner = next(r for r in results if r.status_code == 200).json()
    assert winner["version"] == 2
    final = (await client.get(URL, headers=MANAGER)).json()
    assert final["version"] == 2 and final["settings"] == winner["settings"]
    assert len(await audit_rows(sessionmaker)) == 1


# ------------------------------------------------------------------ capabilities
async def test_capability_dependency_for_future_modules(
    app_and_client: tuple[Any, httpx.AsyncClient],
) -> None:
    app, client = app_and_client

    @app.get("/_probe/procurement", dependencies=[require_capability(Capability.PROCUREMENT)])
    async def probe_procurement() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/_probe/sales", dependencies=[require_capability(Capability.SALES)])
    async def probe_sales() -> dict[str, bool]:
        return {"ok": True}

    assert (await client.get("/_probe/sales", headers=MANAGER)).status_code == 200
    caps = {"sales_enabled": False, "procurement_enabled": True}
    assert (
        await client.put(URL, json=body(1, business_capabilities=caps), headers=MANAGER)
    ).status_code == 200
    r = await client.get("/_probe/sales", headers=MANAGER)
    assert r.status_code == 403 and r.json()["error"]["code"] == "CAPABILITY_DISABLED"
    assert (await client.get("/_probe/procurement", headers=MANAGER)).status_code == 200
    assert (await client.get("/_probe/sales", headers=OTHER)).status_code == 200  # per tenant


async def test_existing_workflows_keep_working_with_a_capability_disabled(
    client: httpx.AsyncClient,
) -> None:
    caps = {"sales_enabled": True, "procurement_enabled": False}
    assert (
        await client.put(URL, json=body(1, business_capabilities=caps), headers=MANAGER)
    ).status_code == 200
    for path in ("/api/v1/products", "/api/v1/dashboard", "/api/v1/imports", "/api/v1/searches"):
        assert (await client.get(path, headers=MANAGER)).status_code in (200, 405), path


async def test_corrupt_stored_settings_are_never_served(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    async with sessionmaker() as s, s.begin():
        org = (
            await s.execute(select(Organization).where(Organization.slug == "demo-northwind"))
        ).scalar_one()
        org.settings = {"schema_version": 1}
    r = await client.get(URL, headers=MANAGER)
    assert r.status_code == 500 and r.json()["error"]["code"] == "INTERNAL_ERROR"


async def test_seed_tops_up_the_demo_manager_role_with_the_new_permission(
    sessionmaker: async_sessionmaker[AsyncSession], client: httpx.AsyncClient
) -> None:
    async with sessionmaker() as s, s.begin():
        perm = (
            await s.execute(select(Permission).where(Permission.code == "organization.configure"))
        ).scalar_one()
        await s.execute(
            RolePermission.__table__.delete().where(RolePermission.permission_id == perm.id)
        )  # type: ignore[attr-defined]
    assert (
        await client.put(URL, json=body(1, default_currency="EUR"), headers=MANAGER)
    ).status_code == 403
    async with sessionmaker() as s, s.begin():
        assert await seed(s) is False  # idempotent re-run restores the grant
    assert (
        await client.put(URL, json=body(1, default_currency="EUR"), headers=MANAGER)
    ).status_code == 200
    async with sessionmaker() as s:
        n = (await s.execute(select(func.count()).select_from(RolePermission))).scalar_one()
    assert n > 0
