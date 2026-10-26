"""Request dependencies: database session and the authenticated principal.

Authentication, strongest first:

1. A server-side session established by the OIDC login flow (HttpOnly cookie). When a session
   cookie is present it is the ONLY identity considered: an invalid or expired cookie is a 401 and
   ``X-Dev-User`` is never consulted, so the dev header cannot override a verified identity.
   State-changing requests additionally need the session's CSRF token (and a trusted Origin).
2. DEVELOPMENT ONLY: ``X-Dev-User`` naming a seeded user. ``Settings`` refuses to enable it in
   staging/production or together with OIDC, and it is honoured only for loopback clients.

The organization is always derived from live server-side membership (the session stores the
user's *selection*, re-validated on every request), never from client-supplied data.
"""

import hmac
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Annotated, Literal

from fastapi import Depends, Header, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from procurement.core.config import Settings
from procurement.core.errors import AppError, ErrorCode
from procurement.models import (
    AuthSession,
    Organization,
    OrganizationMembership,
    Permission,
    PlatformAdmin,
    Role,
    RolePermission,
    User,
    UserRoleAssignment,
)
from procurement.models.enums import MembershipStatus, OrganizationStatus
from procurement.services.auth.sessions import cookie_name, load_session

DEV_USER_HEADER = "X-Dev-User"
CSRF_HEADER = "X-CSRF-Token"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})


@dataclass(frozen=True)
class Principal:
    user_id: uuid.UUID
    email: str
    display_name: str
    organization_id: uuid.UUID
    organization_name: str
    roles: frozenset[str]
    permissions: frozenset[str]
    auth_mode: Literal["session", "development"] = "development"

    def require(self, permission: str) -> None:
        if permission not in self.permissions:
            raise AppError(ErrorCode.FORBIDDEN, f"Missing permission: {permission}")


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    maker: async_sessionmaker[AsyncSession] = request.app.state.sessionmaker
    async with maker() as session:
        yield session


SessionDep = Annotated[AsyncSession, Depends(get_session)]


@dataclass(frozen=True)
class Membership:
    organization_id: uuid.UUID
    organization_name: str
    roles: frozenset[str]
    permissions: frozenset[str]


async def load_memberships(
    session: AsyncSession, user_id: uuid.UUID
) -> dict[uuid.UUID, Membership]:
    """Live roles/permissions per organization.

    Only ACTIVE memberships in ACTIVE organizations count; a member with no roles is still a
    member (with no permissions)."""
    rows = (
        await session.execute(
            select(Organization.id, Organization.name, Role.name, Permission.code)
            .select_from(OrganizationMembership)
            .join(Organization, Organization.id == OrganizationMembership.organization_id)
            .outerjoin(
                UserRoleAssignment,
                (UserRoleAssignment.organization_id == OrganizationMembership.organization_id)
                & (UserRoleAssignment.user_id == OrganizationMembership.user_id),
            )
            .outerjoin(
                Role,
                (Role.organization_id == UserRoleAssignment.organization_id)
                & (Role.id == UserRoleAssignment.role_id),
            )
            .outerjoin(RolePermission, RolePermission.role_id == Role.id)
            .outerjoin(Permission, Permission.id == RolePermission.permission_id)
            .where(OrganizationMembership.user_id == user_id)
            .where(OrganizationMembership.status == MembershipStatus.ACTIVE)
            .where(Organization.status == OrganizationStatus.ACTIVE)
        )
    ).all()
    grouped: dict[uuid.UUID, tuple[str, set[str], set[str]]] = {}
    for org_id, org_name, role, perm in rows:
        _, roles, perms = grouped.setdefault(org_id, (org_name, set(), set()))
        if role is not None:
            roles.add(role)
        if perm is not None:
            perms.add(perm)
    return {
        oid: Membership(oid, name, frozenset(r), frozenset(p))
        for oid, (name, r, p) in grouped.items()
    }


def _principal(
    user: User, member: Membership, mode: Literal["session", "development"]
) -> Principal:
    return Principal(
        user_id=user.id,
        email=user.email,
        display_name=user.display_name,
        organization_id=member.organization_id,
        organization_name=member.organization_name,
        roles=member.roles,
        permissions=member.permissions,
        auth_mode=mode,
    )


def _check_csrf(request: Request, settings: Settings, expected: str) -> None:
    origin = request.headers.get("origin")
    if origin is not None and origin not in settings.cors_origins:
        raise AppError(ErrorCode.CSRF_FAILED, "Request origin is not allowed")
    supplied = request.headers.get(CSRF_HEADER, "")
    if not supplied or not hmac.compare_digest(supplied, expected):
        raise AppError(ErrorCode.CSRF_FAILED, "Missing or invalid CSRF token")


