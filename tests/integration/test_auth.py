"""OIDC login, sessions, CSRF, organization selection, and the development-identity guard.

The relying party is exercised against a real, isolated OIDC test provider (tests/support) that
signs tokens with generated RSA keys - no mocks of the validation code.
"""

import uuid
from collections.abc import AsyncIterator, Callable
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from procurement.api.app import create_app
from procurement.core.clock import utcnow
from procurement.core.config import Settings
from procurement.models import (
    AuditLog,
    AuthLoginAttempt,
    AuthSession,
    Organization,
    OrganizationMembership,
    Permission,
    Role,
    RolePermission,
    User,
    UserRoleAssignment,
    WebAuthnChallenge,
)
from procurement.models.enums import MembershipStatus
from procurement.seed.run import seed
from tests.support.oidc_provider import OidcTestProvider, make_key

API = "http://localhost:5000"
MANAGER = "maria.keller@demo.example"
BUYER = "omar.haddad@demo.example"
VIEWER = "lena.novak@demo.example"


class Env:
    def __init__(
        self,
        app: Any,
        client: httpx.AsyncClient,
        provider: OidcTestProvider,
        sm: async_sessionmaker[AsyncSession],
        settings: Settings,
    ) -> None:
        self.app, self.client, self.provider, self.sm, self.settings = (
            app,
            client,
            provider,
            sm,
            settings,
        )

    async def login(self, sub: str, return_to: str | None = None) -> httpx.Response:
        params = {"return_to": return_to} if return_to else {}
        start = await self.client.get("/api/v1/auth/login", params=params)
        assert start.status_code == 303, start.text
        callback = self.provider.approve(start.headers["location"], sub)
        return await self.client.get(callback)

    async def csrf(self) -> dict[str, str]:
        body = (await self.client.get("/api/v1/auth/session")).json()
        return {"X-CSRF-Token": body["csrf_token"]}


def sub_of(email: str) -> str:
    return f"sub-{email}"


@pytest.fixture
async def env(
    database_url: str,
    engine: AsyncEngine,
    sessionmaker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> AsyncIterator[Env]:
    async with sessionmaker() as session, session.begin():
        await seed(session)
        other = Organization(name="Other Corp", slug="other-corp")
        session.add(other)
        await session.flush()
        role = Role(organization_id=other.id, name="viewer")
        session.add(role)
        perm = (
            await session.execute(select(Permission).where(Permission.code == "catalog.read"))
        ).scalar_one()
        await session.flush()
        session.add(RolePermission(role_id=role.id, permission_id=perm.id))
        for email in ("admin@other.example", "disabled@other.example"):
            user = User(email=email, display_name=email.split("@")[0])
            session.add(user)
            await session.flush()
            session.add(
                UserRoleAssignment(organization_id=other.id, user_id=user.id, role_id=role.id)
            )
        await session.execute(
            update(User).where(User.email == "disabled@other.example").values(is_active=False)
        )
        # a user who belongs to BOTH organizations
        multi = User(email="multi@demo.example", display_name="Multi")
        nomember = User(email="nomember@demo.example", display_name="No Member")
        session.add_all([multi, nomember])
        await session.flush()
        demo = (
            await session.execute(select(Organization).where(Organization.slug != "other-corp"))
        ).scalar_one()
        demo_viewer = (
            await session.execute(
                select(Role).where(Role.organization_id == demo.id, Role.name == "viewer")
            )
        ).scalar_one()
        session.add_all(
            [
                UserRoleAssignment(
                    organization_id=demo.id, user_id=multi.id, role_id=demo_viewer.id
                ),
                UserRoleAssignment(organization_id=other.id, user_id=multi.id, role_id=role.id),
            ]
        )
    provider = OidcTestProvider()
    for email in (
        MANAGER,
        BUYER,
        VIEWER,
        "admin@other.example",
        "disabled@other.example",
        "multi@demo.example",
        "nomember@demo.example",
        "stranger@nowhere.example",
    ):
        provider.add_user(sub_of(email), email)
    settings = Settings(
        database_url=database_url,
        _env_file=None,
        storage_dir=str(tmp_path / "u"),
        oidc_issuer=provider.issuer,
        oidc_client_id=provider.client_id,
        oidc_allow_insecure_http=True,
        oidc_jwks_min_refresh_seconds=0,
        public_api_url=API,
    )
    idp = httpx.AsyncClient(transport=httpx.ASGITransport(app=provider.app()))
    app = create_app(settings, engine=engine, oidc_http=idp)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=API) as c:
        yield Env(app, c, provider, sessionmaker, settings)
    await idp.aclose()


