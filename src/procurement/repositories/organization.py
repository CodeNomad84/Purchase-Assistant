from datetime import datetime
from typing import Any

from sqlalchemy import select, update

from procurement.core.clock import utcnow
from procurement.models import Organization
from procurement.repositories.base import TenantRepository

SettingsRow = tuple[dict[str, Any], int, datetime]


class OrganizationSettingsRepository(TenantRepository):
    async def get(self) -> SettingsRow | None:
        row = (
            await self._session.execute(
                select(
                    Organization.settings, Organization.settings_version, Organization.updated_at
                ).where(Organization.id == self._org)
            )
        ).one_or_none()
        return None if row is None else (row[0], row[1], row[2])

    async def replace(self, document: dict[str, Any], expected_version: int) -> SettingsRow | None:
        """Atomic compare-and-swap: only succeeds if nobody changed the settings since
        ``expected_version`` was read. Returns the new row, or None on a version mismatch."""
        row = (
            await self._session.execute(
                update(Organization)
                .where(
                    Organization.id == self._org, Organization.settings_version == expected_version
                )
                .values(
                    settings=document,
                    settings_version=Organization.settings_version + 1,
                    updated_at=utcnow(),
                )
                .returning(
                    Organization.settings, Organization.settings_version, Organization.updated_at
                )
            )
        ).one_or_none()
        return None if row is None else (row[0], row[1], row[2])
