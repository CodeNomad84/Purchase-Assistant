"""The predefined role catalogue: named bundles of capabilities, never job titles (pure data)."""

from procurement.services.administration.catalogue import (
    ADMIN_PERMISSIONS,
    CONFIDENTIAL_READ_ALL,
    OPERATIONAL_PERMISSIONS,
    ORG_ADMIN_KEY,
    PERMISSIONS,
    ROLE_TEMPLATES,
)

# Decided by an approval policy and by a person, never by a title: being an organization
# administrator is not a review decision and does not send anything on the organization's behalf.
RESERVED = {"approval.review", "inquiry.approve", "customer_quote.send"}
EXECUTIVE_KEY = "executive_approver"


def _permissions_of(key: str) -> set[str]:
    return set(next(t for t in ROLE_TEMPLATES if t.key == key).permissions)


def _admin_permissions() -> tuple[str, ...]:
    return next(t for t in ROLE_TEMPLATES if t.key == ORG_ADMIN_KEY).permissions


def test_every_template_permission_exists() -> None:
    for template in ROLE_TEMPLATES:
        unknown = set(template.permissions) - set(PERMISSIONS)
        assert not unknown, (template.key, sorted(unknown))


def test_no_template_repeats_a_permission_and_keys_are_unique() -> None:
    for template in ROLE_TEMPLATES:
        assert len(template.permissions) == len(set(template.permissions)), template.key
    keys = [t.key for t in ROLE_TEMPLATES]
    names = [t.name for t in ROLE_TEMPLATES]
    assert len(keys) == len(set(keys))
    assert len(names) == len(set(names))


def test_every_catalogue_permission_is_granted_by_some_template() -> None:
    granted: set[str] = set()
    for template in ROLE_TEMPLATES:
        granted |= set(template.permissions)
    # a code nothing grants is either a typo or a permission nobody can ever hold
    assert not set(PERMISSIONS) - granted, sorted(set(PERMISSIONS) - granted)


def test_operational_permissions_are_real_and_exclude_human_decisions() -> None:
    assert set(OPERATIONAL_PERMISSIONS) <= set(PERMISSIONS)
    assert len(OPERATIONAL_PERMISSIONS) == len(set(OPERATIONAL_PERMISSIONS))
    assert not set(OPERATIONAL_PERMISSIONS) & RESERVED
    # and nothing administrative slipped in: those guard who may change what
    assert not set(OPERATIONAL_PERMISSIONS) & ADMIN_PERMISSIONS


def test_organization_admin_carries_every_operational_permission() -> None:
    held = set(_admin_permissions())
    assert set(OPERATIONAL_PERMISSIONS) <= held  # never walled off from the work itself
    assert held >= ADMIN_PERMISSIONS  # and can administer its own organization
    assert "approval.read_all" in held  # may see the state of approvals, not decide them
    assert not held & RESERVED  # no review duty, no customer-quotation send


def test_executive_approver_runs_the_business_and_still_decides() -> None:
    held = _permissions_of(EXECUTIVE_KEY)
    # Operational first: the CEO searches, uploads, raises requests, quotes and sells.
    assert set(OPERATIONAL_PERMISSIONS) <= held
    # ...and keeps the human decisions that administration deliberately does not carry.
    assert {"approval.review", "approval.read_all", "inquiry.approve"} <= held
    assert "customer_quote.send" in held
    assert "organization.members.read" in held  # may see the team, may not administer it


def test_executive_approver_does_not_administer_the_organization() -> None:
    held = _permissions_of(EXECUTIVE_KEY)
    # Separation of duties: running the work must not imply managing members, roles or settings.
    assert not held & ADMIN_PERMISSIONS


def test_confidential_visibility_is_held_by_the_executive_level_only() -> None:
    holders = {t.key for t in ROLE_TEMPLATES if CONFIDENTIAL_READ_ALL in t.permissions}
    assert holders == {EXECUTIVE_KEY}
    # A visibility permission must not creep into the operational bundle: it grants no new action.
    assert CONFIDENTIAL_READ_ALL not in OPERATIONAL_PERMISSIONS
    assert CONFIDENTIAL_READ_ALL not in RESERVED
