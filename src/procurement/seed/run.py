"""Deterministic demo seed. Idempotent: does nothing if the demo organization already exists.

    python -m procurement.seed

IDs are UUIDv5 from fixed names, so repeated seeding of a fresh database yields identical IDs.
"""

import asyncio
import hashlib
import json
import logging
import uuid
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from procurement.core.clock import utcnow
from procurement.core.config import get_settings
from procurement.core.logging import configure_logging
from procurement.core.text import normalize_name
from procurement.db.session import create_engine, create_sessionmaker
from procurement.models import (
    AuditLog,
    AvailabilityCheck,
    Customer,
    CustomerQuote,
    CustomerQuoteRevision,
    HistoricalQuote,
    Inquiry,
    InquiryApproval,
    LineItem,
    Organization,
    OrganizationMembership,
    Permission,
    Product,
    Role,
    RolePermission,
    SalesRequest,
    SearchCache,
    SearchCacheResult,
    SourceDocument,
    Supplier,
    SupplierProduct,
    User,
    UserRoleAssignment,
)
from procurement.models.enums import (
    AvailabilityStatus,
    CustomerQuoteStatus,
    DocumentStatus,
    InquiryReviewStatus,
    InquiryStatus,
    ReviewDecision,
    SalesRequestOrigin,
    SalesRequestStatus,
    SearchKind,
    SearchStatus,
    SupplierStatus,
)
from procurement.schemas.sales import CustomerQuoteRevisionCreate, QuoteLineIn
from procurement.seed import data
from procurement.services.administration.catalogue import ORG_ADMIN_KEY, sync_role_templates
from procurement.services.sales.domain import revision_payload

logger = logging.getLogger(__name__)
NAMESPACE = uuid.UUID("6f1c2f0e-6a52-4a5c-9d67-0c3f5b2b9d11")
DISCOVERY_TTL = timedelta(hours=24)


def sid(*parts: str) -> uuid.UUID:
    return uuid.uuid5(NAMESPACE, "/".join(parts))


def payload_hash(payload: dict[str, object]) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


async def _top_up_permissions(session: AsyncSession, org_id: uuid.UUID) -> None:
    """Demo organization only: grant permissions introduced after it was first seeded."""
    for code, desc in data.PERMISSIONS.items():
        perm_id = (
            await session.execute(select(Permission.id).where(Permission.code == code))
        ).scalar_one_or_none()
        if perm_id is None:
            perm_id = sid("perm", code)
            session.add(Permission(id=perm_id, code=code, description=desc))
            await session.flush()
        for role_name, codes in data.ROLES.items():
            if code not in codes:
                continue
            role_id = (
                await session.execute(
                    select(Role.id).where(Role.organization_id == org_id, Role.name == role_name)
                )
            ).scalar_one_or_none()
            if role_id is None:
                continue
            granted = (
                await session.execute(
                    select(RolePermission.role_id).where(
                        RolePermission.role_id == role_id, RolePermission.permission_id == perm_id
                    )
                )
            ).first()
            if granted is None:
                session.add(RolePermission(role_id=role_id, permission_id=perm_id))
    await session.flush()


async def _seed_admin(session: AsyncSession, org_id: uuid.UUID) -> None:
    """Demo Organization Admin (predefined role catalogue) so the admin UI is demonstrable."""
    roles = await sync_role_templates(session, org_id)
    admin_role = next(r for r in roles if r.template_key == ORG_ADMIN_KEY)
    email, name = data.ADMIN_USER
    user = (await session.execute(select(User).where(User.email == email))).scalar_one_or_none()
    if user is None:
        user = User(id=sid("user", email), email=email, display_name=name)
        session.add(user)
        await session.flush()
    has_membership = (
        await session.execute(
            select(OrganizationMembership.id).where(
                OrganizationMembership.organization_id == org_id,
                OrganizationMembership.user_id == user.id,
            )
        )
    ).first()
    if has_membership is None:
        session.add(OrganizationMembership(organization_id=org_id, user_id=user.id))
        await session.flush()
    has_role = (
        await session.execute(
            select(UserRoleAssignment.id).where(
                UserRoleAssignment.organization_id == org_id,
                UserRoleAssignment.user_id == user.id,
                UserRoleAssignment.role_id == admin_role.id,
            )
        )
    ).first()
    if has_role is None:
        session.add(
            UserRoleAssignment(organization_id=org_id, user_id=user.id, role_id=admin_role.id)
        )
        await session.flush()


