import uuid
from decimal import Decimal

import pytest
from pydantic import ValidationError
from sqlalchemy import ForeignKeyConstraint

from procurement.db.base import Base
from procurement.models.enums import ApprovalDecision, SupplierStatus
from procurement.schemas.catalog import LineItemCreate, SupplierCreate
from procurement.schemas.commercial import ApprovalCreate, QuoteRevisionCreate
from procurement.schemas.identity import OrganizationCreate, UserCreate


@pytest.mark.parametrize(
    ("model", "payload"),
    [
        (SupplierCreate, {"name": "Acme", "organization_id": str(uuid.uuid4())}),
        (SupplierCreate, {"name": "Acme", "status": "approved"}),
        (UserCreate, {"email": "a@b.co", "display_name": "A", "is_active": True}),
        (OrganizationCreate, {"name": "X", "slug": "x", "status": "suspended"}),
        (
            ApprovalCreate,
            {
                "quote_revision_id": str(uuid.uuid4()),
                "decision": "approved",
                "rationale": "ok",
                "actor_user_id": str(uuid.uuid4()),
            },
        ),
        (
            ApprovalCreate,
            {
                "quote_revision_id": str(uuid.uuid4()),
                "decision": "approved",
                "rationale": "ok",
                "payload_sha256": "0" * 64,
            },
        ),
    ],
)
def test_clients_cannot_set_server_managed_fields(model: type, payload: dict[str, object]) -> None:
    with pytest.raises(ValidationError) as err:
        model(**payload)
    assert any(e["type"] == "extra_forbidden" for e in err.value.errors())


def test_approval_requires_exactly_one_subject() -> None:
    base = {"decision": ApprovalDecision.APPROVED, "rationale": "within budget"}
    with pytest.raises(ValidationError):
        ApprovalCreate(**base)
    with pytest.raises(ValidationError):
        ApprovalCreate(
            **base, quote_revision_id=uuid.uuid4(), purchase_order_revision_id=uuid.uuid4()
        )
    assert ApprovalCreate(**base, quote_revision_id=uuid.uuid4()).rationale == "within budget"


def test_approval_rationale_must_not_be_blank() -> None:
    with pytest.raises(ValidationError):
        ApprovalCreate(
            quote_revision_id=uuid.uuid4(), decision=ApprovalDecision.REJECTED, rationale="   "
        )


def test_money_and_quantity_constraints() -> None:
    ok = LineItemCreate(line_number=1, description="Bolt", quantity=Decimal("2.5"))
    assert ok.quantity == Decimal("2.5")
    for bad in [
        {"quantity": Decimal("0")},
        {"quantity": Decimal("-1")},
        {"quantity": Decimal("1.1234567")},
        {"quantity": Decimal("NaN")},
        {"quantity": Decimal("1"), "target_unit_price": Decimal("-0.01")},
        {"quantity": Decimal("1"), "target_unit_price": Decimal("1.00001")},
        {"quantity": Decimal("1"), "currency": "eur"},
    ]:
        with pytest.raises(ValidationError):
            LineItemCreate(line_number=1, description="Bolt", **bad)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        QuoteRevisionCreate(currency="EUR", total_amount=Decimal("-1"))


def test_money_fields_are_decimal_not_float() -> None:
    revision = QuoteRevisionCreate(currency="EUR", total_amount="10.10")  # type: ignore[arg-type]
    assert isinstance(revision.total_amount, Decimal)
    assert revision.total_amount == Decimal("10.10")


def test_schemas_are_immutable() -> None:
    supplier = SupplierCreate(name=" Acme ")
    assert supplier.name == "Acme"
    with pytest.raises(ValidationError):
        supplier.name = "Other"  # type: ignore[misc]


def test_supplier_enum_includes_review_state_default() -> None:
    assert SupplierStatus.PENDING_REVIEW.value == "pending_review"


# auth_* belong to a user (identity), not a tenant; auth_sessions.organization_id is only the
# user's *selection*, re-validated against live membership on every request.
GLOBAL_TABLES = {
    "organizations",
    "users",
    "permissions",
    "role_permissions",
    "auth_sessions",
    "auth_login_attempts",
    "password_reset_tokens",  # single-use links; organization_id is audit context, may be NULL
    "webauthn_credentials",  # a passkey belongs to the person, usable across their organizations
    "webauthn_challenges",  # user_id is NULL when an unknown e-mail asks for sign-in options
    "platform_admins",  # platform operators: independent of any tenant, keyed by user_id
    "platform_audit_events",  # platform-level actions with no single tenant
}


def test_every_business_table_is_tenant_scoped_with_uuid_pk() -> None:
    for name, table in Base.metadata.tables.items():
        if name in ("role_permissions", "platform_admins"):
            continue
        assert table.c.id.type.__class__.__name__ == "Uuid", name
        if name in GLOBAL_TABLES:
            continue
        assert "organization_id" in table.c, name
        assert not table.c.organization_id.nullable, name


def test_cross_table_references_are_composite_with_organization_id() -> None:
    """A FK from one tenant table to another tenant table must include organization_id."""
    exempt = {"organizations", "users", "permissions"}
    for table in Base.metadata.tables.values():
        if "organization_id" not in table.c:
            continue
        for constraint in table.constraints:
            if not isinstance(constraint, ForeignKeyConstraint):
                continue
            target = constraint.referred_table.name
            if target in exempt:
                continue
            cols = {c.name for c in constraint.columns}
            assert "organization_id" in cols, f"{table.name} -> {target} is not tenant-safe"