async def get_session_identity(
    request: Request, session: AsyncSession, *, enforce_csrf: bool = True
) -> tuple[User, AuthSession] | None:
    """The verified (user, session) behind the cookie, ``None`` if there is no cookie.

    A present-but-invalid cookie raises 401 rather than returning ``None`` (fail closed)."""
    settings: Settings = request.app.state.settings
    token = request.cookies.get(cookie_name(settings))
    if not token:
        return None
    auth = await load_session(session, settings, token)
    if auth is None:
        raise AppError(ErrorCode.UNAUTHENTICATED, "Session expired or invalid")
    user = (
        await session.execute(select(User).where(User.id == auth.user_id, User.is_active))
    ).scalar_one_or_none()
    if user is None:
        raise AppError(ErrorCode.UNAUTHENTICATED, "Session expired or invalid")
    if enforce_csrf and request.method not in SAFE_METHODS:
        _check_csrf(request, settings, auth.csrf_token)
    return user, auth


async def get_principal(
    request: Request,
    session: SessionDep,
    x_dev_user: Annotated[str | None, Header()] = None,
) -> Principal:
    settings: Settings = request.app.state.settings
    identity = await get_session_identity(request, session)
    if identity is not None:
        user, auth = identity
        members = await load_memberships(session, user.id)
        if not members:
            raise AppError(ErrorCode.FORBIDDEN, "User has no organization membership")
        if auth.organization_id is not None:
            member = members.get(auth.organization_id)
            if member is None:  # membership removed since selection
                raise AppError(ErrorCode.FORBIDDEN, "No access to the selected organization")
        elif len(members) == 1:
            member = next(iter(members.values()))
        else:
            raise AppError(ErrorCode.AMBIGUOUS_ORGANIZATION, "Select an organization")
        return _principal(user, member, "session")

    if not settings.dev_auth_enabled:
        raise AppError(ErrorCode.UNAUTHENTICATED, "Authentication required")
    client = request.client.host if request.client else ""
    if not x_dev_user or client not in LOOPBACK_HOSTS:
        raise AppError(ErrorCode.UNAUTHENTICATED, "Authentication required")
    dev_user = (
        await session.execute(
            select(User).where(User.email == x_dev_user.strip().lower(), User.is_active)
        )
    ).scalar_one_or_none()
    if dev_user is None:
        raise AppError(ErrorCode.UNAUTHENTICATED, "Unknown user")
    members = await load_memberships(session, dev_user.id)
    if not members:
        raise AppError(ErrorCode.FORBIDDEN, "User has no organization membership")
    if len(members) > 1:
        raise AppError(ErrorCode.AMBIGUOUS_ORGANIZATION, "Organization selection not supported")
    return _principal(dev_user, next(iter(members.values())), "development")


PrincipalDep = Annotated[Principal, Depends(get_principal)]


@dataclass(frozen=True)
class PlatformActor:
    user_id: uuid.UUID
    email: str
    display_name: str


async def get_platform_admin(
    request: Request,
    session: SessionDep,
    x_dev_user: Annotated[str | None, Header()] = None,
) -> PlatformActor:
    """Platform operator identity. Independent of organization membership and of tenant roles:
    only a row in ``platform_admins`` qualifies. It grants no access to tenant commercial data
    (those routes depend on ``get_principal``, which needs an organization membership)."""
    settings: Settings = request.app.state.settings
    user: User | None
    identity = await get_session_identity(request, session)
    if identity is not None:
        user = identity[0]
    else:
        client = request.client.host if request.client else ""
        if not settings.dev_auth_enabled or not x_dev_user or client not in LOOPBACK_HOSTS:
            raise AppError(ErrorCode.UNAUTHENTICATED, "Authentication required")
        user = (
            await session.execute(
                select(User).where(User.email == x_dev_user.strip().lower(), User.is_active)
            )
        ).scalar_one_or_none()
        if user is None:
            raise AppError(ErrorCode.UNAUTHENTICATED, "Unknown user")
    is_admin = (
        await session.execute(select(PlatformAdmin.user_id).where(PlatformAdmin.user_id == user.id))
    ).scalar_one_or_none()
    if is_admin is None:
        raise AppError(ErrorCode.FORBIDDEN, "Platform administrator access required")
    return PlatformActor(user.id, user.email, user.display_name)


PlatformAdminDep = Annotated[PlatformActor, Depends(get_platform_admin)]
