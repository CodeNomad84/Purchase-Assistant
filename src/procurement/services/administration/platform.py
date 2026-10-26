"""Platform administration: customer organization lifecycle and first-administrator bootstrap.

Platform administrators are independent of tenant roles and can reach organization METADATA only
(name, status, member counts). They have no route to any organization's commercial data. The first
administrator of an organization is named explicitly by the platform operator; it is never
whoever signs in first.
"""

import uuid

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from procurement.api.deps import PlatformActor
from procurement.core.errors import AppError, ErrorCode
from procurement.models import (
    AuditLog,
    Organization,
    OrganizationMembership,
    PlatformAuditEvent,
    Role,
    User,
    UserRoleAssignment,
)
from procurement.models.enums import MembershipStatus, OrganizationStatus
from procurement.schemas.administration import (
    PlatformOrganizationOut,
    ProvisionAdmin,
    ProvisionOrganization,
)
from procurement.services.administration.catalogue import ORG_ADMIN_KEY, sync_role_templates


class PlatformAdministration:
    def __init__(self, session: AsyncSession, actor: PlatformActor) -> None:
        self._s = session
        self._a = actor

    async def list_organizations(self) -> list[PlatformOrganizationOut]:
        orgs = (
            (await self._s.execute(select(Organization).order_by(Organization.name)))
            .scalars()
            .all()
        )
        return [await self._out(o) for o in orgs]

    async def provision(self, body: ProvisionOrganization) -> PlatformOrganizationOut:
        org = Organization(name=body.name, slug=body.slug)
        self._s.add(org)
        try:
            await self._s.flush()
        except IntegrityError as exc:
            await self._s.rollback()
            raise AppError(
                ErrorCode.ORGANIZATION_CONFLICT, "An organization with that slug exists."
            ) from exc
        await self._grant_first_admin(org, body.first_admin_email, body.first_admin_name)
        self._record(org, "platform.organization.provisioned", {"slug": org.slug})
        await self._s.commit()
        return await self._out(org)

    async def add_admin(
        self, organization_id: uuid.UUID, body: ProvisionAdmin
    ) -> PlatformOrganizationOut:
        """Provision (or recover) an Organization Admin explicitly, e.g. after a lockout."""
        org = await self._org(organization_id)
        await self._grant_first_admin(org, body.email, body.display_name)
        self._record(org, "platform.organization.admin_provisioned", {})
        await self._s.commit()
        return await self._out(org)

    async def set_status(
        self, organization_id: uuid.UUID, status: OrganizationStatus
    ) -> PlatformOrganizationOut:
        org = await self._org(organization_id)
        if org.status is not status:
            before = org.status
            org.status = status
            self._record(
                org,
                "platform.organization.status_changed",
                {"from": before.value, "to": status.value},
            )
            await self._s.commit()
        return await self._out(org)

    # ------------------------------------------------------------------ internals
    async def _org(self, organization_id: uuid.UUID) -> Organization:
        org = (
            await self._s.execute(
                select(Organization).where(Organization.id == organization_id).with_for_update()
            )
        ).scalar_one_or_none()
        if org is None:
            raise AppError(ErrorCode.NOT_FOUND, "Organization not found")
        return org

    async def _grant_first_admin(self, org: Organization, email: str, name: str) -> None:
        roles = await sync_role_templates(self._s, org.id)
        admin_role = next(r for r in roles if r.template_key == ORG_ADMIN_KEY)
        user = (await self._s.execute(select(User).where(User.email == email))).scalar_one_or_none()
        if user is None:
            user = User(email=email, display_name=name)
            self._s.add(user)
            await self._s.flush()
        elif not user.is_active:
            raise AppError(ErrorCode.MEMBER_CONFLICT, "That user account is disabled.")
        membership = (
            await self._s.execute(
                select(OrganizationMembership).where(
                    OrganizationMembership.organization_id == org.id,
                    OrganizationMembership.user_id == user.id,
                )
            )
        ).scalar_one_or_none()
        if membership is None:
            self._s.add(OrganizationMembership(organization_id=org.id, user_id=user.id))
            await self._s.flush()
        elif membership.status is not MembershipStatus.ACTIVE:
            membership.status = MembershipStatus.ACTIVE
            membership.deactivated_at = None
            membership.deactivated_by_user_id = None
        has_role = (
            await self._s.execute(
                select(UserRoleAssignment.id).where(
                    UserRoleAssignment.organization_id == org.id,
                    UserRoleAssignment.user_id == user.id,
                    UserRoleAssignment.role_id == admin_role.id,
                )
            )
        ).scalar_one_or_none()
        if has_role is None:
            self._s.add(
                UserRoleAssignment(organization_id=org.id, user_id=user.id, role_id=admin_role.id)
            )

    def _record(self, org: Organization, action: str, details: dict[str, object]) -> None:
        self._s.add(
            AuditLog(
                organization_id=org.id,
                actor_user_id=self._a.user_id,
                action=action,
                entity_type="organization",
                entity_id=org.id,
                details=details,
            )
        )
        self._s.add(
            PlatformAuditEvent(
                actor_user_id=self._a.user_id,
                action=action,
                target_type="organization",
                target_id=org.id,
                details=details,
            )
        )

    async def _out(self, org: Organization) -> PlatformOrganizationOut:
        members = (
            await self._s.execute(
                select(func.count())
                .select_from(OrganizationMembership)
                .where(
                    OrganizationMembership.organization_id == org.id,
                    OrganizationMembership.status == MembershipStatus.ACTIVE,
                )
            )
        ).scalar_one()
        admins = (
            await self._s.execute(
                select(func.count(func.distinct(UserRoleAssignment.user_id)))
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
                .where(
                    UserRoleAssignment.organization_id == org.id,
                    Role.template_key == ORG_ADMIN_KEY,
                    OrganizationMembership.status == MembershipStatus.ACTIVE,
                )
            )
        ).scalar_one()
        return PlatformOrganizationOut(
            id=org.id,
            name=org.name,
            slug=org.slug,
            status=org.status,
            active_members=int(members),
            active_admins=int(admins),
            created_at=org.created_at,
        )
