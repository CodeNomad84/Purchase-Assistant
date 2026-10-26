"""Shared fixtures.

Database tests use a REAL PostgreSQL server (TEST_DATABASE_ADMIN_URL, see .env.example). A
template database is created and migrated with Alembic once per session; each test then gets its
own throw-away clone, so tests are isolated without truncating (audit tables are append-only).
There is deliberately no SQLite/mock fallback: if the server is unreachable, DB tests error.
"""

import asyncio
import os
import secrets
import uuid
from collections.abc import AsyncIterator, Callable, Coroutine, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import asyncpg
import pytest
from alembic import command
from alembic.config import Config
from dotenv import dotenv_values
from sqlalchemy import event, select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from procurement.models import Organization, OrganizationMembership, User, UserRoleAssignment

ROOT = Path(__file__).resolve().parent.parent


@event.listens_for(Session, "before_flush")
def _imply_membership_for_fixture_assignments(
    session: Session, _ctx: object, _instances: object
) -> None:
    """TEST FIXTURES ONLY. Older fixtures insert a role assignment directly; the schema now needs
    the organization membership first. Application code (seed, admin services) always creates the
    membership explicitly, and tests/integration/test_administration.py asserts the FK itself."""
    wanted = {
        (a.organization_id, a.user_id) for a in session.new if isinstance(a, UserRoleAssignment)
    }
    wanted -= {
        (m.organization_id, m.user_id) for m in session.new if isinstance(m, OrganizationMembership)
    }
    with session.no_autoflush:
        for org_id, user_id in wanted:
            exists = session.execute(
                select(OrganizationMembership.id).where(
                    OrganizationMembership.organization_id == org_id,
                    OrganizationMembership.user_id == user_id,
                )
            ).first()
            if exists is None:
                session.add(OrganizationMembership(organization_id=org_id, user_id=user_id))


def run_sync[T](coro: Coroutine[Any, Any, T]) -> T:
    """Run a coroutine on a private loop in another thread (safe next to pytest-asyncio)."""
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _admin_url() -> str:
    url = os.environ.get("TEST_DATABASE_ADMIN_URL") or dotenv_values(ROOT / ".env").get(
        "TEST_DATABASE_ADMIN_URL"
    )
    if not url:
        pytest.exit("TEST_DATABASE_ADMIN_URL is not set (see .env.example); DB tests cannot run", 2)
    return url


def _with_database(url: str, name: str) -> str:
    return make_url(url).set(database=name).render_as_string(hide_password=False)


async def _admin(url: str, statement: str) -> None:
    conn = await asyncpg.connect(url.replace("+asyncpg", ""))
    try:
        await conn.execute(statement)
    finally:
        await conn.close()


def alembic_config(url: str) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return config


def migrate(url: str, revision: str = "head") -> None:
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(command.upgrade, alembic_config(url), revision).result()


@pytest.fixture(scope="session")
def admin_url() -> str:
    return _admin_url()


@pytest.fixture(scope="session")
def template_db(admin_url: str) -> Iterator[str]:
    name = f"tmpl_{secrets.token_hex(6)}"
    run_sync(_admin(admin_url, f'CREATE DATABASE "{name}"'))
    try:
        migrate(_with_database(admin_url, name))
        yield name
    finally:
        run_sync(_admin(admin_url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


@pytest.fixture
def database_url(admin_url: str, template_db: str) -> Iterator[str]:
    """A fresh, fully migrated database for one test."""
    name = f"t_{secrets.token_hex(6)}"
    run_sync(_admin(admin_url, f'CREATE DATABASE "{name}" TEMPLATE "{template_db}"'))
    try:
        yield _with_database(admin_url, name)
    finally:
        run_sync(_admin(admin_url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    eng = create_async_engine(database_url, poolclass=NullPool)
    yield eng
    await eng.dispose()


@pytest.fixture
def sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
def make_org(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> Callable[[str], Coroutine[Any, Any, uuid.UUID]]:
    async def _make(slug: str) -> uuid.UUID:
        async with sessionmaker() as session, session.begin():
            org = Organization(name=slug.title(), slug=slug)
            session.add(org)
            await session.flush()
            return org.id

    return _make


@pytest.fixture
def make_user(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> Callable[[str], Coroutine[Any, Any, uuid.UUID]]:
    async def _make(email: str) -> uuid.UUID:
        async with sessionmaker() as session, session.begin():
            user = User(email=email, display_name=email.split("@")[0])
            session.add(user)
            await session.flush()
            return user.id

    return _make
