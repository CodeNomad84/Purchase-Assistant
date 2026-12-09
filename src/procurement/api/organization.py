"""Organization settings API. The organization is always the principal's own (never a parameter)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request

from procurement.api.deps import PrincipalDep, SessionDep
from procurement.core.config import Settings
from procurement.core.errors import AppError, ErrorCode
from procurement.schemas.ai import AiByokUpdate, AiUsageOut
from procurement.schemas.organization_settings import (
    Capability,
    OperatingProfile,
    OrganizationSettingsOut,
    OrganizationSettingsUpdate,
    SettingsPresetsOut,
    preset_for,
)
from procurement.services.ai.settings import AiSettingsService
from procurement.services.organization_settings import OrganizationSettingsService

router = APIRouter(prefix="/api/v1/organization", tags=["organization"])


async def get_settings_service(
    principal: PrincipalDep, session: SessionDep
) -> OrganizationSettingsService:
    return OrganizationSettingsService(session, principal)


ServiceDep = Annotated[OrganizationSettingsService, Depends(get_settings_service)]


async def get_ai_settings_service(
    request: Request, principal: PrincipalDep, session: SessionDep
) -> AiSettingsService:
    settings: Settings = request.app.state.settings
    return AiSettingsService(session, principal, settings)


AiServiceDep = Annotated[AiSettingsService, Depends(get_ai_settings_service)]


@router.get("/settings", response_model=OrganizationSettingsOut)
async def read_settings(service: ServiceDep) -> OrganizationSettingsOut:
    """Any member may read: the UI needs language, direction and capabilities to render."""
    return await service.get()


@router.put("/settings", response_model=OrganizationSettingsOut)
async def update_settings(
    body: OrganizationSettingsUpdate, service: ServiceDep
) -> OrganizationSettingsOut:
    """Requires ``organization.configure``; ``expected_version`` guards against lost updates."""
    return await service.update(body)


@router.get("/settings/presets", response_model=SettingsPresetsOut)
async def read_presets(_: PrincipalDep) -> SettingsPresetsOut:
    return SettingsPresetsOut(presets={p: preset_for(p) for p in OperatingProfile})


@router.get("/ai", response_model=AiUsageOut)
async def read_ai_usage(service: AiServiceDep) -> AiUsageOut:
    """Any member may see the meter; no key material is ever returned."""
    return await service.get()


@router.put("/ai", response_model=AiUsageOut)
async def update_ai_settings(body: AiByokUpdate, service: AiServiceDep) -> AiUsageOut:
    """Requires ``organization.configure``. A submitted key is stored encrypted, write-only."""
    return await service.update(body)


def require_capability(capability: Capability):  # type: ignore[no-untyped-def]
    """Dependency for FUTURE Sales/Procurement modules: refuses when the organization has the
    capability switched off. Deliberately not applied to any existing route (compatibility rule:
    catalog, import, search and review keep working whatever the flags say)."""

    async def _dependency(principal: PrincipalDep, session: SessionDep) -> None:
        service = OrganizationSettingsService(session, principal)
        if not await service.capability_enabled(capability):
            raise AppError(
                ErrorCode.CAPABILITY_DISABLED,
                f"The {capability.value.removesuffix('_enabled')} capability is not enabled "
                "for this organization.",
            )

    return Depends(_dependency)
