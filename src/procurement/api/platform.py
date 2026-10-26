"""Platform administration API (organization lifecycle only; no tenant commercial data)."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends

from procurement.api.deps import PlatformAdminDep, SessionDep
from procurement.models.enums import OrganizationStatus
from procurement.schemas.administration import (
    PlatformOrganizationOut,
    ProvisionAdmin,
    ProvisionOrganization,
)
from procurement.services.administration.platform import PlatformAdministration

router = APIRouter(prefix="/api/v1/platform", tags=["platform"])


async def _service(actor: PlatformAdminDep, session: SessionDep) -> PlatformAdministration:
    return PlatformAdministration(session, actor)


ServiceDep = Annotated[PlatformAdministration, Depends(_service)]


@router.get("/organizations", response_model=list[PlatformOrganizationOut])
async def list_organizations(service: ServiceDep) -> list[PlatformOrganizationOut]:
    return await service.list_organizations()


@router.post("/organizations", response_model=PlatformOrganizationOut, status_code=201)
async def provision_organization(
    body: ProvisionOrganization, service: ServiceDep
) -> PlatformOrganizationOut:
    return await service.provision(body)


@router.post("/organizations/{organization_id}/admins", response_model=PlatformOrganizationOut)
async def provision_admin(
    organization_id: uuid.UUID, body: ProvisionAdmin, service: ServiceDep
) -> PlatformOrganizationOut:
    return await service.add_admin(organization_id, body)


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
