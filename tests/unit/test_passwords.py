"""Password policy, bcrypt compatibility and the schemas that enforce them."""

import pytest
from pydantic import ValidationError

from procurement.core.passwords import (
    generate_temporary_password,
    hash_password,
    password_issues,
    validate_password_policy,
    verify_password,
)
from procurement.schemas.administration import (
    ProvisionOrganization,
    ResetAdminPassword,
)
from procurement.schemas.auth import RedeemResetToken


@pytest.mark.parametrize(
    "value",
    [
        "Ab1!xyz",
        "alllowercase1!",
        "ALLUPPERCASE1!",
        "NoDigits!!",
        "NoSpecial123",
        "With Space1!",
        "A1!" + "x" * 80,
    ],
)
def test_policy_rejects_weak_passwords(value: str) -> None:
    assert password_issues(value)
    with pytest.raises(ValueError):
        validate_password_policy(value)


def test_policy_accepts_a_strong_password() -> None:
    assert password_issues("Correct-Horse-9") == []


def test_bcrypt_round_trip_and_rejection() -> None:
    hashed = hash_password("Correct-Horse-9")
    assert hashed.startswith(b"$2b$12$")
    assert verify_password("Correct-Horse-9", hashed) is True
    assert verify_password("Correct-Horse-8", hashed) is False
    assert verify_password("anything", b"not-a-hash") is False


def test_generated_passwords_satisfy_the_policy_and_are_unique() -> None:
    generated = {generate_temporary_password() for _ in range(20)}
    assert len(generated) == 20
    assert all(password_issues(p) == [] for p in generated)


def test_provisioning_schema_checks_the_password_policy() -> None:
    body = ProvisionOrganization(
        name="Fresh Co",
        slug="fresh-co",
        first_admin_email="Owner@Fresh.example",
        first_admin_name="Owner",
    )
    assert body.first_admin_email == "owner@fresh.example"
    assert body.first_admin_password is None
    with pytest.raises(ValidationError, match="uppercase"):
        ProvisionOrganization(
            name="Fresh Co",
            slug="fresh-co",
            first_admin_email="owner@fresh.example",
            first_admin_name="Owner",
            first_admin_password="weakpassword1!",
        )


def test_reset_link_mode_refuses_a_supplied_password() -> None:
    with pytest.raises(ValidationError, match="mode=temporary"):
        ResetAdminPassword(mode="link", password="Correct-Horse-9")


def test_redemption_schema_requires_a_policy_compliant_password() -> None:
    with pytest.raises(ValidationError):
        RedeemResetToken(token="x" * 32, password="weak")
    body = RedeemResetToken(token="x" * 32, password="Correct-Horse-9")
    assert body.password == "Correct-Horse-9"