# --- happy path ---------------------------------------------------------------------------------


async def test_unauthenticated_api_access_is_refused(env: Env) -> None:
    for path in ("/api/v1/me", "/api/v1/dashboard", "/api/v1/products", "/api/v1/imports"):
        r = await env.client.get(path)
        assert r.status_code == 401, path
        assert r.json()["error"]["code"] == "UNAUTHENTICATED"
    anon = (await env.client.get("/api/v1/auth/session")).json()
    assert anon["authenticated"] is False and anon["csrf_token"] is None
    assert anon["login_available"] is True and anon["dev_auth_enabled"] is False


async def test_successful_login_sets_hardened_cookie_and_resolves_identity(env: Env) -> None:
    r = await env.login(sub_of(MANAGER), return_to="/catalog")
    assert r.status_code == 303
    assert r.headers["location"] == "http://localhost:3000/catalog"
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "path=/" in cookie
    assert "secure" not in cookie  # local http only; secure in staging/production (see below)
    me = (await env.client.get("/api/v1/me")).json()
    assert me["email"] == MANAGER and me["auth_mode"] == "session"
    assert "organization.configure" in me["permissions"]
    s = (await env.client.get("/api/v1/auth/session")).json()
    assert s["authenticated"] and s["user"]["email"] == MANAGER
    assert s["organization"]["name"].startswith("Northwind") and s["needs_organization"] is False
    async with env.sm() as session:
        stored = (await session.execute(select(AuthSession))).scalar_one()
        # only a hash of the cookie token is stored
        assert stored.token_hash not in cookie and len(stored.token_hash) == 64
        actions = [a.action for a in (await session.execute(select(AuditLog))).scalars()]
        assert "auth.login" in actions


async def test_first_login_links_identity_and_second_uses_subject(env: Env) -> None:
    await env.login(sub_of(BUYER))
    async with env.sm() as session:
        user = (await session.execute(select(User).where(User.email == BUYER))).scalar_one()
        assert (user.identity_provider, user.external_subject) == ("oidc", sub_of(BUYER))
    env.client.cookies.clear()
    # the provider now reports a different email for the same subject: subject wins
    env.provider.users[sub_of(BUYER)].email = "changed@elsewhere.example"
    await env.login(sub_of(BUYER))
    assert (await env.client.get("/api/v1/me")).json()["email"] == BUYER


@pytest.mark.parametrize(
    "return_to",
    ["https://evil.example/x", "//evil.example", "/\\evil.example", "javascript:alert(1)"],
)
async def test_open_redirect_is_blocked(env: Env, return_to: str) -> None:
    r = await env.login(sub_of(MANAGER), return_to=return_to)
    assert r.headers["location"] == "http://localhost:3000/"


# --- invalid identities and tokens --------------------------------------------------------------


async def assert_failed(env: Env, sub: str, error: str = "failed") -> None:
    r = await env.login(sub)
    assert r.status_code == 303
    assert r.headers["location"] == f"http://localhost:3000/?auth_error={error}"
    assert "set-cookie" not in r.headers
    assert (await env.client.get("/api/v1/me")).status_code == 401


async def test_unprovisioned_user_is_not_created_or_admitted(env: Env) -> None:
    await assert_failed(env, sub_of("stranger@nowhere.example"), "not_authorized")
    async with env.sm() as session:
        assert (
            await session.execute(select(User).where(User.email == "stranger@nowhere.example"))
        ).first() is None


async def test_disabled_user_cannot_log_in(env: Env) -> None:
    await assert_failed(env, sub_of("disabled@other.example"), "not_authorized")


async def test_user_without_membership_is_refused(env: Env) -> None:
    await assert_failed(env, sub_of("nomember@demo.example"), "not_authorized")


