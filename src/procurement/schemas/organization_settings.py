"""Organization settings: one strict, versioned document per organization.

Defaults per operating profile are *starting points*: a profile never restricts an organization
and switching profile never rewrites a stored currency (the client submits the whole document).
``default_currency`` is a presentation/prefill hint only - it is never used to infer the currency
of an imported price, a quote or any stored monetary value.
"""

import zoneinfo
from datetime import datetime
from enum import StrEnum
from typing import Final, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)

from procurement.legacy.normalize import ISO_4217

SETTINGS_SCHEMA_VERSION: Final = 1
REGION_PATTERN: Final = r"^[A-Z]{2}$"  # ISO 3166-1 alpha-2 shape (not checked against the list)


class OperatingProfile(StrEnum):
    INTERNATIONAL = "international"
    IRAN = "iran"
    CUSTOM = "custom"


class Language(StrEnum):
    EN = "en"
    FA = "fa"


class DateFormat(StrEnum):
    LOCALE = "locale"  # follow the effective language's conventions
    ISO = "iso"  # 2026-09-15
    DMY = "dmy"  # 15/09/2026
    MDY = "mdy"  # 09/15/2026
    PERSIAN = "persian"  # Jalali calendar, Persian digits (display only)


class NumberFormat(StrEnum):
    LOCALE = "locale"
    WESTERN = "western"  # 1,234.56
    EUROPEAN = "european"  # 1.234,56
    PERSIAN = "persian"  # Persian digits and separators (display only)


class Capability(StrEnum):
    SALES = "sales_enabled"
    PROCUREMENT = "procurement_enabled"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class BusinessCapabilities(_Strict):
    sales_enabled: StrictBool
    procurement_enabled: StrictBool

    @model_validator(mode="after")
    def _at_least_one(self) -> Self:
        if not (self.sales_enabled or self.procurement_enabled):
            raise ValueError("at least one business capability must be enabled")
        return self

    def is_enabled(self, capability: Capability) -> bool:
        return bool(getattr(self, capability.value))


class OrganizationSettings(_Strict):
    schema_version: Literal[1]
    operating_profile: OperatingProfile
    language: Language
    region: StrictStr = Field(pattern=REGION_PATTERN)
    time_zone: StrictStr
    default_currency: StrictStr
    date_format: DateFormat
    number_format: NumberFormat
    business_capabilities: BusinessCapabilities

    @field_validator("time_zone")
    @classmethod
    def _iana_time_zone(cls, value: str) -> str:
        if value not in zoneinfo.available_timezones():
            raise ValueError("not a valid IANA time zone (e.g. 'UTC', 'Asia/Tehran')")
        return value

    @field_validator("default_currency")
    @classmethod
    def _iso_currency(cls, value: str) -> str:
        if value not in ISO_4217:
            raise ValueError("not an ISO 4217 currency code (upper case, e.g. 'USD', 'IRR')")
        return value

    @property
    def direction(self) -> Literal["ltr", "rtl"]:
        return direction_for(self.language)


def direction_for(language: Language) -> Literal["ltr", "rtl"]:
    return "rtl" if language is Language.FA else "ltr"


_INTERNATIONAL: Final = OrganizationSettings(
    schema_version=SETTINGS_SCHEMA_VERSION,
    operating_profile=OperatingProfile.INTERNATIONAL,
    language=Language.EN,
    region="US",
    time_zone="UTC",
    default_currency="USD",
    date_format=DateFormat.LOCALE,
    number_format=NumberFormat.LOCALE,
    business_capabilities=BusinessCapabilities(sales_enabled=True, procurement_enabled=True),
)
_IRAN: Final = _INTERNATIONAL.model_copy(
    update={
        "operating_profile": OperatingProfile.IRAN,
        "language": Language.FA,
        "region": "IR",
        "time_zone": "Asia/Tehran",
        "default_currency": "IRR",  # ISO code; Toman is a display denomination of IRR, not a code
        "date_format": DateFormat.PERSIAN,
        "number_format": NumberFormat.PERSIAN,
    }
)


def preset_for(profile: OperatingProfile) -> OrganizationSettings:
    """Defaults for a profile. ``custom`` starts from the international values."""
    if profile is OperatingProfile.IRAN:
        return _IRAN
    if profile is OperatingProfile.CUSTOM:
        return _INTERNATIONAL.model_copy(update={"operating_profile": OperatingProfile.CUSTOM})
    return _INTERNATIONAL


def default_settings_document() -> dict[str, object]:
    return _INTERNATIONAL.model_dump(mode="json")


class OrganizationSettingsOut(_Strict):
    settings: OrganizationSettings
    version: int
    direction: Literal["ltr", "rtl"]  # derived from settings.language; never stored or submitted
    updated_at: datetime


class OrganizationSettingsUpdate(_Strict):
    expected_version: StrictInt = Field(ge=1)
    settings: OrganizationSettings


class SettingsPresetsOut(_Strict):
    presets: dict[OperatingProfile, OrganizationSettings]


__all__ = [
    "SETTINGS_SCHEMA_VERSION",
    "BusinessCapabilities",
    "Capability",
    "DateFormat",
    "Language",
    "NumberFormat",
    "OperatingProfile",
    "OrganizationSettings",
    "OrganizationSettingsOut",
    "OrganizationSettingsUpdate",
    "SettingsPresetsOut",
    "default_settings_document",
    "direction_for",
    "preset_for",
]
