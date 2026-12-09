# ruff: noqa: F811  (the `env` fixture is imported from test_auth and used by name)
"""Organization and platform administration against a real PostgreSQL database."""

import argparse
import asyncio
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from stat import S_IMODE
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from procurement.api.app import create_app
from procurement.api.deps import PlatformActor
from procurement.core.config import Settings
from procurement.core.passwords import password_issues, verify_password
from procurement.models import (
    AuditLog,
    Organization,
    OrganizationMembership,
    Permission,
    PlatformAdmin,
    PlatformAuditEvent,
    Role,
    RolePermission,
    User,
    UserRoleAssignment,
)
from procurement.models.enums import MembershipStatus
from procurement.schemas.administration import ProvisionOrganization
from procurement.seed.run import seed
from procurement.services.administration.backups import BackupService
from procurement.services.administration.catalogue import OPERATIONAL_PERMISSIONS, ROLE_TEMPLATES
from procurement.services.administration.dex_store import InMemoryPasswordStore
from procurement.services.administration.platform import PlatformAdministration
from tests.integration.test_auth import Env, env, sub_of  # noqa: F401 - fixture reuse

ADMIN = {"X-Dev-User": "admin@demo.example"}
MANAGER = {"X-Dev-User": "maria.keller@demo.example"}  # no administration permissions
BUYER = {"X-Dev-User": "omar.haddad@demo.example"}
VIEWER = {"X-Dev-User": "lena.novak@demo.example"}
PLATFORM = {"X-Dev-User": "platform@ops.example"}
OTHER_ADMIN = {"X-Dev-User": "boss@other.example"}
MEMBERS = "/api/v1/organization/members"
ROLES = "/api/v1/organization/roles"
ORGS = "/api/v1/platform/organizations"


class Stack:
    def __init__(
        self,
        client: httpx.AsyncClient,
        sm: async_sessionmaker[AsyncSession],
        other_org: uuid.UUID,
        app: Any,
        settings: Settings,
    ) -> None:
        self.client, self.sm, self.other_org = client, sm, other_org
        self.app, self.settings = app, settings

    async def roles(self, org: str | None = None) -> dict[str, str]:
        r = await self.client.get(ROLES, headers=OTHER_ADMIN if org == "other" else ADMIN)
        assert r.status_code == 200, r.text
        return {x["name"]: x["id"] for x in r.json()["roles"]}

    async def invite(
        self, email: str, roles: list[str] | None = None, **extra: Any
    ) -> httpx.Response:
        ids = await self.roles()
        return await self.client.post(
            MEMBERS,
            headers=ADMIN,
            json={
                "email": email,
                "display_name": email.split("@")[0],
                "role_ids": [ids[n] for n in roles or []],
                **extra,
            },
        )

    async def user_id(self, email: str) -> uuid.UUID:
        async with self.sm() as s:
            return (await s.execute(select(User.id).where(User.email == email))).scalar_one()

    async def audit(self, action: str) -> list[AuditLog]:
        async with self.sm() as s:
            return list(
                (await s.execute(select(AuditLog).where(AuditLog.action == action))).scalars()
            )


