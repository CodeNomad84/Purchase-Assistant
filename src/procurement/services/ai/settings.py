"""Read/update an organization's AI allowance and BYOK settings."""

from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession

from procurement.api.deps import Principal
from procurement.core.clock import utcnow
from procurement.core.config import Settings
from procurement.core.errors import AppError, ErrorCode
from procurement.models import AuditLog, Organization
from procurement.schemas.ai import AiByokUpdate, AiUsageOut
from procurement.services.ai.metering import (
    KEY_SOURCE_BYOK,
    KEY_SOURCE_PLATFORM,
    encrypt_key,
    month_start,
    monthly_tokens,
    organization,
    platform_runtime,
)

CONFIGURE_PERMISSION = "organization.configure"


class AiSettingsService:
    def __init__(
        self, session: AsyncSession, principal: Principal, settings: Settings
    ) -> None:
        self._s = session
        self._p = principal
        self._settings = settings
        self._org_id = principal.organization_id

    async def _out(self, org: Organization) -> AiUsageOut:
        used = await monthly_tokens(self._s, self._org_id)
        quota = org.ai_monthly_token_quota
        remaining = max(quota - used, 0) if quota is not None else None
        key_source: Literal["platform", "byok", "none"] = (
            KEY_SOURCE_BYOK
            if org.ai_byok_enabled and org.ai_byok_api_key_encrypted
            else KEY_SOURCE_PLATFORM
            if platform_runtime(self._settings)
            else "none"
        )
        return AiUsageOut(
            month_start=month_start(),
            used_tokens=used,
            quota_tokens=quota,
            remaining_tokens=remaining,
            percent_used=round(min(used / quota, 1.0) * 100, 1) if quota else None,
            platform_configured=platform_runtime(self._settings) is not None,
            byok_enabled=org.ai_byok_enabled,
            byok_configured=org.ai_byok_api_key_encrypted is not None,
            byok_api_base=org.ai_byok_api_base,
            byok_model=org.ai_byok_model,
            byok_updated_at=org.ai_byok_updated_at,
            key_source=key_source,
            encryption_available=self._settings.ai_key_encryption_key is not None,
        )

    async def get(self) -> AiUsageOut:
        return await self._out(await organization(self._s, self._org_id))

    async def update(self, body: AiByokUpdate) -> AiUsageOut:
        """``organization.configure`` only. The key is never echoed, logged, or audited."""
        self._p.require(CONFIGURE_PERMISSION)
        org = await organization(self._s, self._org_id)
        changes: dict[str, object] = {}
        if body.enabled != org.ai_byok_enabled:
            changes["enabled"] = {"from": org.ai_byok_enabled, "to": body.enabled}
        if body.api_base != org.ai_byok_api_base:
            changes["api_base"] = {"from": org.ai_byok_api_base, "to": body.api_base}
        if body.model != org.ai_byok_model:
            changes["model"] = {"from": org.ai_byok_model, "to": body.model}
        if body.api_key:
            org.ai_byok_api_key_encrypted = encrypt_key(self._settings, body.api_key)
            org.ai_byok_updated_at = utcnow()
            changes["api_key"] = "replaced"
        elif body.api_key == "":
            org.ai_byok_api_key_encrypted = None
            changes["api_key"] = "removed"
        if body.enabled and org.ai_byok_api_key_encrypted is None:
            raise AppError(
                ErrorCode.VALIDATION_FAILED,
                "Cannot enable bring-your-own-key without a stored API key.",
            )
        if body.enabled and self._settings.ai_key_encryption_key is None:
            raise AppError(
                ErrorCode.CAPABILITY_DISABLED,
                "AI_KEY_ENCRYPTION_KEY is not configured, so API keys cannot be stored safely.",
            )
        org.ai_byok_enabled = body.enabled
        org.ai_byok_api_base = body.api_base
        org.ai_byok_model = body.model
        self._s.add(
            AuditLog(
                organization_id=self._org_id,
                actor_user_id=self._p.user_id,
                action="organization.ai.updated",
                entity_type="organization",
                entity_id=self._org_id,
                details={"changes": changes},
            )
        )
        await self._s.commit()
        return await self._out(org)