async def test_unverified_email_cannot_claim_an_account(env: Env) -> None:
    env.provider.users[sub_of(MANAGER)].email_verified = False
    await assert_failed(env, sub_of(MANAGER), "not_authorized")


async def test_email_cannot_hijack_an_account_linked_to_another_subject(env: Env) -> None:
    await env.login(sub_of(MANAGER))
    env.client.cookies.clear()
    env.provider.add_user("attacker-sub", MANAGER)  # same email, different subject
    await assert_failed(env, "attacker-sub", "failed")


async def test_wrong_issuer(env: Env) -> None:
    env.provider.claim_overrides = {"iss": "http://evil.test"}
    await assert_failed(env, sub_of(MANAGER))


async def test_wrong_audience(env: Env) -> None:
    env.provider.claim_overrides = {"aud": "someone-else"}
    await assert_failed(env, sub_of(MANAGER))


async def test_expired_token(env: Env) -> None:
    env.provider.claim_overrides = {"exp": int(utcnow().timestamp()) - 3600}
    await assert_failed(env, sub_of(MANAGER))


async def test_token_from_the_future_is_rejected(env: Env) -> None:
    env.provider.claim_overrides = {"iat": int(utcnow().timestamp()) + 3600}
    await assert_failed(env, sub_of(MANAGER))


async def test_wrong_nonce(env: Env) -> None:
    env.provider.claim_overrides = {"nonce": "attacker-chosen"}
    await assert_failed(env, sub_of(MANAGER))


@pytest.mark.parametrize("claim", ["exp", "iat", "aud", "iss", "sub", "nonce"])
async def test_missing_required_claim(env: Env, claim: str) -> None:
    env.provider.drop_claims = {claim}
    await assert_failed(env, sub_of(MANAGER))


async def test_invalid_signature(env: Env) -> None:
    env.provider.sign_with = make_key("key-1")  # same kid, different key material
    await assert_failed(env, sub_of(MANAGER))


@pytest.mark.parametrize("alg", ["none", "HS256"])
async def test_unsupported_algorithm(env: Env, alg: str) -> None:
    env.provider.signing_alg = alg
    await assert_failed(env, sub_of(MANAGER))


async def test_jwks_key_rotation(env: Env) -> None:
    await env.login(sub_of(MANAGER))  # caches key-1
    env.client.cookies.clear()
    before = env.provider.jwks_requests
    env.provider.rotate()  # key-1 withdrawn, key-2 published
    r = await env.login(sub_of(MANAGER))
    assert r.status_code == 303 and "set-cookie" in r.headers
    assert env.provider.jwks_requests == before + 1  # exactly one refetch
    assert (await env.client.get("/api/v1/me")).status_code == 200


async def test_unknown_key_refetch_is_throttled(env: Env) -> None:
    app_settings = env.settings.model_copy(update={"oidc_jwks_min_refresh_seconds": 3600})
    env.app.state.oidc._s = app_settings
    await env.login(sub_of(MANAGER))
    env.client.cookies.clear()
    env.provider.rotate()
    await assert_failed(env, sub_of(MANAGER))  # cannot be forced to refetch on every bad token


async def test_unreachable_token_endpoint_fails_closed(env: Env) -> None:
    env.provider.token_status = 503
    await assert_failed(env, sub_of(MANAGER))


async def test_state_is_single_use_and_unknown_state_rejected(env: Env) -> None:
    start = await env.client.get("/api/v1/auth/login")
    callback = env.provider.approve(start.headers["location"], sub_of(MANAGER))
    first = await env.client.get(callback)
    assert "set-cookie" in first.headers
    env.client.cookies.clear()
    replay = await env.client.get(callback)  # state already consumed
    assert replay.headers["location"].endswith("auth_error=failed")
    assert "set-cookie" not in replay.headers
    forged = await env.client.get("/api/v1/auth/callback", params={"code": "x", "state": "forged"})
    assert forged.headers["location"].endswith("auth_error=failed")
    missing = await env.client.get("/api/v1/auth/callback", params={"code": "x"})
    assert missing.headers["location"].endswith("auth_error=failed")