@pytest.fixture
async def stack(
    database_url: str,
    engine: AsyncEngine,
    sessionmaker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> AsyncIterator[Stack]:
    async with sessionmaker() as session, session.begin():
        await seed(session)
        ops = User(email="platform@ops.example", display_name="Platform Ops")
        session.add(ops)
        await session.flush()
        session.add(PlatformAdmin(user_id=ops.id))
        actor = PlatformActor(ops.id, ops.email, ops.display_name)
    async with sessionmaker() as session:  # the service owns (and commits) its transaction
        other = await PlatformAdministration(session, actor).provision(
            ProvisionOrganization(
                name="Other Corp",
                slug="other-corp",
                first_admin_email="boss@other.example",
                first_admin_name="Other Boss",
            )
        )
    settings = Settings(
        database_url=database_url,
        _env_file=None,
        storage_dir=str(tmp_path / "u"),
        backup_dir=str(tmp_path / "backups"),
    )
    app = create_app(settings, engine=engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        yield Stack(c, sessionmaker, other.id, app, settings)


# --- catalogue -----------------------------------------------------------------------------------


async def test_role_catalogue_has_all_predefined_roles_and_valid_permissions(stack: Stack) -> None:
    r = (await stack.client.get(ROLES, headers=ADMIN)).json()
    by_key = {x["template_key"]: x for x in r["roles"] if x["template_key"]}
    assert {t.key for t in ROLE_TEMPLATES} == set(by_key)
    assert len(ROLE_TEMPLATES) == 11
    codes = {p["code"] for p in r["permissions"]}
    for role in by_key.values():
        assert set(role["permissions"]) <= codes
    # job titles/approval duties are not permissions; admins cannot approve by being admins, and
    # sending a customer quotation stays a separate, deliberate act
    assert not {"approval.review", "inquiry.approve", "customer_quote.send"} & set(
        by_key["organization_admin"]["permissions"]
    )
    # but every operational permission is part of the role by default, so an administrator is
    # never walled off from searching, uploading, requesting, quoting or managing sales
    assert set(OPERATIONAL_PERMISSIONS) <= set(by_key["organization_admin"]["permissions"])
    assert "organization.roles.assign" not in by_key["auditor"]["permissions"]


# --- authorization --------------------------------------------------------------------------------


async def test_unauthenticated_and_unauthorized_administration_is_refused(stack: Stack) -> None:
    assert (await stack.client.get(MEMBERS)).status_code == 401
    assert (await stack.client.get(ORGS)).status_code == 401
    uid = await stack.user_id("lena.novak@demo.example")
    roles = await stack.roles()
    for headers in (BUYER, VIEWER, MANAGER):
        assert (await stack.client.get(MEMBERS, headers=headers)).status_code == 403
        assert (await stack.client.get(ROLES, headers=headers)).status_code == 403
        denied = [
            await stack.client.post(
                MEMBERS,
                headers=headers,
                json={"email": "x@y.example", "display_name": "X", "role_ids": []},
            ),
            await stack.client.post(f"{MEMBERS}/{uid}/deactivate", headers=headers),
            await stack.client.post(
                f"{MEMBERS}/{uid}/roles",
                headers=headers,
                json={"role_id": roles["Auditor / Read-only"]},
            ),
        ]
        assert [r.status_code for r in denied] == [403, 403, 403]


async def test_invite_creates_member_without_roles_and_is_audited(stack: Stack) -> None:
    r = await stack.invite("new.hire@demo.example", job_title="Buyer II", department="Ops")
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] == "active" and body["roles"] == [] and body["signed_in_before"] is False
    assert (body["job_title"], body["department"]) == ("Buyer II", "Ops")
    (entry,) = await stack.audit("organization.member.invited")
    assert str(entry.entity_id) == body["user_id"]
    assert "new.hire" not in str(entry.details)  # no personal data in audit details
    # a member with no roles is a member with no permissions
    me = await stack.client.get("/api/v1/me", headers={"X-Dev-User": "new.hire@demo.example"})
    assert me.status_code == 200 and me.json()["permissions"] == []
    # a job title grants nothing
    assert (
        await stack.client.get(MEMBERS, headers={"X-Dev-User": "new.hire@demo.example"})
    ).status_code == 403


async def test_invite_validation_and_duplicates(stack: Stack) -> None:
    assert (await stack.invite("bad-email")).status_code == 422
    assert (await stack.invite("a@b.example", organization_id=str(uuid.uuid4()))).status_code == 422
    assert (await stack.invite("dup@demo.example")).status_code == 201
    again = await stack.invite("DUP@demo.example")
    assert again.status_code == 409 and again.json()["error"]["code"] == "MEMBER_CONFLICT"
    assert (await stack.invite("maria.keller@demo.example")).status_code == 409


async def test_multiple_roles_and_independent_revocation(stack: Stack) -> None:
    invited = (await stack.invite("multi@demo.example", ["Buyer / Purchaser"])).json()
    uid, roles = invited["user_id"], await stack.roles()
    r = await stack.client.post(
        f"{MEMBERS}/{uid}/roles",
        headers=ADMIN,
        json={"role_id": roles["Finance / Budget Approver"]},
    )
    assert {x["name"] for x in r.json()["roles"]} == {
        "Buyer / Purchaser",
        "Finance / Budget Approver",
    }
    # idempotent
    again = await stack.client.post(
        f"{MEMBERS}/{uid}/roles",
        headers=ADMIN,
        json={"role_id": roles["Finance / Budget Approver"]},
    )
    assert again.status_code == 200 and len(again.json()["roles"]) == 2
    assert len(await stack.audit("organization.role.assigned")) == 1
    me = (await stack.client.get("/api/v1/me", headers={"X-Dev-User": "multi@demo.example"})).json()
    assert "approval.review" in me["permissions"] and "comparison.manage" in me["permissions"]
    # revoking one role leaves the other role, the membership and the global identity alone
    r = await stack.client.post(
        f"{MEMBERS}/{uid}/roles/{roles['Finance / Budget Approver']}/revoke", headers=ADMIN
    )
    assert [x["name"] for x in r.json()["roles"]] == ["Buyer / Purchaser"]
    assert r.json()["status"] == "active"
    me = (await stack.client.get("/api/v1/me", headers={"X-Dev-User": "multi@demo.example"})).json()
    assert "approval.review" not in me["permissions"] and "comparison.manage" in me["permissions"]
    async with stack.sm() as s:
        assert (
            await s.execute(select(User.is_active).where(User.id == uuid.UUID(uid)))
        ).scalar_one()
    assert len(await stack.audit("organization.role.revoked")) == 1


async def test_deactivation_blocks_access_but_keeps_roles_and_identity(stack: Stack) -> None:
    uid = (await stack.invite("temp@demo.example", ["Buyer / Purchaser"])).json()["user_id"]
    headers = {"X-Dev-User": "temp@demo.example"}
    assert (await stack.client.get("/api/v1/me", headers=headers)).status_code == 200
    r = await stack.client.post(f"{MEMBERS}/{uid}/deactivate", headers=ADMIN)
    assert r.status_code == 200 and r.json()["status"] == "deactivated"
    assert [x["name"] for x in r.json()["roles"]] == ["Buyer / Purchaser"]  # assignments untouched
    assert (await stack.client.get("/api/v1/me", headers=headers)).status_code == 403
    async with stack.sm() as s:
        assert (
            await s.execute(select(User.is_active).where(User.id == uuid.UUID(uid)))
        ).scalar_one()
    # deactivated members cannot be given roles; idempotent deactivate writes one audit row
    roles = await stack.roles()
    r = await stack.client.post(
        f"{MEMBERS}/{uid}/roles", headers=ADMIN, json={"role_id": roles["Auditor / Read-only"]}
    )
    assert r.status_code == 409
    await stack.client.post(f"{MEMBERS}/{uid}/deactivate", headers=ADMIN)
    assert len(await stack.audit("organization.member.deactivated")) == 1
    r = await stack.client.post(f"{MEMBERS}/{uid}/reactivate", headers=ADMIN)
    assert r.json()["status"] == "active"
    assert (await stack.client.get("/api/v1/me", headers=headers)).status_code == 200


async def test_deactivating_in_one_organization_does_not_affect_another(stack: Stack) -> None:
    uid = (await stack.invite("shared@demo.example", ["Auditor / Read-only"])).json()["user_id"]
    r = await stack.client.post(
        MEMBERS,
        headers=OTHER_ADMIN,
        json={"email": "shared@demo.example", "display_name": "Ignored", "role_ids": []},
    )
    assert r.status_code == 201
    await stack.client.post(f"{MEMBERS}/{uid}/deactivate", headers=ADMIN)
    # still a member of the other organization, so the identity works there
    me = await stack.client.get("/api/v1/me", headers={"X-Dev-User": "shared@demo.example"})
    assert me.status_code == 200 and me.json()["organization_name"] == "Other Corp"


# --- escalation -------------------------------------------------------------------------------------


async def test_no_self_escalation_or_self_lockout(stack: Stack) -> None:
    me = await stack.user_id("admin@demo.example")
    roles = await stack.roles()
    r = await stack.client.post(
        f"{MEMBERS}/{me}/roles", headers=ADMIN, json={"role_id": roles["CEO / Executive Approver"]}
    )
    assert r.status_code == 403 and r.json()["error"]["code"] == "PRIVILEGE_ESCALATION"
    r = await stack.client.post(
        f"{MEMBERS}/{me}/roles/{roles['Organization Admin']}/revoke", headers=ADMIN
    )
    assert r.status_code == 403
    assert (await stack.client.post(f"{MEMBERS}/{me}/deactivate", headers=ADMIN)).status_code == 403


async def _lesser_admin(stack: Stack) -> dict[str, str]:
    """A custom role that can manage members and assign roles but not configure the organization."""
    async with stack.sm() as s, s.begin():
        demo = (
            await s.execute(select(Organization).where(Organization.slug == "demo-northwind"))
        ).scalar_one()
        role = Role(organization_id=demo.id, name="HR Lite")
        user = User(email="hr@demo.example", display_name="HR")
        s.add_all([role, user])
        await s.flush()
        for code in (
            "organization.members.read",
            "organization.members.manage",
            "organization.roles.assign",
        ):
            pid = (
                await s.execute(select(Permission.id).where(Permission.code == code))
            ).scalar_one()
            s.add(RolePermission(role_id=role.id, permission_id=pid))
        s.add(OrganizationMembership(organization_id=demo.id, user_id=user.id))
        await s.flush()
        s.add(UserRoleAssignment(organization_id=demo.id, user_id=user.id, role_id=role.id))
    return {"X-Dev-User": "hr@demo.example"}


async def test_lesser_admin_cannot_grant_administrative_roles(stack: Stack) -> None:
    hr = await _lesser_admin(stack)
    uid = (await stack.invite("victim@demo.example")).json()["user_id"]
    roles = await stack.roles()
    r = await stack.client.post(
        f"{MEMBERS}/{uid}/roles", headers=hr, json={"role_id": roles["Organization Admin"]}
    )
    assert r.status_code == 403 and r.json()["error"]["code"] == "PRIVILEGE_ESCALATION"
    ok = await stack.client.post(
        f"{MEMBERS}/{uid}/roles", headers=hr, json={"role_id": roles["Auditor / Read-only"]}
    )
    assert ok.status_code == 200


async def test_last_organization_admin_is_protected(stack: Stack) -> None:
    hr = await _lesser_admin(stack)
    admin_id = await stack.user_id("admin@demo.example")
    roles = await stack.roles()
    r = await stack.client.post(f"{MEMBERS}/{admin_id}/deactivate", headers=hr)
    assert r.status_code == 409 and r.json()["error"]["code"] == "LAST_ADMIN"
    r = await stack.client.post(
        f"{MEMBERS}/{admin_id}/roles/{roles['Organization Admin']}/revoke", headers=hr
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "LAST_ADMIN"
    # with a second admin the first can be removed
    second = (await stack.invite("admin2@demo.example", ["Organization Admin"])).json()["user_id"]
    assert (
        await stack.client.post(f"{MEMBERS}/{admin_id}/deactivate", headers=hr)
    ).status_code == 200
    assert second


async def test_concurrent_admin_removals_cannot_leave_zero_admins(stack: Stack) -> None:
    other = (await stack.invite("admin2@demo.example", ["Organization Admin"])).json()["user_id"]
    first = await stack.user_id("admin@demo.example")
    roles = await stack.roles()
    admin_role = roles["Organization Admin"]
    second_headers = {"X-Dev-User": "admin2@demo.example"}
    results = await asyncio.gather(
        stack.client.post(f"{MEMBERS}/{other}/roles/{admin_role}/revoke", headers=ADMIN),
        stack.client.post(f"{MEMBERS}/{first}/roles/{admin_role}/revoke", headers=second_headers),
    )
    assert sorted(r.status_code for r in results) == [200, 409]
    async with stack.sm() as s:
        remaining = (
            (
                await s.execute(
                    select(UserRoleAssignment).where(
                        UserRoleAssignment.role_id == uuid.UUID(admin_role)
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(remaining) == 1


# --- tenant isolation -----------------------------------------------------------------------------


async def test_cross_tenant_administration_is_impossible(stack: Stack) -> None:
    other_user = await stack.user_id("boss@other.example")
    other_roles = await stack.roles("other")
    demo_roles = await stack.roles()
    members = (await stack.client.get(MEMBERS, headers=ADMIN)).json()
    assert "boss@other.example" not in {m["email"] for m in members}
    # acting on another tenant's member: indistinguishable from not existing
    for path, body in (
        (f"{MEMBERS}/{other_user}/deactivate", None),
        (f"{MEMBERS}/{other_user}/reactivate", None),
        (f"{MEMBERS}/{other_user}/roles", {"role_id": demo_roles["Auditor / Read-only"]}),
    ):
        r = await stack.client.post(path, headers=ADMIN, json=body)
        assert r.status_code == 404, path
    # using another tenant's role on own member
    uid = (await stack.invite("local@demo.example")).json()["user_id"]
    r = await stack.client.post(
        f"{MEMBERS}/{uid}/roles",
        headers=ADMIN,
        json={"role_id": other_roles["Auditor / Read-only"]},
    )
    assert r.status_code == 404
    r = await stack.invite("x@demo.example", ["Auditor / Read-only"])
    assert r.status_code == 201
    async with stack.sm() as s:
        assert (
            await s.execute(
                select(OrganizationMembership.status).where(
                    OrganizationMembership.user_id == other_user
                )
            )
        ).scalar_one() is MembershipStatus.ACTIVE


async def test_database_refuses_role_assignment_without_membership(stack: Stack) -> None:
    uid = await stack.user_id("platform@ops.example")
    async with stack.sm() as s:
        row = (await s.execute(select(Role.id, Role.organization_id).limit(1))).one()
        with pytest.raises(DBAPIError):
            await s.execute(
                text(
                    "INSERT INTO user_role_assignments (organization_id, user_id, role_id) "
                    "VALUES (:o, :u, :r)"
                ),
                {"o": row[1], "u": uid, "r": row[0]},
            )


# --- platform administration ----------------------------------------------------------------------


async def test_platform_api_is_limited_to_platform_administrators(stack: Stack) -> None:
    for headers in (ADMIN, OTHER_ADMIN, MANAGER):
        assert (await stack.client.get(ORGS, headers=headers)).status_code == 403
        r = await stack.client.post(
            ORGS,
            headers=headers,
            json={
                "name": "X",
                "slug": "x",
                "first_admin_email": "a@b.example",
                "first_admin_name": "A",
            },
        )
        assert r.status_code == 403
    listing = (await stack.client.get(ORGS, headers=PLATFORM)).json()
    assert {o["slug"] for o in listing} == {"demo-northwind", "other-corp"}
    assert all(
        set(o) == {"id", "name", "slug", "status", "active_members", "active_admins", "created_at"}
        for o in listing
    )


async def test_platform_admin_has_no_access_to_tenant_commercial_data(stack: Stack) -> None:
    for path in ("/api/v1/dashboard", "/api/v1/products", "/api/v1/imports", MEMBERS, ROLES):
        r = await stack.client.get(path, headers=PLATFORM)
        assert r.status_code == 403, path


async def test_provisioning_bootstraps_an_explicit_first_admin(stack: Stack) -> None:
    r = await stack.client.post(
        ORGS,
        headers=PLATFORM,
        json={
            "name": "Fresh Co",
            "slug": "fresh-co",
            "first_admin_email": "Owner@Fresh.example",
            "first_admin_name": "Fresh Owner",
        },
    )
    assert r.status_code == 201, r.text
    assert (r.json()["active_members"], r.json()["active_admins"]) == (1, 1)
    owner = {"X-Dev-User": "owner@fresh.example"}
    me = (await stack.client.get("/api/v1/me", headers=owner)).json()
    assert me["roles"] == ["Organization Admin"] and me["organization_name"] == "Fresh Co"
    assert len((await stack.client.get(ROLES, headers=owner)).json()["roles"]) == 11
    # nobody else becomes a member merely by existing or signing in first
    assert (await stack.client.get("/api/v1/me", headers=VIEWER)).json()[
        "organization_name"
    ] != "Fresh Co"
    # audited in the tenant's log and the platform log
    async with stack.sm() as s:
        tenant = (
            (
                await s.execute(
                    select(AuditLog).where(AuditLog.action == "platform.organization.provisioned")
                )
            )
            .scalars()
            .all()
        )
        assert {str(a.organization_id) for a in tenant} >= {r.json()["id"]}
        events = (await s.execute(select(PlatformAuditEvent))).scalars().all()
        assert any(e.action == "platform.organization.provisioned" for e in events)
    dup = await stack.client.post(
        ORGS,
        headers=PLATFORM,
        json={
            "name": "Dup",
            "slug": "fresh-co",
            "first_admin_email": "z@z.example",
            "first_admin_name": "Z",
        },
    )
    assert dup.status_code == 409 and dup.json()["error"]["code"] == "ORGANIZATION_CONFLICT"
    bad = await stack.client.post(
        ORGS,
        headers=PLATFORM,
        json={
            "name": "Bad",
            "slug": "Bad Slug",
            "first_admin_email": "z@z.example",
            "first_admin_name": "Z",
        },
    )
    assert bad.status_code == 422


async def test_suspension_cuts_access_and_activation_restores_it(stack: Stack) -> None:
    org = str(stack.other_org)
    assert (await stack.client.get("/api/v1/me", headers=OTHER_ADMIN)).status_code == 200
    r = await stack.client.post(f"{ORGS}/{org}/suspend", headers=PLATFORM)
    assert r.json()["status"] == "suspended"
    assert (await stack.client.get("/api/v1/me", headers=OTHER_ADMIN)).status_code == 403
    assert (await stack.client.post(f"{ORGS}/{org}/suspend", headers=PLATFORM)).status_code == 200
    r = await stack.client.post(f"{ORGS}/{org}/activate", headers=PLATFORM)
    assert r.json()["status"] == "active"
    assert (await stack.client.get("/api/v1/me", headers=OTHER_ADMIN)).status_code == 200
    changes = await stack.audit("platform.organization.status_changed")
    assert [c.details["to"] for c in sorted(changes, key=lambda a: a.created_at)] == [
        "suspended",
        "active",
    ]
    missing = await stack.client.post(f"{ORGS}/{uuid.uuid4()}/suspend", headers=PLATFORM)
    assert missing.status_code == 404


async def test_org_admins_cannot_create_platform_administrators(stack: Stack) -> None:
    uid = (await stack.invite("wannabe@demo.example", ["Organization Admin"])).json()["user_id"]
    for path in (f"{ORGS}/{stack.other_org}/admins", "/api/v1/platform/admins"):
        r = await stack.client.post(
            path, headers=ADMIN, json={"email": "wannabe@demo.example", "display_name": "W"}
        )
        assert r.status_code in (403, 404, 405)
    r = await stack.client.get(ORGS, headers={"X-Dev-User": "wannabe@demo.example"})
    assert r.status_code == 403
    async with stack.sm() as s:
        granted = (await s.execute(select(PlatformAdmin.user_id))).scalars().all()
        assert uuid.UUID(uid) not in granted and len(granted) == 1


async def test_platform_admin_recovers_a_lockout_explicitly(stack: Stack) -> None:
    r = await stack.client.post(
        f"{ORGS}/{stack.other_org}/admins",
        headers=PLATFORM,
        json={"email": "rescue@other.example", "display_name": "Rescue"},
    )
    assert r.status_code == 200 and r.json()["active_admins"] == 2
    assert len(await stack.audit("platform.organization.admin_provisioned")) == 1


# --- operator CLI --------------------------------------------------------------------------------


async def test_platform_cli_grants_revokes_and_audits(
    stack: Stack, database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from procurement import platform_cli
    from procurement.core.config import get_settings

    monkeypatch.setenv("DATABASE_URL", database_url)
    get_settings.cache_clear()
    try:
        code = await platform_cli.run(
            argparse.Namespace(command="grant", email="Op2@ops.example", display_name="Op Two")
        )
        assert code == 0
        r = await stack.client.get(ORGS, headers={"X-Dev-User": "op2@ops.example"})
        assert r.status_code == 200
        assert (
            await platform_cli.run(argparse.Namespace(command="revoke", email="op2@ops.example"))
            == 0
        )
        r = await stack.client.get(ORGS, headers={"X-Dev-User": "op2@ops.example"})
        assert r.status_code == 403
        # unknown user without a display name is not silently created
        assert (
            await platform_cli.run(
                argparse.Namespace(command="grant", email="ghost@ops.example", display_name=None)
            )
            == 2
        )
    finally:
        get_settings.cache_clear()
    async with stack.sm() as s:
        actions = [
            e.action
            for e in (
                await s.execute(select(PlatformAuditEvent).order_by(PlatformAuditEvent.created_at))
            ).scalars()
        ]
        assert "platform.admin.granted" in actions and "platform.admin.revoked" in actions
        with pytest.raises(DBAPIError):
            await s.execute(text("UPDATE platform_audit_events SET action = 'x'"))


async def test_platform_cli_bootstraps_a_local_password_once(
    stack: Stack,
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The first operator has no API access yet: the CLI must write Dex's password table directly."""
    from procurement import platform_cli
    from procurement.core.config import get_settings
    from procurement.core.passwords import verify_password
    from procurement.services.administration.dex_store import InMemoryPasswordStore

    store = InMemoryPasswordStore()
    monkeypatch.setattr(platform_cli, "DexPasswordStore", lambda _url: store)
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("DEX_PASSWORD_DB_URL", "postgresql+asyncpg://dex:pw@localhost:5432/dex")
    get_settings.cache_clear()
    try:
        assert (
            await platform_cli.run(
                argparse.Namespace(command="grant", email="Boot@ops.example", display_name="Boot")
            )
            == 0
        )
        code = await platform_cli.run(
            argparse.Namespace(
                command="set-password",
                email="Boot@ops.example",
                display_name=None,
                generate=True,
                password_stdin=False,
            )
        )
        assert code == 0
        generated = capsys.readouterr().out.strip().splitlines()[-1]
        assert verify_password(generated, store.passwords["boot@ops.example"])
        # A second invocation without a display name still finds the existing account.
        assert (
            await platform_cli.run(
                argparse.Namespace(
                    command="set-password",
                    email="missing@ops.example",
                    display_name=None,
                    generate=True,
                    password_stdin=False,
                )
            )
            == 2
        )
    finally:
        monkeypatch.delenv("DEX_PASSWORD_DB_URL", raising=False)
        get_settings.cache_clear()
    async with stack.sm() as s:
        actions = [
            e.action
            for e in (
                await s.execute(select(PlatformAuditEvent).order_by(PlatformAuditEvent.created_at))
            ).scalars()
        ]
        assert "platform.admin.password_set" in actions


# --- real OIDC (isolated test provider) -------------------------------------------------------------


async def test_oidc_first_admin_login_administration_and_logout(env: Env) -> None:
    async with env.sm() as s, s.begin():
        ops = User(email="platform@ops.example", display_name="Ops")
        s.add(ops)
        await s.flush()
        s.add(PlatformAdmin(user_id=ops.id))
    env.provider.add_user(sub_of("platform@ops.example"), "platform@ops.example")
    # a platform admin with NO organization can sign in and sees the platform scope only
    assert (await env.login(sub_of("platform@ops.example"))).status_code == 303
    session = (await env.client.get("/api/v1/auth/session")).json()
    assert session["is_platform_admin"] is True and session["organizations"] == []
    assert session["needs_organization"] is False
    assert (await env.client.get("/api/v1/me")).status_code == 403  # no tenant access
    csrf = await env.csrf()
    created = await env.client.post(
        "/api/v1/platform/organizations",
        headers=csrf,
        json={
            "name": "Live Test Co",
            "slug": "live-test",
            "first_admin_email": "first.admin@live.example",
            "first_admin_name": "First Admin",
        },
    )
    assert created.status_code == 201, created.text
    assert (
        await env.client.post("/api/v1/platform/organizations", json={})
    ).status_code == 403  # CSRF
    await env.client.post("/api/v1/auth/logout", headers=csrf)
    assert (await env.client.get("/api/v1/platform/organizations")).status_code == 401

    # an unrelated person, even if the first to sign in, gets nothing
    env.provider.add_user(sub_of("stranger2@live.example"), "stranger2@live.example")
    denied = await env.login(sub_of("stranger2@live.example"))
    assert "auth_error=not_authorized" in denied.headers["location"]

    # the named first admin claims the account with a verified email
    env.client.cookies.clear()
    env.provider.add_user(sub_of("first.admin@live.example"), "first.admin@live.example")
    ok = await env.login(sub_of("first.admin@live.example"))
    assert ok.status_code == 303 and "auth_error" not in ok.headers["location"]
    me = (await env.client.get("/api/v1/me")).json()
    assert me["roles"] == ["Organization Admin"]
    csrf = await env.csrf()
    invited = await env.client.post(
        "/api/v1/organization/members",
        headers=csrf,
        json={"email": "stranger2@live.example", "display_name": "Second", "role_ids": []},
    )
    assert invited.status_code == 201
    uid = invited.json()["user_id"]
    # the platform API is closed to a tenant admin
    assert (await env.client.get("/api/v1/platform/organizations")).status_code == 403
    # now the invited person may sign in; after deactivation the live session is refused
    env.client.cookies.clear()
    assert (
        "auth_error" not in (await env.login(sub_of("stranger2@live.example"))).headers["location"]
    )
    assert (await env.client.get("/api/v1/me")).status_code == 200
    stranger_cookies = dict(env.client.cookies)
    env.client.cookies.clear()
    await env.login(sub_of("first.admin@live.example"))
    csrf = await env.csrf()
    assert (
        await env.client.post(f"/api/v1/organization/members/{uid}/deactivate", headers=csrf)
    ).status_code == 200
    env.client.cookies.clear()
    for k, v in stranger_cookies.items():
        env.client.cookies.set(k, v)
    assert (await env.client.get("/api/v1/me")).status_code == 403
    env.client.cookies.clear()
    again = await env.login(sub_of("stranger2@live.example"))
    assert "auth_error=not_authorized" in again.headers["location"]


# --- administrator credentials & backups ----------------------------------------------------------


async def test_reset_admin_password_sets_a_verifiable_temporary_credential(stack: Stack) -> None:
    store = InMemoryPasswordStore()
    stack.app.state.password_store = store
    url = f"{ORGS}/{stack.other_org}/reset-admin-password"

    weak = await stack.client.post(url, headers=PLATFORM, json={"password": "weakpassword1!"})
    assert weak.status_code == 422 and "uppercase" in weak.text

    r = await stack.client.post(url, headers=PLATFORM, json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["mode"] == "temporary" and body["email"] == "boss@other.example"
    assert password_issues(body["temporary_password"]) == []
    assert verify_password(body["temporary_password"], store.passwords["boss@other.example"])
    async with stack.sm() as s:
        events = (
            await s.execute(
                select(PlatformAuditEvent).where(
                    PlatformAuditEvent.action == "platform.organization.admin_password_reset"
                )
            )
        ).scalars()
        assert len(list(events)) == 1

    # an operator-chosen password is accepted and hashed at rest
    chosen = await stack.client.post(
        url, headers=PLATFORM, json={"email": "boss@other.example", "password": "Chosen-Pass-42"}
    )
    assert chosen.status_code == 200
    assert chosen.json()["temporary_password"] == "Chosen-Pass-42"
    assert verify_password("Chosen-Pass-42", store.passwords["boss@other.example"])

    unknown = await stack.client.post(url, headers=PLATFORM, json={"email": "nobody@other.example"})
    assert unknown.status_code == 404


async def test_reset_link_is_single_use_and_public_redemption_changes_the_password(
    stack: Stack,
) -> None:
    store = InMemoryPasswordStore()
    stack.app.state.password_store = store
    issued = await stack.client.post(
        f"{ORGS}/{stack.other_org}/reset-admin-password",
        headers=PLATFORM,
        json={"mode": "link"},
    )
    assert issued.status_code == 200, issued.text
    token = parse_qs(urlparse(issued.json()["reset_url"]).query)["token"][0]
    assert issued.json()["expires_at"]

    info = await stack.client.get("/api/v1/auth/password-reset", params={"token": token})
    assert info.json()["valid"] is True and info.json()["email"] == "boss@other.example"

    weak = await stack.client.post(
        "/api/v1/auth/password-reset", json={"token": token, "password": "weak"}
    )
    assert weak.status_code == 422

    done = await stack.client.post(
        "/api/v1/auth/password-reset", json={"token": token, "password": "Brand-New-Pass-7"}
    )
    assert done.status_code == 200 and done.json()["email"] == "boss@other.example"
    assert verify_password("Brand-New-Pass-7", store.passwords["boss@other.example"])

    reused = await stack.client.post(
        "/api/v1/auth/password-reset", json={"token": token, "password": "Other-Pass-99"}
    )
    assert reused.status_code == 401 and reused.json()["error"]["code"] == "AUTH_FAILED"
    stale = await stack.client.get("/api/v1/auth/password-reset", params={"token": token})
    assert stale.json()["valid"] is False
    assert len(await stack.audit("auth.password.reset")) == 1


async def test_password_operations_report_a_missing_capability_explicitly(stack: Stack) -> None:
    reset = await stack.client.post(
        f"{ORGS}/{stack.other_org}/reset-admin-password", headers=PLATFORM, json={}
    )
    assert reset.status_code == 403
    assert reset.json()["error"]["code"] == "CAPABILITY_DISABLED"
    explicit = await stack.client.post(
        ORGS,
        headers=PLATFORM,
        json={
            "name": "No Store",
            "slug": "no-store",
            "first_admin_email": "owner@no-store.example",
            "first_admin_name": "Owner",
            "first_admin_password": "Correct-Horse-9",
        },
    )
    assert explicit.status_code == 403
    assert explicit.json()["error"]["code"] == "CAPABILITY_DISABLED"


async def test_provisioning_returns_a_generated_password_once(stack: Stack) -> None:
    stack.app.state.password_store = InMemoryPasswordStore()
    r = await stack.client.post(
        ORGS,
        headers=PLATFORM,
        json={
            "name": "Generated Co",
            "slug": "generated-co",
            "first_admin_email": "owner@generated.example",
            "first_admin_name": "Owner",
        },
    )
    assert r.status_code == 201, r.text
    password = r.json()["initial_admin_password"]
    assert password and password_issues(password) == []
    store: InMemoryPasswordStore = stack.app.state.password_store
    assert verify_password(password, store.passwords["owner@generated.example"])
    listing = (await stack.client.get(ORGS, headers=PLATFORM)).json()
    assert all("initial_admin_password" not in o for o in listing)


async def test_backup_trigger_runs_pg_dump_and_prunes_old_archives(
    stack: Stack, tmp_path: Path
) -> None:
    archive = b"PGDMP-fake-archive"
    fake = tmp_path / "pg_dump"
    fake.write_text(
        "#!/bin/sh\n"
        "while [ $# -gt 0 ]; do\n"
        '  if [ "$1" = "--file" ]; then shift; out="$1"; fi\n'
        "  shift\n"
        "done\n"
        f'printf "{archive.decode()}" > "$out"\n'
    )
    fake.chmod(0o755)
    stack.app.state.backups = BackupService(
        stack.settings.model_copy(update={"pg_dump_path": str(fake), "backup_retention": 2})
    )

    for _ in range(3):
        r = await stack.client.post("/api/v1/platform/backups/trigger", headers=PLATFORM)
        assert r.status_code == 201, r.text
        assert r.json()["size_bytes"] == len(archive)

    listing = (await stack.client.get("/api/v1/platform/backups", headers=PLATFORM)).json()
    assert len(listing) == 2, listing
    files = [f for f in (tmp_path / "backups").iterdir() if f.suffix == ".dump"]
    assert len(files) == 2
    assert all(S_IMODE(f.stat().st_mode) == 0o600 for f in files)
    lock = tmp_path / "backups" / ".backup.lock"
    assert S_IMODE(lock.stat().st_mode) == 0o600
    async with stack.sm() as s:
        events = (
            await s.execute(
                select(PlatformAuditEvent).where(
                    PlatformAuditEvent.action == "platform.backup.created"
                )
            )
        ).scalars()
        assert len(list(events)) == 3

    stack.app.state.backups = BackupService(
        stack.settings.model_copy(update={"pg_dump_path": str(tmp_path / "missing")})
    )
    missing = await stack.client.post("/api/v1/platform/backups/trigger", headers=PLATFORM)
    assert missing.status_code == 403
    assert missing.json()["error"]["code"] == "CAPABILITY_DISABLED"


async def test_concurrent_backup_triggers_are_serialised_across_workers(
    stack: Stack, tmp_path: Path
) -> None:
    """Two uvicorn workers must not write the same timestamped archive at the same time."""
    fake = tmp_path / "pg_dump"
    fake.write_text(
        "#!/bin/sh\n"
        "while [ $# -gt 0 ]; do\n"
        '  if [ "$1" = "--file" ]; then shift; out="$1"; fi\n'
        "  shift\n"
        "done\n"
        "sleep 0.3\n"
        'printf "PGDMP-concurrent" > "$out"\n'
    )
    fake.chmod(0o755)
    settings = stack.settings.model_copy(
        update={
            "pg_dump_path": str(fake),
            "backup_dir": str(tmp_path / "backups"),
            "backup_retention": 5,
        }
    )

    first, second = await asyncio.gather(
        BackupService(settings).trigger(), BackupService(settings).trigger()
    )

    assert first.filename != second.filename
    archives = [p for p in (tmp_path / "backups").iterdir() if p.suffix == ".dump"]
    assert len(archives) == 2
    assert all(p.read_bytes() == b"PGDMP-concurrent" for p in archives)
