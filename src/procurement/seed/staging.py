"""Staging-only demo identities.

The local demo seed creates the Organization Admin plus procurement users, but no user that can
send customer quotations. This module adds one pre-provisioned Sales Manager so the customer-quote
flow is demonstrable behind the bundled Dex identity provider:

    python -m procurement.seed.staging

It is idempotent and safe to re-run. Nothing here runs during the ordinary local seed.
"""

import asyncio
import logging
import uuid

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from procurement.core.config import get_settings
from procurement.core.logging import configure_logging
from procurement.db.session import create_engine, create_sessionmaker
from procurement.models import (
    Organization,
    OrganizationMembership,
    Role,
    RolePermission,
    User,
    UserRoleAssignment,
)
from procurement.seed import data
from procurement.seed.run import seed, sid
from procurement.services.administration.catalogue import ensure_permissions

logger = logging.getLogger(__name__)

SALES_EMAIL = "sales@demo.example"
SALES_NAME = "Sam Sales (Sales Manager)"
SALES_ROLE_NAME = "Sales Manager (DEMO)"
SALES_ROLE_DESCRIPTION = "Prepares and sends customer quotations. Staging demo only."
SALES_PERMISSIONS = (
    "catalog.read",
    "customer.read",
    "customer.manage",
    "customer_quote.read",
    "customer_quote.manage",
    "customer_quote.send",
    "quote.read",
)


async def ensure_staging_identities(session: AsyncSession) -> uuid.UUID:
    """Create (or repair) the staging Sales Manager role, membership and assignment."""
    org = (
        await session.execute(select(Organization).where(Organization.slug == data.ORG_SLUG))
    ).scalar_one_or_none()
    if org is None:
        raise RuntimeError(
            f"organization {data.ORG_SLUG!r} is missing; run `python -m procurement.seed` first"
        )

    permission_ids = await ensure_permissions(session)
    role = (
        await session.execute(
            select(Role).where(
                Role.organization_id == org.id,
                Role.name == SALES_ROLE_NAME,
            )
        )
    ).scalar_one_or_none()
    if role is None:
        role = Role(
            organization_id=org.id,
            name=SALES_ROLE_NAME,
            description=SALES_ROLE_DESCRIPTION,
            template_key=None,
        )
        session.add(role)
        await session.flush()

    await session.execute(
        pg_insert(RolePermission)
        .values(
            [
                {"role_id": role.id, "permission_id": permission_ids[code]}
                for code in SALES_PERMISSIONS
            ]
        )
        .on_conflict_do_nothing()
    )

    user = (
        await session.execute(select(User).where(User.email == SALES_EMAIL))
    ).scalar_one_or_none()
    if user is None:
        user = User(id=sid("user", SALES_EMAIL), email=SALES_EMAIL, display_name=SALES_NAME)
        session.add(user)
        await session.flush()

    membership = (
        await session.execute(
            select(OrganizationMembership.id).where(
                OrganizationMembership.organization_id == org.id,
                OrganizationMembership.user_id == user.id,
            )
        )
    ).first()
    if membership is None:
        session.add(OrganizationMembership(organization_id=org.id, user_id=user.id))
        await session.flush()

    assignment = (
        await session.execute(
            select(UserRoleAssignment.id).where(
                UserRoleAssignment.organization_id == org.id,
                UserRoleAssignment.user_id == user.id,
                UserRoleAssignment.role_id == role.id,
            )
        )
    ).first()
    if assignment is None:
        session.add(UserRoleAssignment(organization_id=org.id, user_id=user.id, role_id=role.id))
        await session.flush()

    logger.info("staging sales identity ready", extra={"email": SALES_EMAIL})
    return user.id


async def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)
    engine = create_engine(settings)
    try:
        async with create_sessionmaker(engine)() as session, session.begin():
            created = await seed(session)
            await ensure_staging_identities(session)
    finally:
        await engine.dispose()
    print(
        "Demo data and staging identities ready."
        if created
        else "Demo data already present; staging identities ensured."
    )


if __name__ == "__main__":
    asyncio.run(main())
