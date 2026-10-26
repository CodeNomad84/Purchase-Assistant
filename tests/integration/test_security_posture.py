# ruff: noqa: F811  (the `env` fixture is imported from test_auth and used by name)
"""Structural security checks that keep holding as routes are added."""

import logging
import re
from pathlib import Path

import httpx
import pytest
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncEngine

from procurement.api.app import create_app
from procurement.api.deps import get_platform_admin, get_principal
from procurement.core.config import Settings
from tests.integration.test_auth import API, Env, env, sub_of  # noqa: F401 - fixture reuse

SRC = Path(__file__).resolve().parents[2] / "src" / "procurement"
PUBLIC_ROUTES = {
    "/health",
    "/health/live",
    "/health/ready",
    "/api/v1/auth/login",
    "/api/v1/auth/callback",
    "/api/v1/auth/session",  # reports only whether the caller is signed in
    "/api/v1/auth/logout",  # validates its own session/CSRF; idempotent for anonymous callers
    "/api/v1/auth/organization",  # validates its own session/CSRF/membership
    "/api/v1/dev/users",  # 404 unless local dev auth is on
}


def depends_on_principal(route: APIRoute) -> bool:
    stack = [route.dependant]
    while stack:
        dep = stack.pop()
        if dep.call in (get_principal, get_platform_admin):
            return True
        stack.extend(dep.dependencies)
    return False


def test_every_data_route_requires_an_authenticated_principal(engine: AsyncEngine) -> None:
    settings = Settings(database_url="postgresql+asyncpg://u:p@h/d", _env_file=None)
    app = create_app(settings, engine=engine)
    unprotected = [
        f"{sorted(r.methods)} {r.path}"
        for r in app.routes
        if isinstance(r, APIRoute) and r.path not in PUBLIC_ROUTES and not depends_on_principal(r)
    ]
    assert unprotected == []


def test_legacy_rfq_importer_is_operator_only() -> None:
    """The legacy importer creates suppliers from text; it must stay a CLI the operator runs."""
    offenders = []
    for folder in ("api", "services", "seed", "repositories", "schemas", "models"):
        for file in (SRC / folder).rglob("*.py"):
            if re.search(
                r"legacy\.(importer|cli)|from procurement\.legacy import .*importer",
                file.read_text(),
            ):
                offenders.append(str(file.relative_to(SRC)))
    assert offenders == []
    frontend = SRC.parents[1] / "frontend" / "src"
    assert not any(
        "legacy" in f.read_text().lower()
        for f in frontend.rglob("*.ts*")
        if "i18n" not in f.name and "messages" not in f.name
    )


def test_cors_wildcard_is_refused_with_credentials() -> None:
    for bad in (["*"], ["null"]):
        with pytest.raises(ValueError, match="explicit origins"):
            Settings(database_url="postgresql+asyncpg://u:p@h/d", _env_file=None, cors_origins=bad)


def test_secrets_are_not_rendered() -> None:
    s = Settings(
        database_url="postgresql+asyncpg://user:hunter2@h/d",
        _env_file=None,
        oidc_issuer="https://idp.example",
        oidc_client_id="c",
        oidc_client_secret="s3cret",  # type: ignore[arg-type]
    )
    assert "hunter2" not in repr(s) and "s3cret" not in repr(s) and "hunter2" not in str(s)


async def test_api_responses_carry_security_headers(env: Env) -> None:
    r = await env.client.get("/api/v1/auth/session")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["cache-control"] == "no-store"
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    err = await env.client.get("/api/v1/me")
    assert err.status_code == 401 and err.headers["cache-control"] == "no-store"


async def test_auth_failures_do_not_log_credentials(
    env: Env,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    env.provider.claim_overrides = {"aud": "other"}
    start = await env.client.get("/api/v1/auth/login")
    callback = env.provider.approve(start.headers["location"], sub_of("maria.keller@demo.example"))
    code = re.search(r"code=([^&]+)", callback)
    state = re.search(r"state=([^&]+)", callback)
    assert code and state
    await env.client.get(callback)
    logged = "\n".join(
        r.getMessage() + str(r.__dict__) for r in caplog.records if "httpx" not in r.name
    )
    assert code.group(1) not in logged and state.group(1) not in logged
    assert "id_token" not in logged.lower() or "id_token_missing" in logged.lower()


async def test_unhandled_errors_do_not_leak_internals(engine: AsyncEngine) -> None:
    settings = Settings(database_url="postgresql+asyncpg://u:p@h/d", _env_file=None)
    app = create_app(settings, engine=engine)

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("secret internal detail /etc/passwd")

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url=API) as c:
        r = await c.get("/boom")
    assert r.status_code == 500 and "secret" not in r.text and "passwd" not in r.text