async def test_expired_login_attempt_is_rejected(env: Env) -> None:
    start = await env.client.get("/api/v1/auth/login")
    callback = env.provider.approve(start.headers["location"], sub_of(MANAGER))
    async with env.sm() as session, session.begin():
        await session.execute(
            update(AuthLoginAttempt).values(expires_at=utcnow().replace(year=2000))
        )
    r = await env.client.get(callback)
    assert r.headers["location"].endswith("auth_error=failed")


async def test_provider_error_response_is_safe(env: Env) -> None:
    start = await env.client.get("/api/v1/auth/login")
    state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
    r = await env.client.get(
        "/api/v1/auth/callback", params={"error": "access_denied<script>", "state": state}
    )
    assert r.headers["location"] == "http://localhost:3000/?auth_error=failed"


async def test_pkce_is_enforced_by_the_provider(env: Env) -> None:
    start = await env.client.get("/api/v1/auth/login")
    query = parse_qs(urlparse(start.headers["location"]).query)
    assert query["code_challenge_method"] == ["S256"] and len(query["code_challenge"][0]) == 43
    assert query["scope"] == ["openid email profile"] and "nonce" in query and "state" in query


# --- sessions, logout, expiry -------------------------------------------------------------------


async def test_logout_revokes_session_and_clears_cookie(env: Env) -> None:
    await env.login(sub_of(MANAGER))
    headers = await env.csrf()
    stolen = env.client.cookies.get("procurement_session")
    r = await env.client.post("/api/v1/auth/logout", headers=headers)
    assert r.status_code == 200
    assert "http://idp.test/logout" in (r.json()["end_session_url"] or "")
    assert "max-age=0" in r.headers["set-cookie"].lower()
    assert (await env.client.get("/api/v1/me")).status_code == 401
    # a copy of the old cookie is dead server-side too
    env.client.cookies.set("procurement_session", stolen, domain="localhost")
    assert (await env.client.get("/api/v1/me")).status_code == 401
    async with env.sm() as session:
        assert (await session.execute(select(AuthSession))).scalar_one().revoked_at is not None
        actions = [a.action for a in (await session.execute(select(AuditLog))).scalars()]
        assert "auth.logout" in actions


async def test_logout_requires_csrf(env: Env) -> None:
    await env.login(sub_of(MANAGER))
    assert (await env.client.post("/api/v1/auth/logout")).status_code == 403
    assert (await env.client.get("/api/v1/me")).status_code == 200  # still signed in


async def test_idle_session_expires(env: Env) -> None:
    await env.login(sub_of(MANAGER))
    async with env.sm() as session, session.begin():
        await session.execute(
            update(AuthSession).values(idle_expires_at=utcnow().replace(year=2000))
        )
    r = await env.client.get("/api/v1/me")
    assert r.status_code == 401
    assert (await env.client.get("/api/v1/auth/session")).json()["authenticated"] is False


async def test_absolute_session_expiry(env: Env) -> None:
    await env.login(sub_of(MANAGER))
    async with env.sm() as session, session.begin():
        await session.execute(
            update(AuthSession).values(absolute_expires_at=utcnow().replace(year=2000))
        )
    assert (await env.client.get("/api/v1/me")).status_code == 401


async def test_activity_extends_idle_window(env: Env) -> None:
    await env.login(sub_of(MANAGER))
    long_ago = utcnow().replace(year=2020)
    async with env.sm() as session, session.begin():
        row = (await session.execute(select(AuthSession))).scalar_one()
        before = row.idle_expires_at
        await session.execute(update(AuthSession).values(last_seen_at=long_ago))
    assert (await env.client.get("/api/v1/me")).status_code == 200
    async with env.sm() as session:
        assert (await session.execute(select(AuthSession))).scalar_one().idle_expires_at >= before


