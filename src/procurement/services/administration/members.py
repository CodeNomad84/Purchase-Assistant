"""Organization member and role administration (tenant-scoped, permission-checked, audited).

Rules enforced here, in application code:
* every operation acts on the caller's own organization (taken from the verified principal);
* all mutations of an organization's membership are serialized by a row lock on the organization,
  so the last-administrator check cannot be raced;
* nobody changes their own roles or membership (no self-escalation, no self-lockout);
* a role carrying administrative permissions can only be granted by a holder of those permissions;
* the last active Organization Admin can be neither deactivated nor stripped of that role;
* deactivating a membership leaves role assignments and the global user record untouched, and
  revoking one role leaves every other role and the membership untouched.
"""

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from procurement.api.deps import Principal
from procurement.core.clock import utcnow
from procurement.core.errors import AppError, ErrorCode
from procurement.models import (
    AuditLog,
    Organization,
    OrganizationMembership,
    Permission,
    Role,
    RolePermission,
    User,
    UserRoleAssignment,
)
from procurement.models.enums import MembershipStatus
from procurement.schemas.administration import (
    InviteMember,
    MemberOut,
    PermissionSummary,
    RoleOut,
    RoleRef,
    RolesOverview,
    UpdateMemberProfile,
)
from procurement.services.administration.catalogue import ADMIN_PERMISSIONS, ORG_ADMIN_KEY

READ = "organization.members.read"
MANAGE = "organization.members.manage"
ASSIGN = "organization.roles.assign"


