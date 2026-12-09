"""Integration tests for the organization AI meter and bring-your-own-key settings.

The meter must expose counters and a key *source* only; a submitted key is write-only, stored
encrypted, and never appears in a response, an audit row, or the database in plaintext.
"""

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from procurement.api.app import create_app
from procurement.core.config import Settings
from procurement.models import AiUsageLog, AuditLog, Organization
from procurement.seed.run import seed

MANAGER = {"X-Dev-User": "maria.keller@demo.example"}  # category_manager: organization.configure
BUYER = {"X-Dev-User": "omar.haddad@demo.example"}
VIEWER = {"X-Dev-User": "lena.novak@demo.example"}
URL = "/api/v1/organization/ai"
KEY = Fernet.generate_key().decode("ascii")
SECRET = "sk-organization-secret-key"


def make_settings(database_url: str, tmp_path: Path, **overrides: Any) -> Settings:
    return Settings(
        database_url=database_url,
        _env_file=None,
        storage_dir=str(tmp_path / "u"),
        **overrides,
    )


@pytest.fixture
async def client(
    database_url: str,
    engine: AsyncEngine,
    sessionmaker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> AsyncIterator[httpx.AsyncClient]:
    async with sessionmaker() as session, session.begin():
        await seed(session)
    app = create_app(
        make_settings(database_url, tmp_path, ai_key_encryption_key=KEY),
        engine=engine,
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        yield c


async def test_meter_is_readable_by_every_member_and_never_contains_a_key(
    client: httpx.AsyncClient,
) -> None:
    for who in (MANAGER, BUYER, VIEWER):
        r = await client.get(URL, headers=who)
        assert r.status_code == 200
        out = r.json()
        assert out["used_tokens"] == 0
        assert out["platform_configured"] is False
        assert out["byok_enabled"] is False
        assert out["key_source"] == "none"
        assert out["encryption_available"] is True
        assert not {"api_key", "ai_byok_api_key_encrypted", "byok_api_key"} & set(out)
    assert (await client.get(URL)).status_code == 401


async def test_only_a_configurer_may_change_ai_settings(client: httpx.AsyncClient) -> None:
    r = await client.put(URL, json={"enabled": False}, headers=VIEWER)
    assert r.status_code == 403
    assert (await client.get(URL, headers=MANAGER)).json()["byok_enabled"] is False


async def test_byok_key_is_write_only_encrypted_and_audited(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    r = await client.put(
        URL,
        json={
            "enabled": True,
            "api_key": SECRET,
            "api_base": "https://api.example.com/v1/",
            "model": "gpt-4o-mini",
        },
        headers=MANAGER,
    )
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["byok_enabled"] is True
    assert out["byok_configured"] is True
    assert out["key_source"] == "byok"
    assert out["byok_api_base"] == "https://api.example.com/v1"
    assert SECRET not in r.text

    listed = await client.get(URL, headers=VIEWER)
    assert listed.status_code == 200
    assert listed.json()["byok_configured"] is True
    assert SECRET not in listed.text

    async with sessionmaker() as s:
        audit = (
            (await s.execute(select(AuditLog).where(AuditLog.action == "organization.ai.updated")))
            .scalars()
            .first()
        )
        assert audit is not None
        changes = audit.details["changes"]
        assert changes["api_key"] == "replaced"
        assert SECRET not in str(audit.details)
        org = (await s.execute(select(Organization))).scalar_one()
        assert org.ai_byok_api_key_encrypted is not None
        assert SECRET not in org.ai_byok_api_key_encrypted


async def test_omitting_the_key_keeps_the_stored_one(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    await client.put(URL, json={"enabled": True, "api_key": SECRET}, headers=MANAGER)
    async with sessionmaker() as s:
        before = (await s.execute(select(Organization))).scalar_one().ai_byok_api_key_encrypted
    second = await client.put(URL, json={"enabled": True, "model": "gpt-4o"}, headers=MANAGER)
    assert second.status_code == 200
    assert second.json()["byok_configured"] is True
    async with sessionmaker() as s:
        after = (await s.execute(select(Organization))).scalar_one().ai_byok_api_key_encrypted
        audit = (
            (await s.execute(select(AuditLog).order_by(AuditLog.created_at.desc())))
            .scalars()
            .first()
        )
    assert after == before
    assert audit is not None and "api_key" not in audit.details["changes"]


async def test_usage_is_summed_for_the_current_month(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    async with sessionmaker() as s, s.begin():
        org = (await s.execute(select(Organization))).scalar_one()
        org.ai_monthly_token_quota = 100
        s.add_all(
            [
                AiUsageLog(
                    organization_id=org.id,
                    operation="import_detect",
                    provider="openai-compatible",
                    model="gpt-4o-mini",
                    key_source="platform",
                    prompt_tokens=30,
                    completion_tokens=20,
                    total_tokens=50,
                ),
                AiUsageLog(
                    organization_id=org.id,
                    operation="import_detect",
                    provider="openai-compatible",
                    model="gpt-4o-mini",
                    key_source="platform",
                    prompt_tokens=10,
                    completion_tokens=5,
                    total_tokens=15,
                ),
            ]
        )
    out = (await client.get(URL, headers=VIEWER)).json()
    assert out["used_tokens"] == 65
    assert out["quota_tokens"] == 100
    assert out["remaining_tokens"] == 35
    assert out["percent_used"] == 65.0


async def test_enabling_byok_without_a_stored_key_is_rejected(client: httpx.AsyncClient) -> None:
    r = await client.put(URL, json={"enabled": True}, headers=MANAGER)
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "VALIDATION_FAILED"
    assert (await client.get(URL, headers=MANAGER)).json()["byok_enabled"] is False


async def test_an_empty_key_removes_the_stored_key(client: httpx.AsyncClient) -> None:
    await client.put(URL, json={"enabled": True, "api_key": SECRET}, headers=MANAGER)
    r = await client.put(URL, json={"enabled": False, "api_key": ""}, headers=MANAGER)
    assert r.status_code == 200
    out = r.json()
    assert out["byok_enabled"] is False
    assert out["byok_configured"] is False
    assert out["key_source"] == "none"


async def test_a_key_cannot_be_stored_when_encryption_is_not_configured(
    database_url: str,
    engine: AsyncEngine,
    sessionmaker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    async with sessionmaker() as session, session.begin():
        await seed(session)
    app = create_app(make_settings(database_url, tmp_path), engine=engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        r = await c.put(URL, json={"enabled": True, "api_key": SECRET}, headers=MANAGER)
        assert r.status_code == 403
        assert r.json()["error"]["code"] == "CAPABILITY_DISABLED"
        assert (await c.get(URL, headers=MANAGER)).json()["byok_configured"] is False