async def test_sliding_idle_window_never_passes_the_absolute_expiry(env: Env) -> None:
    await env.login(sub_of(MANAGER))
    soon = utcnow() + timedelta(hours=1)
    async with env.sm() as session, session.begin():
        before = (await session.execute(select(AuthSession))).scalar_one()
        await session.execute(
            update(AuthSession).values(
                last_seen_at=utcnow() - timedelta(hours=2), absolute_expires_at=soon
            )
        )
    assert (await env.client.get("/api/v1/me")).status_code == 200
    async with env.sm() as session:
        row = (await session.execute(select(AuthSession))).scalar_one()
        assert row.last_seen_at > before.last_seen_at  # activity was recorded
        # A 24h idle window would end after `soon`; the absolute ceiling wins instead.
        assert row.idle_expires_at <= soon


async def test_passkey_registration_options_are_for_the_signed_in_user(env: Env) -> None:
    await env.login(sub_of(MANAGER))
    headers = await env.csrf()
    r = await env.client.post("/api/v1/auth/passkeys/register/options", json={}, headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    options = body["options"]
    assert options["rp"]["id"] == "localhost"
    assert options["user"]["name"] == MANAGER
    assert options["challenge"] and body["challenge_id"]
    async with env.sm() as session:
        challenge = (
            await session.execute(
                select(WebAuthnChallenge).where(
                    WebAuthnChallenge.id == uuid.UUID(body["challenge_id"])
                )
            )
        ).scalar_one()
    assert challenge.purpose == "registration" and challenge.user_id is not None
    assert (await env.client.get("/api/v1/auth/passkeys", headers=headers)).json() == []


async def test_passkey_management_requires_a_session(env: Env) -> None:
    assert (await env.client.get("/api/v1/auth/passkeys")).status_code == 401
    r = await env.client.post("/api/v1/auth/passkeys/register/options", json={})
    assert r.status_code == 401


async def test_garbage_cookie_is_unauthenticated(env: Env) -> None:
    env.client.cookies.set("procurement_session", "not-a-real-token", domain="localhost")
    assert (await env.client.get("/api/v1/me")).status_code == 401


async def test_disabled_after_login_loses_access(env: Env) -> None:
    await env.login(sub_of(BUYER))
    async with env.sm() as session, session.begin():
        await session.execute(update(User).where(User.email == BUYER).values(is_active=False))
    assert (await env.client.get("/api/v1/me")).status_code == 401


async def test_membership_removed_after_login_loses_access(env: Env) -> None:
    await env.login(sub_of(BUYER))
    async with env.sm() as session, session.begin():
        user = (await session.execute(select(User).where(User.email == BUYER))).scalar_one()
        await session.execute(
            update(OrganizationMembership)
            .where(OrganizationMembership.user_id == user.id)
            .values(status=MembershipStatus.DEACTIVATED)
        )
    assert (await env.client.get("/api/v1/me")).status_code == 403


async def test_removing_every_role_keeps_membership_but_grants_nothing(env: Env) -> None:
    """Membership and role assignment are separate: no roles = a member with no permissions."""
    await env.login(sub_of(BUYER))
    async with env.sm() as session, session.begin():
        user = (await session.execute(select(User).where(User.email == BUYER))).scalar_one()
        for a in (
            await session.execute(
                select(UserRoleAssignment).where(UserRoleAssignment.user_id == user.id)
            )
        ).scalars():
            await session.delete(a)
    me = await env.client.get("/api/v1/me")
    assert me.status_code == 200 and me.json()["permissions"] == []
    assert (await env.client.get("/api/v1/products")).status_code == 403


async def test_suspended_organization_denies_access(env: Env) -> None:
    await env.login(sub_of(BUYER))
    async with env.sm() as session, session.begin():
        await session.execute(update(Organization).values(status="suspended"))
    assert (await env.client.get("/api/v1/me")).status_code == 403


# --- CSRF ---------------------------------------------------------------------------------------


async def test_state_changing_requests_need_csrf_token(env: Env) -> None:
    await env.login(sub_of(MANAGER))
    url = "/api/v1/organization/settings"
    current = (await env.client.get(url)).json()
    payload = {"expected_version": current["version"], "settings": current["settings"]}
    r = await env.client.put(url, json=payload)
    assert r.status_code == 403 and r.json()["error"]["code"] == "CSRF_FAILED"
    bad = await env.client.put(url, json=payload, headers={"X-CSRF-Token": "wrong"})
    assert bad.status_code == 403
    ok = await env.client.put(url, json=payload, headers=await env.csrf())
    assert ok.status_code == 200


async def test_untrusted_origin_is_refused_even_with_token(env: Env) -> None:
    await env.login(sub_of(MANAGER))
    headers = {**await env.csrf(), "Origin": "https://evil.example"}
    r = await env.client.post("/api/v1/auth/logout", headers=headers)
    assert r.status_code == 403
    ok = await env.client.post(
        "/api/v1/auth/logout", headers={**await env.csrf(), "Origin": "http://localhost:3000"}
    )
    assert ok.status_code == 200


async def test_csrf_token_belongs_to_its_session(env: Env) -> None:
    await env.login(sub_of(MANAGER))
    mine = await env.csrf()
    env.client.cookies.clear()
    await env.login(sub_of(BUYER))
    r = await env.client.post("/api/v1/auth/logout", headers=mine)  # token from another session
    assert r.status_code == 403


async def test_cors_allows_credentials_only_for_configured_origins(env: Env) -> None:
    ok = await env.client.options(
        "/api/v1/me",
        headers={"Origin": "http://localhost:3000", "Access-Control-Request-Method": "GET"},
    )
    assert ok.headers["access-control-allow-origin"] == "http://localhost:3000"
    assert ok.headers["access-control-allow-credentials"] == "true"
    bad = await env.client.options(
        "/api/v1/me",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"},
    )
    assert "access-control-allow-origin" not in bad.headers


# --- authorization (RBAC) and tenancy -----------------------------------------------------------


async def test_viewer_is_read_only_buyer_cannot_configure(env: Env) -> None:
    await env.login(sub_of(VIEWER))
    assert (await env.client.get("/api/v1/products")).status_code == 200
    headers = await env.csrf()
    upload = await env.client.post(
        "/api/v1/imports", headers=headers, files={"file": ("a.csv", b"a,b\n1,2\n", "text/csv")}
    )
    assert upload.status_code == 403
    cur = (await env.client.get("/api/v1/organization/settings")).json()
    put = await env.client.put(
        "/api/v1/organization/settings",
        headers=headers,
        json={"expected_version": cur["version"], "settings": cur["settings"]},
    )
    assert put.status_code == 403
    env.client.cookies.clear()
    await env.login(sub_of(BUYER))
    put = await env.client.put(
        "/api/v1/organization/settings",
        headers=await env.csrf(),
        json={"expected_version": cur["version"], "settings": cur["settings"]},
    )
    assert put.status_code == 403


async def test_cross_tenant_isolation_with_sessions(env: Env) -> None:
    await env.login(sub_of(MANAGER))
    mine = (await env.client.get("/api/v1/products")).json()
    assert mine["total"] > 0
    product_id = mine["items"][0]["id"]
    env.client.cookies.clear()
    await env.login(sub_of("admin@other.example"))
    assert (await env.client.get("/api/v1/products")).json()["total"] == 0
    assert (await env.client.get(f"/api/v1/products/{product_id}")).status_code == 404
    other = (await env.client.get("/api/v1/me")).json()
    assert other["organization_name"] == "Other Corp"


async def test_client_supplied_organization_is_ignored(env: Env) -> None:
    await env.login(sub_of("admin@other.example"))
    other_org = uuid.uuid4()
    r = await env.client.get(
        "/api/v1/products",
        params={"organization_id": str(other_org)},
        headers={"X-Organization-Id": str(other_org)},
    )
    assert r.status_code == 200 and r.json()["total"] == 0


async def test_multi_org_user_must_select_and_can_only_pick_own_orgs(env: Env) -> None:
    await env.login(sub_of("multi@demo.example"))
    s = (await env.client.get("/api/v1/auth/session")).json()
    assert s["needs_organization"] is True and len(s["organizations"]) == 2
    blocked = await env.client.get("/api/v1/products")
    assert (
        blocked.status_code == 409 and blocked.json()["error"]["code"] == "AMBIGUOUS_ORGANIZATION"
    )
    headers = await env.csrf()
    stranger_org = uuid.uuid4()
    refused = await env.client.post(
        "/api/v1/auth/organization", json={"organization_id": str(stranger_org)}, headers=headers
    )
    assert refused.status_code == 403
    assert (await env.client.post("/api/v1/auth/organization", json={})).status_code in (403, 422)
    choice = next(o for o in s["organizations"] if o["name"] == "Other Corp")
    ok = await env.client.post(
        "/api/v1/auth/organization", json={"organization_id": choice["id"]}, headers=headers
    )
    assert ok.status_code == 200 and ok.json()["organization"]["name"] == "Other Corp"
    assert (await env.client.get("/api/v1/me")).json()["organization_name"] == "Other Corp"
    demo = next(o for o in s["organizations"] if o["name"] != "Other Corp")
    await env.client.post(
        "/api/v1/auth/organization", json={"organization_id": demo["id"]}, headers=headers
    )
    assert (await env.client.get("/api/v1/me")).json()["organization_name"] == demo["name"]
    async with env.sm() as session:
        actions = [a.action for a in (await session.execute(select(AuditLog))).scalars()]
        assert actions.count("auth.organization.selected") == 2


async def test_organization_selection_needs_a_session(env: Env) -> None:
    r = await env.client.post(
        "/api/v1/auth/organization", json={"organization_id": str(uuid.uuid4())}
    )
    assert r.status_code == 401


async def test_no_endpoint_grants_permissions(env: Env) -> None:
    """There is no role/permission mutation API, so a user cannot self-grant organization.configure."""
    await env.login(sub_of(BUYER))
    headers = await env.csrf()
    paths = [
        ("POST", "/api/v1/roles"),
        ("POST", "/api/v1/permissions"),
        ("PUT", "/api/v1/users/me/roles"),
        ("POST", "/api/v1/organization/roles"),
    ]
    for method, path in paths:
        r = await env.client.request(method, path, headers=headers, json={})
        assert r.status_code in (404, 405), (method, path)
    me = (await env.client.get("/api/v1/me")).json()
    assert "organization.configure" not in me["permissions"]


# --- development identity guard -----------------------------------------------------------------


async def test_dev_header_cannot_override_or_replace_a_verified_session(env: Env) -> None:
    await env.login(sub_of(VIEWER))
    r = await env.client.get("/api/v1/me", headers={"X-Dev-User": MANAGER})
    assert r.json()["email"] == VIEWER  # the session identity wins; header ignored
    # an invalid session never falls back to the header, even if dev auth were on
    env.client.cookies.clear()
    env.client.cookies.set("procurement_session", "stale", domain="localhost")
    assert (await env.client.get("/api/v1/me", headers={"X-Dev-User": MANAGER})).status_code == 401


async def test_dev_header_is_rejected_when_oidc_is_configured(env: Env) -> None:
    anon = await env.client.get("/api/v1/me", headers={"X-Dev-User": MANAGER})
    assert anon.status_code == 401
    assert (await env.client.get("/api/v1/dev/users")).status_code == 404


def test_dev_auth_defaults_off_when_oidc_configured() -> None:
    s = Settings(
        database_url="postgresql+asyncpg://u:p@h/d",
        _env_file=None,
        oidc_issuer="https://idp.example",
        oidc_client_id="c",
    )
    assert s.dev_auth_enabled is False and s.oidc_configured


@pytest.mark.parametrize("env_name", ["staging", "production"])
def test_dev_auth_cannot_be_enabled_outside_local(env_name: str) -> None:
    base: dict[str, Any] = {
        "database_url": "postgresql+asyncpg://u:p@h/d",
        "app_env": env_name,
        "oidc_issuer": "https://idp.example",
        "oidc_client_id": "c",
        "public_api_url": "https://api.example",
        "web_base_url": "https://app.example",
        "clamd_address": "clamav:3310",
    }
    Settings(_env_file=None, dev_auth_enabled=False, **base)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="DEV_AUTH_ENABLED"):
        Settings(_env_file=None, dev_auth_enabled=True, **base)  # type: ignore[arg-type]


