"""Request dependencies: database session and the authenticated principal.

DEVELOPMENT AUTH: the caller names a seeded user in the ``X-Dev-User`` header. There is no
credential, so this is only acceptable on a developer machine; ``Settings`` refuses to enable
it in staging/production. Replace with a real identity provider (OIDC) before any deployment.
The organization is always derived from the user's stored membership, never from the client.
"""

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Header, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from procurement.core.config import Settings
from procurement.core.errors import AppError, ErrorCode
from procurement.models import (
    Organization,
    Permission,
    Role,
    RolePermission,
    User,
    UserRoleAssignment,
)

DEV_USER_HEADER = "X-Dev-User"


@dataclass(frozen=True)
class Principal:
    user_id: uuid.UUID
    email: str
    display_name: str
    organization_id: uuid.UUID
    organization_name: str
    roles: frozenset[str]
    permissions: frozenset[str]

    def require(self, permission: str) -> None:
        if permission not in self.permissions:
            raise AppError(ErrorCode.FORBIDDEN, f"Missing permission: {permission}")


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    maker: async_sessionmaker[AsyncSession] = request.app.state.sessionmaker
    async with maker() as session:
        yield session


SessionDep = Annotated[AsyncSession, Depends(get_session)]


async def get_principal(
    request: Request,
    session: SessionDep,
    x_dev_user: Annotated[str | None, Header()] = None,
) -> Principal:
    settings: Settings = request.app.state.settings
    if not settings.dev_auth_enabled:
        raise AppError(ErrorCode.UNAUTHENTICATED, "No authentication mechanism is configured")
    if not x_dev_user:
        raise AppError(ErrorCode.UNAUTHENTICATED, f"Missing {DEV_USER_HEADER} header")
    user = (
        await session.execute(
            select(User).where(User.email == x_dev_user.strip().lower(), User.is_active)
        )
    ).scalar_one_or_none()
    if user is None:
        raise AppError(ErrorCode.UNAUTHENTICATED, "Unknown user")

    rows = (
        await session.execute(
            select(Organization.id, Organization.name, Role.name, Permission.code)
            .select_from(UserRoleAssignment)
            .join(Organization, Organization.id == UserRoleAssignment.organization_id)
            .join(
                Role,
                (Role.organization_id == UserRoleAssignment.organization_id)
                & (Role.id == UserRoleAssignment.role_id),
            )
            .outerjoin(RolePermission, RolePermission.role_id == Role.id)
            .outerjoin(Permission, Permission.id == RolePermission.permission_id)
            .where(UserRoleAssignment.user_id == user.id)
        )
    ).all()
    orgs = {(r[0], r[1]) for r in rows}
    if not orgs:
        raise AppError(ErrorCode.FORBIDDEN, "User has no organization membership")
    if len(orgs) > 1:
        raise AppError(ErrorCode.AMBIGUOUS_ORGANIZATION, "Organization selection not supported")
    org_id, org_name = next(iter(orgs))
    return Principal(
        user_id=user.id,
        email=user.email,
        display_name=user.display_name,
        organization_id=org_id,
        organization_name=org_name,
        roles=frozenset(r[2] for r in rows),
        permissions=frozenset(r[3] for r in rows if r[3] is not None),
    )


PrincipalDep = Annotated[Principal, Depends(get_principal)]
