"""Read and change an organization's settings (always for the principal's own organization)."""

import logging
from typing import Any

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from procurement.api.deps import Principal
from procurement.core.errors import AppError, ErrorCode
from procurement.models import AuditLog
from procurement.repositories.organization import OrganizationSettingsRepository
from procurement.schemas.organization_settings import (
    Capability,
    OrganizationSettings,
    OrganizationSettingsOut,
    OrganizationSettingsUpdate,
)

logger = logging.getLogger(__name__)
CONFIGURE_PERMISSION = "organization.configure"


def _out(document: dict[str, Any], version: int, updated_at: Any) -> OrganizationSettingsOut:
    try:
        settings = OrganizationSettings.model_validate(document)
    except ValidationError as exc:  # a stored document must always be valid; never serve garbage
        logger.error(
            "stored organization settings are invalid", extra={"errors": exc.error_count()}
        )
        raise AppError(ErrorCode.INTERNAL_ERROR, "Organization settings are unavailable") from exc
    return OrganizationSettingsOut(
        settings=settings, version=version, direction=settings.direction, updated_at=updated_at
    )


def _flatten(settings: OrganizationSettings) -> dict[str, Any]:
    flat = settings.model_dump(mode="json")
    capabilities = flat.pop("business_capabilities")
    return {**flat, **{f"business_capabilities.{k}": v for k, v in capabilities.items()}}


class OrganizationSettingsService:
    def __init__(self, session: AsyncSession, principal: Principal) -> None:
        self._s = session
        self._p = principal
        self._repo = OrganizationSettingsRepository(session, principal.organization_id)

    async def get(self) -> OrganizationSettingsOut:
        row = await self._repo.get()
        if row is None:
            raise AppError(ErrorCode.ORGANIZATION_NOT_FOUND, "Organization not found")
        return _out(*row)

    async def update(self, body: OrganizationSettingsUpdate) -> OrganizationSettingsOut:
        self._p.require(CONFIGURE_PERMISSION)
        current = await self.get()
        if body.expected_version != current.version:
            raise self._conflict(current.version)
        if body.settings == current.settings:  # idempotent: nothing to change, nothing to audit
            return current
        row = await self._repo.replace(body.settings.model_dump(mode="json"), body.expected_version)
        if row is None:  # lost the race against a concurrent update
            await self._s.rollback()
            latest = await self.get()
            raise self._conflict(latest.version)
        before, after = _flatten(current.settings), _flatten(body.settings)
        self._s.add(
            AuditLog(
                organization_id=self._p.organization_id,
                actor_user_id=self._p.user_id,
                action="organization.settings.updated",
                entity_type="organization",
                entity_id=self._p.organization_id,
                details={
                    "from_version": current.version,
                    "to_version": row[1],
                    "changes": {
                        k: {"from": before[k], "to": after[k]}
                        for k in after
                        if before[k] != after[k]
                    },
                },
            )
        )
        await self._s.commit()
        return _out(*row)

    async def capability_enabled(self, capability: Capability) -> bool:
        return (await self.get()).settings.business_capabilities.is_enabled(capability)

    @staticmethod
    def _conflict(version: int) -> AppError:
        return AppError(
            ErrorCode.SETTINGS_CONFLICT,
            f"The settings were changed by someone else (current version {version}). "
            "Reload and apply your change again.",
        )