async def _seed_sales(session: AsyncSession, org_id: uuid.UUID, buyer: uuid.UUID) -> None:
    """Demo customers, sales requests and customer quotations (skipped once any exist)."""
    # Guard on the demo rows themselves, not on "any customer": a real pilot database may already
    # contain hand-entered customers and still needs the sales demo data.
    demo_customer = sid("customer", data.CUSTOMERS[0].key)
    present = (
        await session.execute(
            select(Customer.id).where(
                Customer.organization_id == org_id, Customer.id == demo_customer
            )
        )
    ).first()
    if present:
        return
    now = utcnow()
    # Sales layer (M4): customers, their requests and our quotations. One customer is Persian so
    # the RTL document path (shaping, bidi, bundled font) is exercised by the demo data as well.
    customers: dict[str, uuid.UUID] = {}
    for c in data.CUSTOMERS:
        customers[c.key] = sid("customer", c.key)
        session.add(
            Customer(
                id=customers[c.key],
                organization_id=org_id,
                name=c.name,
                normalized_name=normalize_name(c.name),
                contact_name=c.contact_name,
                email=c.email,
                phone=c.phone,
                country_code=c.country_code,
                currency=c.currency,
                notes=c.notes,
                is_demo=True,
            )
        )
    await session.flush()

    sales_requests: dict[str, uuid.UUID] = {}
    for r in data.SALES_REQUESTS:
        request_id = sid("sales_request", r.ref)
        sales_requests[r.ref] = request_id
        created = now - timedelta(days=r.days_ago)
        session.add(
            SalesRequest(
                id=request_id,
                organization_id=org_id,
                customer_id=customers[r.customer],
                reference=r.ref,
                title=r.title,
                description=r.description,
                origin=SalesRequestOrigin(r.origin),
                status=SalesRequestStatus(r.status),
                currency=r.currency,
                is_demo=True,
                created_at=created,
                updated_at=created,
            )
        )
        session.add(
            AuditLog(
                id=sid("audit", r.ref, "created"),
                organization_id=org_id,
                actor_user_id=buyer,
                action="sales.request_created",
                entity_type="sales_request",
                entity_id=request_id,
                details={"reference": r.ref, "demo": True},
                created_at=created,
            )
        )
    await session.flush()

    for cq in data.CUSTOMER_QUOTES:
        quote_id = sid("customer_quote", cq.ref)
        quoted_at = now - timedelta(days=cq.days_ago)
        revision = CustomerQuoteRevisionCreate(
            currency=cq.currency,
            valid_until=(now + timedelta(days=cq.valid_in_days)).date(),
            quoted_on=quoted_at.date(),
            lines=[
                QuoteLineIn(
                    description=description,
                    quantity=Decimal(quantity),
                    unit=unit,
                    unit_price=Decimal(unit_price),
                )
                for description, quantity, unit, unit_price in cq.lines
            ],
            terms=cq.terms,
            notes=cq.notes,
        )
        payload, total = revision_payload(revision)
        session.add(
            CustomerQuote(
                id=quote_id,
                organization_id=org_id,
                sales_request_id=sales_requests[cq.request],
                reference=cq.ref,
                status=CustomerQuoteStatus(cq.status),
                created_by_user_id=buyer,
                created_at=quoted_at,
                updated_at=quoted_at,
            )
        )
        await session.flush()
        session.add(
            CustomerQuoteRevision(
                id=sid("customer_quote_revision", cq.ref, "1"),
                organization_id=org_id,
                customer_quote_id=quote_id,
                revision_number=1,
                currency=cq.currency,
                total_amount=total,
                quoted_on=revision.quoted_on,
                valid_until=revision.valid_until,
                payload=payload,
                created_at=quoted_at,
            )
        )
        session.add(
            AuditLog(
                id=sid("audit", cq.ref, "created"),
                organization_id=org_id,
                actor_user_id=buyer,
                action="sales.quote_created",
                entity_type="customer_quote",
                entity_id=quote_id,
                details={"reference": cq.ref, "demo": True},
                created_at=quoted_at,
            )
        )
        if cq.status in ("ready", "sent"):
            session.add(
                AuditLog(
                    id=sid("audit", cq.ref, "ready"),
                    organization_id=org_id,
                    actor_user_id=buyer,
                    action="sales.quote_ready",
                    entity_type="customer_quote",
                    entity_id=quote_id,
                    details={"reference": cq.ref, "demo": True},
                    created_at=quoted_at + timedelta(days=1),
                )
            )
        if cq.status == "sent":
            session.add(
                AuditLog(
                    id=sid("audit", cq.ref, "sent"),
                    organization_id=org_id,
                    actor_user_id=buyer,
                    action="sales.quote_status_changed",
                    entity_type="customer_quote",
                    entity_id=quote_id,
                    details={"from": "ready", "to": "sent", "demo": True},
                    created_at=quoted_at + timedelta(days=2),
                )
            )
    await session.flush()