def test_dev_auth_and_oidc_are_mutually_exclusive() -> None:
    with pytest.raises(ValueError, match="mutually exclusive"):
        Settings(
            database_url="postgresql+asyncpg://u:p@h/d",
            _env_file=None,
            dev_auth_enabled=True,
            oidc_issuer="https://idp.example",
            oidc_client_id="c",
        )


@pytest.mark.parametrize("env_name", ["staging", "production"])
def test_production_requires_oidc_https_and_secure_cookies(env_name: str) -> None:
    kw: dict[str, Any] = {
        "database_url": "postgresql+asyncpg://u:p@h/d",
        "app_env": env_name,
        "dev_auth_enabled": False,
        "clamd_address": "clamav:3310",
    }
    with pytest.raises(ValueError, match="OIDC must be configured"):
        Settings(_env_file=None, **kw)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="https"):
        Settings(
            _env_file=None,
            oidc_issuer="http://idp.example",
            oidc_client_id="c",
            oidc_allow_insecure_http=True,
            **kw,
        )  # type: ignore[arg-type]
    ok = Settings(
        _env_file=None,
        oidc_issuer="https://idp.example",
        oidc_client_id="c",
        public_api_url="https://api.example",
        web_base_url="https://app.example",
        **kw,
    )  # type: ignore[arg-type]
    assert ok.secure_cookies is True


