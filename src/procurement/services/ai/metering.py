"""Organization AI allowance, metering, and encrypted BYOK keys.

A call is metered only after the provider has answered: token counts come from the provider's
``usage`` object, never from an estimate, and a reply that fails schema validation is still logged
because those tokens were already spent. Quota enforcement applies to the PLATFORM key only; an
organization that brings its own key spends its own provider account.
"""

import logging
import re
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from procurement.core.clock import utcnow
from procurement.core.config import Settings
from procurement.core.errors import AppError, ErrorCode
from procurement.models import AiUsageLog, Organization

logger = logging.getLogger(__name__)

PROVIDER = "openai-compatible"
KEY_SOURCE_PLATFORM: Literal["platform"] = "platform"
KEY_SOURCE_BYOK: Literal["byok"] = "byok"
KeySource = Literal["platform", "byok"]


@dataclass(frozen=True)
class AiRuntime:
    """The credentials and models one call will use. The key is never logged or serialized."""

    api_base: str
    api_key: str
    text_model: str
    vision_model: str
    key_source: KeySource

    @property
    def has_text(self) -> bool:
        return bool(self.api_key and self.text_model)

    @property
    def has_vision(self) -> bool:
        return bool(self.api_key and self.vision_model)


@dataclass(frozen=True)
class AiResolution:
    runtime: AiRuntime | None
    reason: str | None = None  # safe to show: never contains a key or upstream body
    # A credential exists (platform key or a BYOK setting) even when this call cannot use it: the
    # difference between "AI is set up but unusable right now" (worth reporting) and "no AI here".
    configured: bool = False


@dataclass(frozen=True)
class AiUsage:
    """Provider-reported token counts for one completed call."""

    prompt_tokens: int
    completion_tokens: int
    total_tokens: int


_COMPLETIONS_SUFFIX = "/chat/completions"
# A trailing version segment (/v1, /v2, /v1beta, ...) as opposed to the bare host or a deeper path.
_VERSION_SEGMENT_RE = re.compile(r"/v\d+[a-z0-9]*$", re.IGNORECASE)


def normalize_api_base(api_base: str) -> str:
    """Normalize an OpenAI-compatible base so ``/chat/completions`` is appended exactly once.

    Operators enter the same endpoint in several shapes; all must resolve to one working URL:

    * ``https://api.gapgpt.app``                     -> ``https://api.gapgpt.app/v1``
    * ``https://api.gapgpt.app/v1``                  -> ``https://api.gapgpt.app/v1``
    * ``https://api.gapgpt.app/v1/chat/completions`` -> ``https://api.gapgpt.app/v1``

    A missing ``/v1`` (or a pasted full endpoint) is a common misconfiguration the provider
    otherwise answers with an HTTP 404/405; normalizing here means every caller builds the same
    URL. An explicit version segment already present (``/v2``, ``/v1beta``, ...) is respected and
    never doubled up.
    """
    base = api_base.strip().rstrip("/")
    if base.endswith(_COMPLETIONS_SUFFIX):
        base = base[: -len(_COMPLETIONS_SUFFIX)].rstrip("/")
    if not _VERSION_SEGMENT_RE.search(base):
        base = f"{base}/v1"
    return base


def chat_completions_url(api_base: str) -> str:
    """The full chat-completions endpoint for an OpenAI-compatible base (normalized)."""
    return f"{normalize_api_base(api_base)}{_COMPLETIONS_SUFFIX}"


def month_start(moment: datetime | None = None) -> datetime:
    now = moment or utcnow()
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def platform_runtime(settings: Settings) -> AiRuntime | None:
    """The deployment's own key, if one is configured."""
    if not settings.ai_enabled or settings.ai_api_key is None:
        return None
    key = settings.ai_api_key.get_secret_value()
    if not key:
        return None
    return AiRuntime(
        api_base=settings.ai_api_base.rstrip("/"),
        api_key=key,
        text_model=settings.ai_model,
        vision_model=settings.ai_vision_model,
        key_source=KEY_SOURCE_PLATFORM,
    )


def _fernet(settings: Settings) -> Fernet | None:
    if settings.ai_key_encryption_key is None:
        return None
    return Fernet(settings.ai_key_encryption_key.get_secret_value().encode("ascii"))


def encrypt_key(settings: Settings, raw: str) -> str:
    """Encrypt a BYOK key at rest, or refuse rather than store it in plaintext."""
    cipher = _fernet(settings)
    if cipher is None:
        raise AppError(
            ErrorCode.CAPABILITY_DISABLED,
            "AI_KEY_ENCRYPTION_KEY is not configured, so API keys cannot be stored safely.",
        )
    return cipher.encrypt(raw.strip().encode("utf-8")).decode("ascii")


