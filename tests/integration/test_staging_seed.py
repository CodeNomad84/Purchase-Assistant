"""Staging-only demo identity: one Sales Manager, provisioned once and repaired if damaged.

`python -m procurement.seed.staging` is what `scripts/staging-seed.sh` runs on the demo host. It
must be safe to re-run after a partial seed and must never duplicate the user, membership, role or
assignment (the demo UI would otherwise show two "sales" people).
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from procurement.models import (
    Organization,
    OrganizationMembership,
    Permission,
    Role,
    RolePermission,
    User,
    UserRoleAssignment,
)
from procurement.seed import data, staging
from procurement.seed.run import seed


@pytest.fixture
async def seeded(sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    async with sessionmaker() as session, session.begin():
        assert await seed(session) is True


@pytest.fixture
async def provisioned(
    sessionmaker: async_sessionmaker[AsyncSession], seeded: None
) -> AsyncIterator[None]:
    async with sessionmaker() as session, session.begin():
        await staging.ensure_staging_identities(session)
    async with sessionmaker() as session, session.begin():
        await staging.ensure_staging_identities(session)
    yield


async def _count(sessionmaker: async_sessionmaker[AsyncSession], statement: object) -> int:
    async with sessionmaker() as session:
        return int((await session.execute(statement)).scalar_one())


async def test_provisions_exactly_one_sales_manager(
    sessionmaker: async_sessionmaker[AsyncSession], provisioned: None
) -> None:
    async with sessionmaker() as session:
        org_id = (
            await session.execute(
                select(Organization.id).where(Organization.slug == data.ORG_SLUG)
            )
        ).scalar_one()
        user = (
            await session.execute(select(User).where(User.email == staging.SALES_EMAIL))
        ).scalar_one()
        role = (
            await session.execute(
                select(Role).where(
                    Role.organization_id == org_id, Role.name == staging.SALES_ROLE_NAME
                )
            )
        ).scalar_one()

        assert role.template_key is None  # a staging-only role, not a catalogue template
        permission_codes = set(
            (
                await session.execute(
                    select(Permission.code)
                    .join(RolePermission, RolePermission.permission_id == Permission.id)
                    .where(RolePermission.role_id == role.id)
                )
            )
            .scalars()
            .all()
        )
        assert permission_codes == set(staging.SALES_PERMISSIONS)

    assert (
        await _count(
            sessionmaker,
            select(func.count()).select_from(User).where(User.email == staging.SALES_EMAIL),
        )
        == 1
    )
    assert (
        await _count(
            sessionmaker,
            select(func.count())
            .select_from(OrganizationMembership)
            .where(
                OrganizationMembership.organization_id == org_id,
                OrganizationMembership.user_id == user.id,
            ),
        )
        == 1
    )
    assert (
        await _count(
            sessionmaker,
            select(func.count())
            .select_from(UserRoleAssignment)
            .where(
                UserRoleAssignment.organization_id == org_id,
                UserRoleAssignment.user_id == user.id,
                UserRoleAssignment.role_id == role.id,
            ),
        )
        == 1
    )
    # The Dex staticPasswords admin must already exist; staging only adds the sales identity.
    assert (
        await _count(
            sessionmaker,
            select(func.count()).select_from(User).where(User.email == data.ADMIN_USER[0]),
        )
        == 1
    )


async def test_repairs_a_removed_assignment_and_permission(
    sessionmaker: async_sessionmaker[AsyncSession], provisioned: None
) -> None:
    async with sessionmaker() as session, session.begin():
        org_id = (
            await session.execute(
                select(Organization.id).where(Organization.slug == data.ORG_SLUG)
            )
        ).scalar_one()
        user_id = (
            await session.execute(select(User.id).where(User.email == staging.SALES_EMAIL))
        ).scalar_one()
        role_id = (
            await session.execute(
                select(Role.id).where(
                    Role.organization_id == org_id, Role.name == staging.SALES_ROLE_NAME
                )
            )
        ).scalar_one()
        send_permission_id = (
            await session.execute(
                select(Permission.id).where(Permission.code == "customer_quote.send")
            )
        ).scalar_one()

        await session.execute(
            delete(UserRoleAssignment).where(
                UserRoleAssignment.organization_id == org_id,
                UserRoleAssignment.user_id == user_id,
                UserRoleAssignment.role_id == role_id,
            )
        )
        await session.execute(
            delete(RolePermission).where(
                RolePermission.role_id == role_id,
                RolePermission.permission_id == send_permission_id,
            )
        )

    async with sessionmaker() as session, session.begin():
        await staging.ensure_staging_identities(session)

    assert (
        await _count(
            sessionmaker,
            select(func.count())
            .select_from(UserRoleAssignment)
            .where(
                UserRoleAssignment.organization_id == org_id,
                UserRoleAssignment.user_id == user_id,
                UserRoleAssignment.role_id == role_id,
            ),
        )
        == 1
    )
    assert (
        await _count(
            sessionmaker,
            select(func.count())
            .select_from(RolePermission)
            .where(
                RolePermission.role_id == role_id,
                RolePermission.permission_id == send_permission_id,
            ),
        )
        == 1
    )