class MemberAdministration:
    def __init__(self, session: AsyncSession, principal: Principal) -> None:
        self._s = session
        self._p = principal
        self._org = principal.organization_id

    # ------------------------------------------------------------------ reads
    async def list_members(self) -> list[MemberOut]:
        self._p.require(READ)
        return await self._members()

    async def roles_overview(self) -> RolesOverview:
        self._p.require(READ)
        perms = (
            await self._s.execute(
                select(Role.id, Permission.code)
                .join(RolePermission, RolePermission.role_id == Role.id)
                .join(Permission, Permission.id == RolePermission.permission_id)
                .where(Role.organization_id == self._org)
            )
        ).all()
        by_role: dict[uuid.UUID, list[str]] = {}
        for rid, code in perms:
            by_role.setdefault(rid, []).append(code)
        counts = dict(
            (
                await self._s.execute(
                    select(UserRoleAssignment.role_id, func.count())
                    .join(
                        OrganizationMembership,
                        (
                            OrganizationMembership.organization_id
                            == UserRoleAssignment.organization_id
                        )
                        & (OrganizationMembership.user_id == UserRoleAssignment.user_id),
                    )
                    .where(
                        UserRoleAssignment.organization_id == self._org,
                        OrganizationMembership.status == MembershipStatus.ACTIVE,
                    )
                    .group_by(UserRoleAssignment.role_id)
                )
            ).all()
        )
        roles = (
            (
                await self._s.execute(
                    select(Role).where(Role.organization_id == self._org).order_by(Role.name)
                )
            )
            .scalars()
            .all()
        )
        catalogue = (
            await self._s.execute(
                select(Permission.code, Permission.description).order_by(Permission.code)
            )
        ).all()
        return RolesOverview(
            roles=[
                RoleOut(
                    id=r.id,
                    name=r.name,
                    description=r.description,
                    template_key=r.template_key,
                    permissions=sorted(by_role.get(r.id, [])),
                    member_count=int(counts.get(r.id, 0)),
                )
                for r in roles
            ],
            permissions=[PermissionSummary(code=c, description=d) for c, d in catalogue],
        )

    # ------------------------------------------------------------------ writes
    async def invite(self, body: InviteMember) -> MemberOut:
        """Provision a member. The person is pre-registered (no password, no email is sent by
        this system); they sign in through the identity provider and the verified email claims the
        record. An existing global user is attached without being modified."""
        self._p.require(MANAGE)
        role_ids = list(dict.fromkeys(body.role_ids))
        if role_ids:
            self._p.require(ASSIGN)
        await self._lock()
        roles = await self._roles_by_id(role_ids)
        for role_id in role_ids:
            await self._check_grantable(roles[role_id])
        user = (
            await self._s.execute(select(User).where(User.email == body.email))
        ).scalar_one_or_none()
        created_user = user is None
        if user is None:
            user = User(email=body.email, display_name=body.display_name)
            self._s.add(user)
            await self._s.flush()
        elif not user.is_active:
            raise AppError(ErrorCode.MEMBER_CONFLICT, "This person cannot be added.")
        if user.id == self._p.user_id:
            raise AppError(ErrorCode.MEMBER_CONFLICT, "You are already a member.")
        if await self._membership(user.id) is not None:
            raise AppError(ErrorCode.MEMBER_CONFLICT, "This person is already a member.")
        self._s.add(
            OrganizationMembership(
                organization_id=self._org,
                user_id=user.id,
                job_title=body.job_title,
                department=body.department,
                invited_by_user_id=self._p.user_id,
            )
        )
        await self._s.flush()
        for role_id in role_ids:
            self._s.add(
                UserRoleAssignment(
                    organization_id=self._org,
                    user_id=user.id,
                    role_id=role_id,
                    assigned_by_user_id=self._p.user_id,
                )
            )
        self._audit(
            "organization.member.invited",
            user.id,
            {"created_user": created_user, "roles": sorted(r.name for r in roles.values())},
        )
        await self._s.commit()
        return await self._member(user.id)

    async def update_profile(self, user_id: uuid.UUID, body: UpdateMemberProfile) -> MemberOut:
        self._p.require(MANAGE)
        await self._lock()
        membership = await self._require_membership(user_id)
        if (membership.job_title, membership.department) != (body.job_title, body.department):
            before = {"job_title": membership.job_title, "department": membership.department}
            membership.job_title, membership.department = body.job_title, body.department
            self._audit(
                "organization.member.updated",
                user_id,
                {"from": before, "to": body.model_dump()},
            )
            await self._s.commit()
        return await self._member(user_id)

    async def deactivate(self, user_id: uuid.UUID) -> MemberOut:
        self._p.require(MANAGE)
        self._not_self(user_id, "deactivate your own membership")
        await self._lock()
        membership = await self._require_membership(user_id)
        if membership.status is MembershipStatus.ACTIVE:
            if await self._holds_admin(user_id) and await self._active_admin_count() <= 1:
                raise AppError(
                    ErrorCode.LAST_ADMIN, "The last Organization Admin cannot be deactivated."
                )
            membership.status = MembershipStatus.DEACTIVATED
            membership.deactivated_at = utcnow()
            membership.deactivated_by_user_id = self._p.user_id
            self._audit("organization.member.deactivated", user_id, {})
            await self._s.commit()
        return await self._member(user_id)

    async def reactivate(self, user_id: uuid.UUID) -> MemberOut:
        self._p.require(MANAGE)
        await self._lock()
        membership = await self._require_membership(user_id)
        if membership.status is MembershipStatus.DEACTIVATED:
            membership.status = MembershipStatus.ACTIVE
            membership.deactivated_at = None
            membership.deactivated_by_user_id = None
            self._audit("organization.member.reactivated", user_id, {})
            await self._s.commit()
        return await self._member(user_id)

    async def assign_role(self, user_id: uuid.UUID, role_id: uuid.UUID) -> MemberOut:
        self._p.require(ASSIGN)
        self._not_self(user_id, "change your own roles")
        await self._lock()
        membership = await self._require_membership(user_id)
        if membership.status is not MembershipStatus.ACTIVE:
            raise AppError(ErrorCode.MEMBER_CONFLICT, "The member is deactivated.")
        role = (await self._roles_by_id([role_id]))[role_id]
        await self._check_grantable(role)
        exists = (
            await self._s.execute(
                select(UserRoleAssignment.id).where(
                    UserRoleAssignment.organization_id == self._org,
                    UserRoleAssignment.user_id == user_id,
                    UserRoleAssignment.role_id == role_id,
                )
            )
        ).scalar_one_or_none()
        if exists is None:
            self._s.add(
                UserRoleAssignment(
                    organization_id=self._org,
                    user_id=user_id,
                    role_id=role_id,
                    assigned_by_user_id=self._p.user_id,
                )
            )
            self._audit("organization.role.assigned", user_id, {"role": role.name})
            await self._s.commit()
        return await self._member(user_id)

    async def revoke_role(self, user_id: uuid.UUID, role_id: uuid.UUID) -> MemberOut:
        self._p.require(ASSIGN)
        self._not_self(user_id, "change your own roles")
        await self._lock()
        membership = await self._require_membership(user_id)
        role = (await self._roles_by_id([role_id]))[role_id]
        assignment = (
            await self._s.execute(
                select(UserRoleAssignment).where(
                    UserRoleAssignment.organization_id == self._org,
                    UserRoleAssignment.user_id == user_id,
                    UserRoleAssignment.role_id == role_id,
                )
            )
        ).scalar_one_or_none()
        if assignment is not None:
            if (
                role.template_key == ORG_ADMIN_KEY
                and membership.status is MembershipStatus.ACTIVE
                and await self._active_admin_count() <= 1
            ):
                raise AppError(
                    ErrorCode.LAST_ADMIN, "The last Organization Admin role cannot be revoked."
                )
            await self._s.delete(assignment)
            self._audit("organization.role.revoked", user_id, {"role": role.name})
            await self._s.commit()
        return await self._member(user_id)

    # ------------------------------------------------------------------ internals
    async def _lock(self) -> None:
        """Serialize membership mutations for this organization."""
        await self._s.execute(
            select(Organization.id).where(Organization.id == self._org).with_for_update()
        )

    def _not_self(self, user_id: uuid.UUID, what: str) -> None:
        if user_id == self._p.user_id:
            raise AppError(ErrorCode.PRIVILEGE_ESCALATION, f"You cannot {what}.")

    def _audit(self, action: str, user_id: uuid.UUID, details: dict[str, Any]) -> None:
        self._s.add(
            AuditLog(
                organization_id=self._org,
                actor_user_id=self._p.user_id,
                action=action,
                entity_type="user",
                entity_id=user_id,
                details=details,
            )
        )

    async def _membership(self, user_id: uuid.UUID) -> OrganizationMembership | None:
        return (
            await self._s.execute(
                select(OrganizationMembership).where(
                    OrganizationMembership.organization_id == self._org,
                    OrganizationMembership.user_id == user_id,
                )
            )
        ).scalar_one_or_none()

    async def _require_membership(self, user_id: uuid.UUID) -> OrganizationMembership:
        membership = await self._membership(user_id)
        if membership is None:  # also what a user of another tenant looks like
            raise AppError(ErrorCode.NOT_FOUND, "Member not found")
        return membership

    async def _roles_by_id(self, role_ids: list[uuid.UUID]) -> dict[uuid.UUID, Role]:
        if not role_ids:
            return {}
        rows = (
            (
                await self._s.execute(
                    select(Role).where(Role.organization_id == self._org, Role.id.in_(role_ids))
                )
            )
            .scalars()
            .all()
        )
        found = {r.id: r for r in rows}
        if set(role_ids) - set(found):
            raise AppError(ErrorCode.NOT_FOUND, "Role not found")
        return found

    async def _check_grantable(self, role: Role) -> None:
        codes = set(
            (
                await self._s.execute(
                    select(Permission.code)
                    .join(RolePermission, RolePermission.permission_id == Permission.id)
                    .where(RolePermission.role_id == role.id)
                )
            ).scalars()
        )
        missing = (codes & ADMIN_PERMISSIONS) - self._p.permissions
        if missing:
            raise AppError(
                ErrorCode.PRIVILEGE_ESCALATION,
                "You cannot grant a role with permissions you do not hold.",
            )

    async def _holds_admin(self, user_id: uuid.UUID) -> bool:
        return user_id in await self._active_admins()

    async def _active_admins(self) -> set[uuid.UUID]:
        rows = (
            await self._s.execute(
                select(UserRoleAssignment.user_id)
                .join(
                    Role,
                    (Role.organization_id == UserRoleAssignment.organization_id)
                    & (Role.id == UserRoleAssignment.role_id),
                )
                .join(
                    OrganizationMembership,
                    (OrganizationMembership.organization_id == UserRoleAssignment.organization_id)
                    & (OrganizationMembership.user_id == UserRoleAssignment.user_id),
                )
                .join(User, User.id == UserRoleAssignment.user_id)
                .where(
                    UserRoleAssignment.organization_id == self._org,
                    Role.template_key == ORG_ADMIN_KEY,
                    OrganizationMembership.status == MembershipStatus.ACTIVE,
                    User.is_active,
                )
            )
        ).scalars()
        return set(rows)

    async def _active_admin_count(self) -> int:
        return len(await self._active_admins())

    async def _members(self, only: uuid.UUID | None = None) -> list[MemberOut]:
        stmt = (
            select(OrganizationMembership, User)
            .join(User, User.id == OrganizationMembership.user_id)
            .where(OrganizationMembership.organization_id == self._org)
            .order_by(User.display_name, User.email)
        )
        if only is not None:
            stmt = stmt.where(OrganizationMembership.user_id == only)
        members = (await self._s.execute(stmt)).all()
        role_rows = (
            await self._s.execute(
                select(UserRoleAssignment.user_id, Role.id, Role.name)
                .join(
                    Role,
                    (Role.organization_id == UserRoleAssignment.organization_id)
                    & (Role.id == UserRoleAssignment.role_id),
                )
                .where(UserRoleAssignment.organization_id == self._org)
                .order_by(Role.name)
            )
        ).all()
        roles: dict[uuid.UUID, list[RoleRef]] = {}
        for uid, rid, rname in role_rows:
            roles.setdefault(uid, []).append(RoleRef(id=rid, name=rname))
        return [
            MemberOut(
                user_id=u.id,
                email=u.email,
                display_name=u.display_name,
                status=m.status,
                job_title=m.job_title,
                department=m.department,
                roles=roles.get(u.id, []),
                signed_in_before=u.external_subject is not None,
                created_at=m.created_at,
                deactivated_at=m.deactivated_at,
            )
            for m, u in members
        ]

    async def _member(self, user_id: uuid.UUID) -> MemberOut:
        return (await self._members(user_id))[0]