def decrypt_key(settings: Settings, token: str) -> str | None:
    cipher = _fernet(settings)
    if cipher is None:
        return None
    try:
        return cipher.decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, UnicodeError):
        logger.error("stored AI BYOK key cannot be decrypted with the configured key")
        return None


async def monthly_tokens(session: AsyncSession, organization_id: uuid.UUID) -> int:
    value = (
        await session.execute(
            select(func.coalesce(func.sum(AiUsageLog.total_tokens), 0)).where(
                AiUsageLog.organization_id == organization_id,
                AiUsageLog.created_at >= month_start(),
            )
        )
    ).scalar_one()
    return int(value)


async def organization(session: AsyncSession, organization_id: uuid.UUID) -> Organization:
    row = (
        await session.execute(select(Organization).where(Organization.id == organization_id))
    ).scalar_one_or_none()
    if row is None:
        raise AppError(ErrorCode.ORGANIZATION_NOT_FOUND, "Organization not found")
    return row


async def resolve(
    session: AsyncSession,
    settings: Settings,
    organization_id: uuid.UUID,
) -> AiResolution:
    """Choose BYOK or the platform key, and refuse a platform call that is over quota."""
    org = await organization(session, organization_id)
    if org.ai_byok_enabled:
        if org.ai_byok_api_key_encrypted is None:
            return AiResolution(
                None,
                "Bring-your-own-key is enabled but no key is stored.",
                configured=True,
            )
        key = decrypt_key(settings, org.ai_byok_api_key_encrypted)
        if key is None:
            return AiResolution(
                None,
                "The organization's AI key cannot be decrypted. Ask an administrator to save "
                "it again.",
                configured=True,
            )
        return AiResolution(
            AiRuntime(
                api_base=(org.ai_byok_api_base or settings.ai_api_base).rstrip("/"),
                api_key=key,
                text_model=org.ai_byok_model or settings.ai_model,
                vision_model=org.ai_byok_model or settings.ai_vision_model,
                key_source=KEY_SOURCE_BYOK,
            ),
            configured=True,
        )
    runtime = platform_runtime(settings)
    if runtime is None:
        return AiResolution(
            None,
            "No AI key is configured for this deployment and the organization has not added one.",
        )
    if org.ai_monthly_token_quota is not None:
        used = await monthly_tokens(session, organization_id)
        if used >= org.ai_monthly_token_quota:
            return AiResolution(
                None,
                f"The monthly AI allowance is used up ({used:,} of "
                f"{org.ai_monthly_token_quota:,} tokens).",
                configured=True,
            )
    return AiResolution(runtime, configured=True)


class AiMeter:
    """Per-request metering context: resolves once, then records every completed call."""

    def __init__(
        self,
        session: AsyncSession,
        settings: Settings,
        organization_id: uuid.UUID,
        user_id: uuid.UUID | None,
    ) -> None:
        self._s = session
        self._settings = settings
        self._org = organization_id
        self._user = user_id
        self._resolution: AiResolution | None = None

    async def prepare(self) -> AiResolution:
        if self._resolution is None:
            self._resolution = await resolve(self._s, self._settings, self._org)
        return self._resolution

    def record(
        self, operation: str, runtime: AiRuntime, model: str, usage: AiUsage | None
    ) -> None:
        """Log one call. A provider that omits ``usage`` is logged with zeros, not an estimate."""
        if usage is None:
            logger.info(
                "AI provider returned no token usage",
                extra={"operation": operation, "provider": PROVIDER},
            )
        self._s.add(
            AiUsageLog(
                organization_id=self._org,
                user_id=self._user,
                operation=operation,
                provider=PROVIDER,
                model=model or runtime.text_model,
                key_source=runtime.key_source,
                prompt_tokens=usage.prompt_tokens if usage else 0,
                completion_tokens=usage.completion_tokens if usage else 0,
                total_tokens=usage.total_tokens if usage else 0,
            )
        )


def parse_usage(payload: Any) -> AiUsage | None:
    """Read OpenAI-shaped ``usage`` defensively: a malformed object is not a crash."""
    if not isinstance(payload, dict):
        return None
    raw = payload.get("usage")
    if not isinstance(raw, dict):
        return None
    prompt = raw.get("prompt_tokens")
    completion = raw.get("completion_tokens")
    total = raw.get("total_tokens")
    if not isinstance(prompt, int) or isinstance(prompt, bool) or prompt < 0:
        return None
    if not isinstance(completion, int) or isinstance(completion, bool) or completion < 0:
        return None
    total_i = (
        total
        if isinstance(total, int) and not isinstance(total, bool) and total >= 0
        else prompt + completion
    )
    return AiUsage(prompt, completion, total_i)
