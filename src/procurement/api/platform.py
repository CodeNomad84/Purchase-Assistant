"""Platform administration API (organization lifecycle, admin credentials, backups).

Every route depends on :func:`get_platform_admin`; none of them can read tenant commercial data.
Password and backup operations are capability-gated: a deployment that has not configured a Dex
password database or bundled ``pg_dump`` answers ``CAPABILITY_DISABLED`` rather than faking success.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from procurement.api.deps import PlatformAdminDep, SessionDep
from procurement.models import PlatformAuditEvent
from procurement.models.enums import OrganizationStatus
from procurement.schemas.administration import (
    AdminPasswordResetOut,
    BackupOut,
    PlatformAdminOut,
    PlatformOrganizationOut,
    ProvisionAdmin,
    ProvisionedOrganizationOut,
    ProvisionOrganization,
    ResetAdminPassword,
    SetOrganizationStatus,
)
from procurement.services.administration.backups import BackupService
from procurement.services.administration.credentials import PasswordManager
from procurement.services.administration.platform import PlatformAdministration

router = APIRouter(prefix="/api/v1/platform", tags=["platform"])


async def get_platform_service(
    request: Request, actor: PlatformAdminDep, session: SessionDep
) -> PlatformAdministration:
    settings = request.app.state.settings
    passwords = PasswordManager(
        session,
        actor,
        request.app.state.password_store,
        web_base_url=settings.web_base_url,
        ttl_minutes=settings.password_reset_ttl_minutes,
    )
    return PlatformAdministration(session, actor, passwords)


ServiceDep = Annotated[PlatformAdministration, Depends(get_platform_service)]


def get_backup_service(request: Request) -> BackupService:
    backups: BackupService = request.app.state.backups
    return backups


BackupDep = Annotated[BackupService, Depends(get_backup_service)]


@router.get("/organizations", response_model=list[PlatformOrganizationOut])
async def list_organizations(service: ServiceDep) -> list[PlatformOrganizationOut]:
    return await service.list_organizations()


@router.post("/organizations", response_model=ProvisionedOrganizationOut, status_code=201)
async def provision_organization(
    body: ProvisionOrganization, service: ServiceDep
) -> ProvisionedOrganizationOut:
    return await service.provision(body)


@router.get("/organizations/{organization_id}/admins", response_model=list[PlatformAdminOut])
async def list_admins(organization_id: uuid.UUID, service: ServiceDep) -> list[PlatformAdminOut]:
    return await service.list_admins(organization_id)


@router.post(
    "/organizations/{organization_id}/admins",
    response_model=ProvisionedOrganizationOut,
)
async def provision_admin(
    organization_id: uuid.UUID, body: ProvisionAdmin, service: ServiceDep
) -> ProvisionedOrganizationOut:
    return await service.add_admin(organization_id, body)


@router.patch("/organizations/{organization_id}/status", response_model=PlatformOrganizationOut)
async def set_organization_status(
    organization_id: uuid.UUID, body: SetOrganizationStatus, service: ServiceDep
) -> PlatformOrganizationOut:
    return await service.set_status(organization_id, body.status)


@router.post("/organizations/{organization_id}/suspend", response_model=PlatformOrganizationOut)
async def suspend_organization(
    organization_id: uuid.UUID, service: ServiceDep
) -> PlatformOrganizationOut:
    return await service.set_status(organization_id, OrganizationStatus.SUSPENDED)


@router.post("/organizations/{organization_id}/activate", response_model=PlatformOrganizationOut)
async def activate_organization(
    organization_id: uuid.UUID, service: ServiceDep
) -> PlatformOrganizationOut:
    return await service.set_status(organization_id, OrganizationStatus.ACTIVE)


@router.post(
    "/organizations/{organization_id}/reset-admin-password",
    response_model=AdminPasswordResetOut,
)
async def reset_admin_password(
    organization_id: uuid.UUID, body: ResetAdminPassword, service: ServiceDep
) -> AdminPasswordResetOut:
    """Set a temporary password (returned once) or issue a single-use reset link."""
    return await service.reset_admin_password(organization_id, body)


@router.get("/backups", response_model=list[BackupOut])
async def list_backups(backups: BackupDep) -> list[BackupOut]:
    return backups.list()


@router.post("/backups/trigger", response_model=BackupOut, status_code=201)
async def trigger_backup(
    backups: BackupDep, actor: PlatformAdminDep, session: SessionDep
) -> BackupOut:
    """Run ``pg_dump`` now. The archive stays on the server's private backup volume; download it
    through the operator's infrastructure, never through this API."""
    backup = await backups.trigger()
    session.add(
        PlatformAuditEvent(
            actor_user_id=actor.user_id,
            action="platform.backup.created",
            target_type="backup",
            target_id=None,
            details={"filename": backup.filename, "size_bytes": backup.size_bytes},
        )
    )
    await session.commit()
    return backup
