"""Permission catalogue and predefined role templates.

Permissions are technical capabilities. Roles are named bundles of them, materialized as per-
organization rows so each tenant can later adjust its own. Job titles, departments and approval
assignments are deliberately NOT here: a title grants nothing, and who must approve what is decided
by an approval policy that references roles.
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from procurement.models import Permission, Role, RolePermission

ORG_ADMIN_KEY = "organization_admin"

PERMISSIONS: dict[str, str] = {
    "catalog.read": "View products, suppliers, quotes and the dashboard",
    "catalog.import": "Upload and confirm product/quote imports",
    "search.run": "Run and refresh product/supplier searches",
    "inquiry.read": "View procurement requests and comparisons",
    "inquiry.manage": "Create, edit, submit, cancel and close procurement requests (RFQs)",
    "inquiry.approve": "Approve, reject or request clarification on a request",
    "organization.configure": "Change organization settings (profile, language, currency)",
    "organization.members.read": "View organization members, roles and permission summaries",
    "organization.members.manage": "Invite, update, deactivate and reactivate organization members",
    "organization.roles.assign": "Assign and revoke roles for organization members",
    "quote.read": "View supplier quotations and their revisions",
    "quote.manage": "Enter, revise and import supplier quotations",
    "comparison.read": "View supplier quotation comparisons",
    "comparison.manage": "Create and edit comparisons and record recommendations",
    "approval.submit": "Submit a comparison recommendation for review",
    "approval.review": "Decide on approval steps assigned to the user's roles",
    "approval.read_all": "View every approval request in the organization",
    "customer.read": "View customers and their details",
    "customer.manage": "Create and edit customers",
    "customer_quote.read": "View sales requests and customer quotations",
    "customer_quote.manage": "Create, edit and prepare customer quotations",
    "customer_quote.send": "Send a customer quotation (human approval)",
    "confidential.read_all": (
        "View confidential (private) sales requests and searches created by other members"
    ),
}

# Visibility permission, not an operational one: it widens what a member may SEE, it does not let
# them do anything new. Held by the executive role only, because a private record is visible to its
# creator and to the executive level - nobody else.
CONFIDENTIAL_READ_ALL = "confidential.read_all"

# Permissions that let a holder change who can do what. A role carrying any of them can only be
# granted by someone who holds them too (no privilege laundering through a lesser admin role).
ADMIN_PERMISSIONS = frozenset(
    {"organization.members.manage", "organization.roles.assign", "organization.configure"}
)

_READ = ["catalog.read", "inquiry.read", "comparison.read", "quote.read"]

# Every operational permission: what a member needs to actually do the work (search, uploads and
# imports, requests, quotations, comparisons, submitting a recommendation and the sales pipeline).
# Approval decisions ("approval.review", "inquiry.approve") and sending a customer quotation
# ("customer_quote.send") are deliberately absent: those are policy-driven human decisions, not
# something a person holds merely by being an organization administrator.
OPERATIONAL_PERMISSIONS: tuple[str, ...] = (
    "catalog.read",
    "catalog.import",
    "search.run",
    "inquiry.read",
    "inquiry.manage",
    "quote.read",
    "quote.manage",
    "comparison.read",
    "comparison.manage",
    "approval.submit",
    "customer.read",
    "customer.manage",
    "customer_quote.read",
    "customer_quote.manage",
)


@dataclass(frozen=True)
class RoleTemplate:
    key: str
    name: str
    description: str
    permissions: tuple[str, ...]


ROLE_TEMPLATES: tuple[RoleTemplate, ...] = (
    RoleTemplate(
        ORG_ADMIN_KEY,
        "Organization Admin",
        "Manages members, roles and organization settings and carries every operational "
        "permission (search, uploads, requests, quotations, comparisons and sales). Approval "
        "decisions and sending customer quotations are not part of this role.",
        (
            "organization.members.read",
            "organization.members.manage",
            "organization.roles.assign",
            "organization.configure",
            "approval.read_all",
            *OPERATIONAL_PERMISSIONS,
        ),
    ),
    RoleTemplate(
        "executive_approver",
        "CEO / Executive Approver",
        "Runs the business day to day (search, uploads, requests, quotations, comparisons and the "
        "sales pipeline) AND holds final approval authority over recommendations routed to "
        "executives. Also sees confidential (private) sales requests and searches.",
        (
            *OPERATIONAL_PERMISSIONS,
            "approval.review",
            "approval.read_all",
            "inquiry.approve",
            "customer_quote.send",
            CONFIDENTIAL_READ_ALL,
            "organization.members.read",
        ),
    ),
    RoleTemplate(
        "procurement_manager",
        "Procurement Manager",
        "Owns sourcing decisions: manages comparisons and reviews recommendations.",
        (
            *_READ,
            "catalog.import",
            "search.run",
            "quote.manage",
            "inquiry.manage",
            "comparison.manage",
            "approval.submit",
            "approval.review",
            "approval.read_all",
            "inquiry.approve",
            "organization.members.read",
            "customer.read",
            "customer.manage",
            "customer_quote.read",
            "customer_quote.manage",
            "customer_quote.send",
        ),
    ),
    RoleTemplate(
        "buyer",
        "Buyer / Purchaser",
        "Runs sourcing, imports quotations, prepares comparisons and submits recommendations.",
        (
            *_READ,
            "catalog.import",
            "search.run",
            "quote.manage",
            "inquiry.manage",
            "comparison.manage",
            "approval.submit",
            "customer.read",
            "customer.manage",
            "customer_quote.read",
            "customer_quote.manage",
        ),
    ),
    RoleTemplate(
        "department_requester",
        "Department Requester",
        "Raises requests and follows their status.",
        (*_READ, "inquiry.manage", "approval.submit", "customer.read", "customer_quote.read"),
    ),
    RoleTemplate(
        "finance_approver",
        "Finance / Budget Approver",
        "Reviews budget impact of recommendations.",
        (*_READ, "approval.review", "customer.read", "customer_quote.read"),
    ),
    RoleTemplate(
        "logistics",
        "Shipping / Logistics",
        "Reviews delivery feasibility and lead times.",
        (*_READ, "approval.review"),
    ),
    RoleTemplate(
        "quality_reviewer",
        "Quality / Technical Reviewer",
        "Reviews technical and quality suitability of supplied items.",
        (*_READ, "approval.review", "customer.read", "customer_quote.read"),
    ),
    RoleTemplate(
        "legal_compliance",
        "Legal / Compliance",
        "Reviews contractual and compliance aspects.",
        (*_READ, "approval.review"),
    ),
    RoleTemplate(
        "supplier_manager",
        "Supplier Manager",
        "Maintains supplier records and eligibility.",
        (
            *_READ,
            "catalog.import",
            "search.run",
            "approval.review",
            "customer.read",
            "customer_quote.read",
        ),
    ),
    RoleTemplate(
        "auditor",
        "Auditor / Read-only",
        "Read-only visibility, including all approval history.",
        (
            *_READ,
            "approval.read_all",
            "organization.members.read",
            "customer.read",
            "customer_quote.read",
        ),
    ),
)

TEMPLATES_BY_KEY = {t.key: t for t in ROLE_TEMPLATES}


async def ensure_permissions(session: AsyncSession) -> dict[str, uuid.UUID]:
    """Idempotently make sure the global catalogue exists; returns code -> id."""
    await session.execute(
        pg_insert(Permission)
        .values([{"code": c, "description": d} for c, d in PERMISSIONS.items()])
        .on_conflict_do_nothing(index_elements=["code"])
    )
    rows = (await session.execute(select(Permission.code, Permission.id))).all()
    return {code: pid for code, pid in rows}


async def sync_role_templates(session: AsyncSession, organization_id: uuid.UUID) -> list[Role]:
    """Idempotently materialize the predefined roles for one organization.

    Existing template roles are only ever extended with permissions the template requires; the sync
    never removes a permission. The template's descriptive text is refreshed, because role
    descriptions are catalogue text (there is no API for a tenant to edit them). It is an explicit
    platform/operator action, never run on a read.
    """
    perm_ids = await ensure_permissions(session)
    existing = {
        r.template_key: r
        for r in (
            await session.execute(
                select(Role).where(
                    Role.organization_id == organization_id, Role.template_key.is_not(None)
                )
            )
        ).scalars()
    }
    names = set(
        (
            await session.execute(select(Role.name).where(Role.organization_id == organization_id))
        ).scalars()
    )
    roles: list[Role] = []
    for template in ROLE_TEMPLATES:
        role = existing.get(template.key)
        if role is None:
            if template.name in names:  # name taken by a custom role: never adopt it silently
                continue
            role = Role(
                organization_id=organization_id,
                name=template.name,
                description=template.description,
                template_key=template.key,
            )
            session.add(role)
            await session.flush()
        roles.append(role)
        if role.description != template.description:  # catalogue text, not tenant data
            role.description = template.description
        await session.execute(
            pg_insert(RolePermission)
            .values(
                [{"role_id": role.id, "permission_id": perm_ids[c]} for c in template.permissions]
            )
            .on_conflict_do_nothing()
        )
    return roles
