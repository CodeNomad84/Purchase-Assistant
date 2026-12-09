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
    IRAN = "iran"  # business-to-business, in IRR
    IRAN_RETAIL = "iran_retail"  # domestic retail: identical conventions, priced in Toman
    CUSTOM = "custom"


class PriceDenomination(StrEnum):
    """How an Iranian amount is *shown*. Never a conversion: Toman is IRR / 10 by definition."""

    CURRENCY = "currency"  # show the stored ISO amount as stored (e.g. 1,000,000 IRR)
    TOMAN = "toman"  # show the same amount as Toman (e.g. 100,000 Toman)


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
    # A second business line (for example: international wholesale) may run alongside the primary
    # one (for example: Iranian retail). Both presets are kept; the primary one drives defaults.
    second_profile: OperatingProfile | None = None
    language: Language
    region: StrictStr = Field(pattern=REGION_PATTERN)
    time_zone: StrictStr
    default_currency: StrictStr
    # Display only: the stored amount and its ISO currency never change.
    price_denomination: PriceDenomination = PriceDenomination.CURRENCY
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

    @model_validator(mode="after")
    def _both_profiles_make_sense(self) -> Self:
        if self.second_profile is not None and self.second_profile is self.operating_profile:
            raise ValueError("the second business profile must differ from the primary one")
        if self.price_denomination is PriceDenomination.TOMAN and not self.uses_iranian_profile:
            raise ValueError(
                "Toman pricing needs an Iranian business profile (iran or iran_retail); add one "
                "rather than changing how another currency is displayed"
            )
        return self

    @property
    def profiles(self) -> tuple[OperatingProfile, ...]:
        """Every business line this organization runs, primary first."""
        if self.second_profile is None:
            return (self.operating_profile,)
        return (self.operating_profile, self.second_profile)

    @property
    def uses_iranian_profile(self) -> bool:
        return any(
            p in (OperatingProfile.IRAN, OperatingProfile.IRAN_RETAIL) for p in self.profiles
        )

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
_IRAN_RETAIL: Final = _IRAN.model_copy(
    update={
        "operating_profile": OperatingProfile.IRAN_RETAIL,
        "price_denomination": PriceDenomination.TOMAN,  # domestic prices are quoted in Toman
    }
)


def preset_for(profile: OperatingProfile) -> OrganizationSettings:
    """Defaults for a profile. ``custom`` starts from the international values."""
    if profile is OperatingProfile.IRAN:
        return _IRAN
    if profile is OperatingProfile.IRAN_RETAIL:
        return _IRAN_RETAIL
    if profile is OperatingProfile.CUSTOM:
        return _INTERNATIONAL.model_copy(update={"operating_profile": OperatingProfile.CUSTOM})
    return _INTERNATIONAL


def dual_profile_preset() -> OrganizationSettings:
    """The starting point for an organization that sells internationally and retails in Iran.

    ``custom`` is the primary slot because no single preset describes two businesses; both real
    presets are carried as ``second_profile``-style choices by the client, and this helper only
    fixes the combination the two lines share (a currency, a language, a time zone).
    """
    return _INTERNATIONAL.model_copy(
        update={
            "operating_profile": OperatingProfile.CUSTOM,
            "second_profile": OperatingProfile.IRAN_RETAIL,
            "price_denomination": PriceDenomination.TOMAN,
        }
    )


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
    "PriceDenomination",
    "SettingsPresetsOut",
    "default_settings_document",
    "direction_for",
    "dual_profile_preset",
    "preset_for",
]