async def _top_up_sales(session: AsyncSession, org_id: uuid.UUID) -> None:
    """Demo organization only: add the sales sample data to databases seeded before it existed."""
    email = next(email for email, _, role in data.USERS if role == "buyer")
    buyer = (await session.execute(select(User.id).where(User.email == email))).scalar_one_or_none()
    if buyer is not None:
        await _seed_sales(session, org_id, buyer)


async def seed(session: AsyncSession) -> bool:
    """Returns False when already seeded. Caller owns the transaction."""
    exists = (
        await session.execute(select(Organization.id).where(Organization.slug == data.ORG_SLUG))
    ).first()
    if exists:
        await _top_up_permissions(session, exists[0])
        await _seed_admin(session, exists[0])
        await _top_up_sales(session, exists[0])
        return False
    now = utcnow()
    org_id = sid("org")
    session.add(Organization(id=org_id, name=data.ORG_NAME, slug=data.ORG_SLUG))
    await session.flush()

    perm_ids = {c: sid("perm", c) for c in data.PERMISSIONS}
    for code, desc in data.PERMISSIONS.items():
        existing = (
            await session.execute(select(Permission.id).where(Permission.code == code))
        ).scalar_one_or_none()
        if existing is None:
            session.add(Permission(id=perm_ids[code], code=code, description=desc))
        else:
            perm_ids[code] = existing
    role_ids = {r: sid("role", r) for r in data.ROLES}
    for role in data.ROLES:
        session.add(Role(id=role_ids[role], organization_id=org_id, name=role))
    await session.flush()
    for role, codes in data.ROLES.items():
        for code in codes:
            session.add(RolePermission(role_id=role_ids[role], permission_id=perm_ids[code]))

    user_ids: dict[str, uuid.UUID] = {}
    for email, name, role in data.USERS:
        uid = sid("user", email)
        user_ids[role] = uid
        user = (await session.execute(select(User).where(User.email == email))).scalar_one_or_none()
        if user is None:
            session.add(User(id=uid, email=email, display_name=name))
        else:
            user_ids[role] = user.id
    await session.flush()
    for _, _, role in data.USERS:
        session.add(OrganizationMembership(organization_id=org_id, user_id=user_ids[role]))
    await session.flush()
    for _, _, role in data.USERS:
        session.add(
            UserRoleAssignment(
                organization_id=org_id, user_id=user_ids[role], role_id=role_ids[role]
            )
        )
    await _seed_admin(session, org_id)

    doc_id = sid("document", "demo-seed")
    session.add(
        SourceDocument(
            id=doc_id,
            organization_id=org_id,
            origin_ref="demo-seed",
            media_type="application/x-demo-seed",
            sha256=hashlib.sha256(b"demo-seed").hexdigest(),
            size_bytes=0,
            status=DocumentStatus.PARSED,
            is_demo=True,
        )
    )
    suppliers: dict[str, uuid.UUID] = {}
    for s in data.SUPPLIERS:
        suppliers[s.key] = sid("supplier", s.key)
        session.add(
            Supplier(
                id=suppliers[s.key],
                organization_id=org_id,
                name=s.name,
                normalized_name=normalize_name(s.name),
                status=SupplierStatus(s.status),
                country_code=s.country,
                is_trusted=s.trusted,
                credit_rating=s.credit_rating,
                payment_terms=s.payment_terms,
                incoterms=s.incoterms,
                is_demo=True,
            )
        )
    products: dict[str, uuid.UUID] = {}
    for p in data.PRODUCTS:
        products[p.code] = sid("product", p.code)
        session.add(
            Product(
                id=products[p.code],
                organization_id=org_id,
                name=p.name,
                normalized_name=normalize_name(p.name),
                description=p.description,
                product_code=p.code,
                manufacturer=p.manufacturer,
                model=p.model,
                category=p.category,
                unit_of_measure=p.uom,
                source_document_id=doc_id,
                is_demo=True,
            )
        )
    await session.flush()

    linked: set[tuple[str, str]] = set()
    for code, sup, price, cur, qty, moq, lead, quoted_on in data.QUOTES:
        if (code, sup) not in linked:
            linked.add((code, sup))
            session.add(
                SupplierProduct(
                    id=sid("sp", code, sup),
                    organization_id=org_id,
                    supplier_id=suppliers[sup],
                    product_id=products[code],
                    source_document_id=doc_id,
                    is_demo=True,
                )
            )
        session.add(
            HistoricalQuote(
                id=sid("quote", code, sup, str(quoted_on)),
                organization_id=org_id,
                product_id=products[code],
                supplier_id=suppliers[sup],
                source_document_id=doc_id,
                quoted_on=quoted_on,
                unit_price=price,
                currency=cur,
                quantity=qty,
                unit_of_measure=next(p.uom for p in data.PRODUCTS if p.code == code),
                moq=moq,
                lead_time_days=lead,
                is_demo=True,
            )
        )
    await session.flush()

    manager = user_ids["category_manager"]
    buyer = user_ids["buyer"]
    for i, q in enumerate(data.INQUIRIES):
        inq_id = sid("inquiry", q.ref)
        session.add(
            Inquiry(
                id=inq_id,
                organization_id=org_id,
                reference=q.ref,
                title=q.title,
                status=InquiryStatus(q.status),
                review_status=InquiryReviewStatus(q.review),
                created_by_user_id=buyer,
                is_demo=True,
            )
        )
        await session.flush()
        lines: list[dict[str, str]] = []
        for n, (code, line_qty) in enumerate(q.lines, start=1):
            prod = next(p for p in data.PRODUCTS if p.code == code)
            session.add(
                LineItem(
                    id=sid("line", q.ref, str(n)),
                    organization_id=org_id,
                    inquiry_id=inq_id,
                    source_document_id=doc_id,
                    line_number=n,
                    product_id=products[code],
                    description=prod.name,
                    quantity=Decimal(line_qty),
                    unit=prod.uom,
                )
            )
            lines.append({"product_code": code, "quantity": line_qty})
        created = now - timedelta(days=20 - 3 * i, hours=i)
        session.add(
            AuditLog(
                id=sid("audit", q.ref, "created"),
                organization_id=org_id,
                actor_user_id=buyer,
                action="inquiry.created",
                entity_type="inquiry",
                entity_id=inq_id,
                details={"reference": q.ref, "demo": True},
                created_at=created,
            )
        )
        if q.decision:
            payload = {"reference": q.ref, "version": 1, "lines": lines}
            session.add(
                InquiryApproval(
                    id=sid("approval", q.ref),
                    organization_id=org_id,
                    inquiry_id=inq_id,
                    inquiry_version=1,
                    decision=ReviewDecision(q.decision),
                    rationale=q.rationale,
                    actor_user_id=manager,
                    reviewed_payload=payload,
                    payload_sha256=payload_hash(payload),
                    is_demo=True,
                    decided_at=created + timedelta(days=2),
                )
            )
            session.add(
                AuditLog(
                    id=sid("audit", q.ref, q.decision),
                    organization_id=org_id,
                    actor_user_id=manager,
                    action=f"inquiry.{q.decision}",
                    entity_type="inquiry",
                    entity_id=inq_id,
                    details={"reference": q.ref, "demo": True},
                    created_at=created + timedelta(days=2),
                )
            )
        elif q.review != "not_ready":
            session.add(
                AuditLog(
                    id=sid("audit", q.ref, "submitted"),
                    organization_id=org_id,
                    actor_user_id=buyer,
                    action="inquiry.submitted_for_review",
                    entity_type="inquiry",
                    entity_id=inq_id,
                    details={"reference": q.ref, "demo": True},
                    created_at=created + timedelta(hours=6),
                )
            )

    # Clearly labeled sample external-search observations (never presented as live research).
    for query, sup, path, price, cur, moq, lead in data.SAMPLE_SEARCH:
        domain = next(s.domain for s in data.SUPPLIERS if s.key == sup)
        cache_id = sid("cache", query, sup)
        session.add(
            SearchCache(
                id=cache_id,
                organization_id=org_id,
                cache_key=hashlib.sha256(f"{query}|demo|{sup}".encode()).hexdigest(),
                kind=SearchKind.DISCOVERY,
                query=query,
                normalized_query=normalize_name(query),
                provider="demo",
                is_demo=True,
                status=SearchStatus.COMPLETED,
                retrieved_at=now - timedelta(hours=2),
                refresh_after=now - timedelta(hours=2) + DISCOVERY_TTL,
                source_urls=[f"https://{domain}/{path}"],
                requested_by_user_id=buyer,
            )
        )
        await session.flush()
        session.add(
            SearchCacheResult(
                id=sid("result", query, sup),
                organization_id=org_id,
                search_cache_id=cache_id,
                supplier_name=next(s.name for s in data.SUPPLIERS if s.key == sup),
                source_url=f"https://{domain}/{path}",
                title="[DEMO] Sample listing",
                snippet="Fictional sample listing. Not live research.",
                reported_price=price,
                currency=cur,
                moq=moq,
                lead_time_days=lead,
                observed_at=now - timedelta(hours=2),
            )
        )
    session.add(
        AvailabilityCheck(
            id=sid("availability", "FX-HB-M10-50", "brandt"),
            organization_id=org_id,
            product_id=products["FX-HB-M10-50"],
            supplier_name="Brandt Fasteners GmbH",
            source_url="https://brandt-fasteners.example/p/hb-m10-50",
            status=AvailabilityStatus.UNKNOWN,
            evidence="Listing found; stock not verified. (DEMO)",
            checked_at=now - timedelta(hours=2),
            is_demo=True,
        )
    )

    await _seed_sales(session, org_id, buyer)
    return True


async def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)
    engine = create_engine(settings)
    try:
        async with create_sessionmaker(engine)() as session, session.begin():
            created = await seed(session)
    finally:
        await engine.dispose()
    print("Demo data seeded." if created else "Demo data already present; nothing changed.")


if __name__ == "__main__":
    asyncio.run(main())
