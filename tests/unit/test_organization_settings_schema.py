import pytest
from pydantic import ValidationError

from procurement.schemas.organization_settings import (
    BusinessCapabilities,
    Capability,
    Language,
    OperatingProfile,
    OrganizationSettings,
    OrganizationSettingsUpdate,
    default_settings_document,
    direction_for,
    dual_profile_preset,
    preset_for,
)


def doc(**override: object) -> dict[str, object]:
    return {**default_settings_document(), **override}


def test_international_defaults_are_documented_and_valid() -> None:
    s = preset_for(OperatingProfile.INTERNATIONAL)
    assert (s.language, s.direction, s.default_currency) == (Language.EN, "ltr", "USD")
    assert (s.region, s.time_zone, s.date_format.value, s.number_format.value) == (
        "US",
        "UTC",
        "locale",
        "locale",
    )
    assert s.business_capabilities.sales_enabled and s.business_capabilities.procurement_enabled
    assert default_settings_document() == s.model_dump(mode="json")


def test_iran_defaults_are_persian_rtl_irr() -> None:
    s = preset_for(OperatingProfile.IRAN)
    assert (s.language, s.direction, s.default_currency) == (Language.FA, "rtl", "IRR")
    assert (s.region, s.time_zone, s.date_format.value, s.number_format.value) == (
        "IR",
        "Asia/Tehran",
        "persian",
        "persian",
    )


def test_custom_preset_starts_from_international_values() -> None:
    s = preset_for(OperatingProfile.CUSTOM)
    assert s.operating_profile is OperatingProfile.CUSTOM
    assert s.model_dump(exclude={"operating_profile"}) == preset_for(
        OperatingProfile.INTERNATIONAL
    ).model_dump(exclude={"operating_profile"})


def test_direction_is_derived_from_language_only() -> None:
    assert direction_for(Language.EN) == "ltr" and direction_for(Language.FA) == "rtl"
    with pytest.raises(ValidationError):
        OrganizationSettings.model_validate(doc(direction="rtl"))  # no separate override


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("time_zone", "Mars/Olympus"),
        ("time_zone", "utc"),  # case-sensitive IANA names; nothing is silently normalized
        ("time_zone", ""),
        ("default_currency", "usd"),
        ("default_currency", "IRT"),  # Toman is a denomination, not a currency code
        ("default_currency", "XXX1"),
        ("default_currency", "ZZZ"),
        ("region", "usa"),
        ("region", "u"),
        ("language", "de"),
        ("operating_profile", "mars"),
        ("date_format", "yyyy"),
        ("number_format", "roman"),
        ("schema_version", 2),
        ("schema_version", "1"),
        ("default_currency", 840),
    ],
)
def test_invalid_values_are_rejected(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        OrganizationSettings.model_validate(doc(**{field: value}))


def test_unknown_and_missing_fields_are_rejected() -> None:
    with pytest.raises(ValidationError):
        OrganizationSettings.model_validate(doc(organization_id="x"))
    incomplete = default_settings_document()
    del incomplete["time_zone"]
    with pytest.raises(ValidationError):
        OrganizationSettings.model_validate(incomplete)


def test_at_least_one_business_capability_must_be_enabled() -> None:
    both_off = {"sales_enabled": False, "procurement_enabled": False}
    with pytest.raises(ValidationError, match="at least one"):
        OrganizationSettings.model_validate(doc(business_capabilities=both_off))
    only_sales = BusinessCapabilities(sales_enabled=True, procurement_enabled=False)
    assert only_sales.is_enabled(Capability.SALES) and not only_sales.is_enabled(
        Capability.PROCUREMENT
    )


@pytest.mark.parametrize("flag", ["yes", 1, "true", None])
def test_capability_flags_must_be_real_booleans(flag: object) -> None:
    caps = {"sales_enabled": flag, "procurement_enabled": True}
    with pytest.raises(ValidationError):
        OrganizationSettings.model_validate(doc(business_capabilities=caps))


def test_update_requires_a_positive_integer_version_and_forbids_extras() -> None:
    ok = {"expected_version": 1, "settings": default_settings_document()}
    assert OrganizationSettingsUpdate.model_validate(ok).expected_version == 1
    for bad in (
        {**ok, "expected_version": 0},
        {**ok, "expected_version": "1"},
        {**ok, "organization_id": "abc"},
        {"settings": default_settings_document()},
    ):
        with pytest.raises(ValidationError):
            OrganizationSettingsUpdate.model_validate(bad)


def test_settings_are_immutable() -> None:
    s = preset_for(OperatingProfile.INTERNATIONAL)
    with pytest.raises(ValidationError):
        s.language = Language.FA  # type: ignore[misc]


# ------------------------------------------------------------------ dual business profiles
def test_a_second_profile_runs_beside_the_primary_one() -> None:
    s = OrganizationSettings.model_validate(
        doc(operating_profile="international", second_profile="iran_retail")
    )
    assert s.profiles == (OperatingProfile.INTERNATIONAL, OperatingProfile.IRAN_RETAIL)
    assert s.uses_iranian_profile is True
    single = preset_for(OperatingProfile.INTERNATIONAL)
    assert single.second_profile is None and single.profiles == (OperatingProfile.INTERNATIONAL,)
    assert single.uses_iranian_profile is False


def test_the_two_profiles_must_differ() -> None:
    with pytest.raises(ValidationError, match="must differ"):
        OrganizationSettings.model_validate(doc(operating_profile="iran", second_profile="iran"))


def test_documents_stored_before_dual_profiles_still_validate() -> None:
    """Deploying must not invalidate a stored document: both new fields carry a default."""
    legacy = {
        k: v
        for k, v in preset_for(OperatingProfile.IRAN).model_dump(mode="json").items()
        if k not in ("second_profile", "price_denomination")
    }
    s = OrganizationSettings.model_validate(legacy)
    assert s.second_profile is None and s.price_denomination.value == "currency"


def test_iranian_retail_preset_prices_in_toman_and_iran_keeps_the_iso_amount() -> None:
    retail = preset_for(OperatingProfile.IRAN_RETAIL)
    assert (retail.language, retail.default_currency) == (Language.FA, "IRR")
    assert retail.price_denomination.value == "toman"
    assert preset_for(OperatingProfile.IRAN).price_denomination.value == "currency"


def test_toman_display_requires_an_iranian_profile() -> None:
    with pytest.raises(ValidationError, match="Toman pricing needs an Iranian business profile"):
        OrganizationSettings.model_validate(doc(price_denomination="toman"))
    ok = OrganizationSettings.model_validate(
        doc(operating_profile="international", second_profile="iran", price_denomination="toman")
    )
    assert ok.price_denomination.value == "toman"


def test_dual_profile_preset_is_a_valid_international_plus_retail_starting_point() -> None:
    s = dual_profile_preset()
    assert s.profiles == (OperatingProfile.CUSTOM, OperatingProfile.IRAN_RETAIL)
    assert OrganizationSettings.model_validate(s.model_dump(mode="json")) == s


def test_every_profile_has_a_preset() -> None:
    assert {p: preset_for(p).operating_profile for p in OperatingProfile} == {
        p: p for p in OperatingProfile
    }
