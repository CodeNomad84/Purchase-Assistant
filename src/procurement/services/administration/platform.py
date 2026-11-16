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
    AdminPasswordResetOut,
    PlatformAdminOut,
    PlatformOrganizationOut,
    ProvisionAdmin,
    ProvisionedOrganizationOut,
    ProvisionOrganization,
    ResetAdminPassword,
)
from procurement.services.administration.catalogue import ORG_ADMIN_KEY, sync_role_templates
from procurement.services.administration.credentials import PasswordManager


class PlatformAdministration:
    def __init__(
        self, session: AsyncSession, actor: PlatformActor, passwords: PasswordManager | None = None
    ) -> None:
        self._s = session
        self._a = actor
        self._passwords = passwords

    async def list_organizations(self) -> list[PlatformOrganizationOut]:
        orgs = (
            (await self._s.execute(select(Organization).order_by(Organization.name)))
            .scalars()
            .all()
        )
        return [await self._out(o) for o in orgs]

    async def provision(self, body: ProvisionOrganization) -> ProvisionedOrganizationOut:
        if body.first_admin_password is not None and not self._pm_available:
            raise AppError(
                ErrorCode.CAPABILITY_DISABLED,
                "Password management is not configured for this deployment.",
            )
        org = Organization(name=body.name, slug=body.slug)
        self._s.add(org)
        try:
            await self._s.flush()
        except IntegrityError as exc:
            await self._s.rollback()
            raise AppError(
                ErrorCode.ORGANIZATION_CONFLICT, "An organization with that slug exists."
            ) from exc
        owner = await self._grant_first_admin(org, body.first_admin_email, body.first_admin_name)
        initial_password: str | None = None
        if self._pm_available:
            initial_password = await self._pm.set_initial_password(
                email=owner.email,
                display_name=owner.display_name,
                password=body.first_admin_password,
            )
        self._record(org, "platform.organization.provisioned", {"slug": org.slug})
        await self._s.commit()
        return await self._out(org, initial_admin_password=initial_password)

    async def add_admin(
        self, organization_id: uuid.UUID, body: ProvisionAdmin
    ) -> ProvisionedOrganizationOut:
        """Provision (or recover) an Organization Admin explicitly, e.g. after a lockout."""
        if body.password is not None and not self._pm_available:
            raise AppError(
                ErrorCode.CAPABILITY_DISABLED,
                "Password management is not configured for this deployment.",
            )
        org = await self._org(organization_id)
        user = await self._grant_first_admin(org, body.email, body.display_name)
        initial_password: str | None = None
        if self._pm_available:
            initial_password = await self._pm.set_initial_password(
                email=user.email, display_name=user.display_name, password=body.password
            )
        self._record(org, "platform.organization.admin_provisioned", {})
        await self._s.commit()
        return await self._out(org, initial_admin_password=initial_password)

    async def list_admins(self, organization_id: uuid.UUID) -> list[PlatformAdminOut]:
        await self._org(organization_id)
        return [
            PlatformAdminOut(
                user_id=u.id,
                email=u.email,
                display_name=u.display_name,
                signed_in_before=u.identity_provider is not None,
            )
            for u in await self._admins(organization_id)
        ]

    async def reset_admin_password(
        self, organization_id: uuid.UUID, body: ResetAdminPassword
    ) -> AdminPasswordResetOut:
        """Set a temporary password or issue a single-use link for one of the org's admins."""
        org = await self._org(organization_id)
        admins = await self._admins(org.id)
        if body.email is not None:
            target = next((u for u in admins if u.email == body.email), None)
            if target is None:
                raise AppError(
                    ErrorCode.NOT_FOUND, "No active administrator with that e-mail address."
                )
        elif len(admins) == 1:
            target = admins[0]
        elif not admins:
            raise AppError(ErrorCode.NOT_FOUND, "Organization has no active administrator.")
        else:
            raise AppError(
                ErrorCode.VALIDATION_FAILED,
                "Organization has several administrators: specify the e-mail address.",
            )
        if body.mode == "link":
            url, expires_at = await self._pm.issue_link(
                user_id=target.id, email=target.email, organization_id=org.id
            )
            self._record(org, "platform.organization.admin_password_reset", {"mode": "link"})
            await self._s.commit()
            return AdminPasswordResetOut(
                mode="link",
                email=target.email,
                reset_url=url,
                expires_at=expires_at,
            )
        temporary = await self._pm.set_initial_password(
            email=target.email, display_name=target.display_name, password=body.password
        )
        self._record(org, "platform.organization.admin_password_reset", {"mode": "temporary"})
        await self._s.commit()
        return AdminPasswordResetOut(
            mode="temporary", email=target.email, temporary_password=temporary
        )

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
    @property
    def _pm_available(self) -> bool:
        return self._passwords is not None and self._passwords.available

    @property
    def _pm(self) -> PasswordManager:
        if self._passwords is None:
            raise AppError(
                ErrorCode.CAPABILITY_DISABLED,
                "Password management is not configured for this deployment.",
            )
        return self._passwords

    async def _admins(self, organization_id: uuid.UUID) -> list[User]:
        """Active members holding the Organization Admin template role, e-mail ordered."""
        return list(
            (
                await self._s.execute(
                    select(User)
                    .join(
                        OrganizationMembership,
                        (OrganizationMembership.user_id == User.id)
                        & (OrganizationMembership.organization_id == organization_id),
                    )
                    .join(
                        UserRoleAssignment,
                        (UserRoleAssignment.user_id == User.id)
                        & (UserRoleAssignment.organization_id == organization_id),
                    )
                    .join(
                        Role,
                        (Role.id == UserRoleAssignment.role_id)
                        & (Role.organization_id == organization_id),
                    )
                    .where(
                        OrganizationMembership.status == MembershipStatus.ACTIVE,
                        Role.template_key == ORG_ADMIN_KEY,
                        User.is_active,
                    )
                    .distinct()
                    .order_by(User.email)
                )
            )
            .scalars()
            .all()
        )

    async def _org(self, organization_id: uuid.UUID) -> Organization:
        org = (
            await self._s.execute(
                select(Organization).where(Organization.id == organization_id).with_for_update()
            )
        ).scalar_one_or_none()
        if org is None:
            raise AppError(ErrorCode.NOT_FOUND, "Organization not found")
        return org

    async def _grant_first_admin(self, org: Organization, email: str, name: str) -> User:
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
        return user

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

    async def _out(
        self, org: Organization, *, initial_admin_password: str | None = None
    ) -> ProvisionedOrganizationOut:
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
        return ProvisionedOrganizationOut(
            id=org.id,
            name=org.name,
            slug=org.slug,
            status=org.status,
            active_members=int(members),
            active_admins=int(admins),
            created_at=org.created_at,
            initial_admin_password=initial_admin_password,
        )
