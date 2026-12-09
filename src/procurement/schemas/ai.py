"""AI usage meter and organization BYOK configuration. API keys are write-only."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

ApiBase = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]
ByokModel = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AiUsageOut(_Strict):
    """What a member may see: counters and whether a key exists - never the key itself."""

    month_start: datetime
    used_tokens: int
    quota_tokens: int | None = None
    remaining_tokens: int | None = None
    percent_used: float | None = None
    platform_configured: bool
    byok_enabled: bool
    byok_configured: bool
    byok_api_base: str | None = None
    byok_model: str | None = None
    byok_updated_at: datetime | None = None
    key_source: Literal["platform", "byok", "none"]
    encryption_available: bool


class AiByokUpdate(_Strict):
    """``api_key`` is write-only: omitted keeps the stored key, empty string removes it."""

    enabled: bool
    api_base: ApiBase | None = None
    api_key: str | None = Field(default=None, max_length=500)
    model: ByokModel | None = None

    @field_validator("api_base")
    @classmethod
    def _http_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not value.startswith(("https://", "http://")):
            raise ValueError("api_base must be an http(s) URL")
        return value.rstrip("/")

    @field_validator("api_key")
    @classmethod
    def _key_shape(cls, value: str | None) -> str | None:
        if value is None or value == "":
            return value
        cleaned = value.strip()
        if len(cleaned) < 8:
            raise ValueError("api_key is too short")
        return cleaned


__all__ = ["AiByokUpdate", "AiUsageOut"]