def test_symmetric_algorithms_cannot_be_allowed() -> None:
    with pytest.raises(ValueError, match="asymmetric"):
        Settings(
            database_url="postgresql+asyncpg://u:p@h/d",
            _env_file=None,
            oidc_allowed_algorithms=["HS256"],
        )


def test_plain_http_issuer_needs_explicit_local_opt_in() -> None:
    with pytest.raises(ValueError, match="https"):
        Settings(
            database_url="postgresql+asyncpg://u:p@h/d",
            _env_file=None,
            dev_auth_enabled=False,
            oidc_issuer="http://idp.example",
            oidc_client_id="c",
        )


async def test_dev_auth_remains_available_for_local_development(
    database_url: str,
    engine: AsyncEngine,
    sessionmaker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    async with sessionmaker() as session, session.begin():
        await seed(session)
    settings = Settings(database_url=database_url, _env_file=None, storage_dir=str(tmp_path / "u"))
    assert settings.dev_auth_enabled and not settings.oidc_configured
    app = create_app(settings, engine=engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=API) as c:
        ok = await c.get("/api/v1/me", headers={"X-Dev-User": MANAGER})
        assert ok.status_code == 200 and ok.json()["auth_mode"] == "development"
        assert (await c.get("/api/v1/me")).status_code == 401
        login = await c.get("/api/v1/auth/login")  # no provider configured: safe redirect
        assert login.headers["location"].endswith("auth_error=unavailable")
        s = (await c.get("/api/v1/auth/session")).json()
        assert s["login_available"] is False and s["dev_auth_enabled"] is True


async def test_dev_header_refused_for_non_loopback_clients(
    database_url: str,
    engine: AsyncEngine,
    sessionmaker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    async with sessionmaker() as session, session.begin():
        await seed(session)
    settings = Settings(database_url=database_url, _env_file=None, storage_dir=str(tmp_path / "u"))
    app = create_app(settings, engine=engine)
    transport = httpx.ASGITransport(app=app, client=("203.0.113.9", 4000))
    async with httpx.AsyncClient(transport=transport, base_url=API) as c:
        assert (await c.get("/api/v1/me", headers={"X-Dev-User": MANAGER})).status_code == 401


def test_cookie_name_is_host_prefixed_and_secure_in_production() -> None:
    from procurement.services.auth.sessions import cookie_name

    prod = Settings(
        database_url="postgresql+asyncpg://u:p@h/d",
        _env_file=None,
        app_env="production",
        dev_auth_enabled=False,
        oidc_issuer="https://idp.example",
        oidc_client_id="c",
        public_api_url="https://api.example",
        web_base_url="https://app.example",
        clamd_address="clamav:3310",
    )
    assert cookie_name(prod).startswith("__Host-")
    local: Callable[..., str] = cookie_name
    assert not local(
        Settings(database_url="postgresql+asyncpg://u:p@h/d", _env_file=None)
    ).startswith("__Host-")
