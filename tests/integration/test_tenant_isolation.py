"""Foreign keys and repositories must make cross-tenant association impossible."""

import asyncio
import uuid
from collections.abc import Callable, Coroutine
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from procurement.models import (
    Approval,
    AuditLog,
    Inquiry,
    LineItem,
    PurchaseOrder,
    Quote,
    QuoteRevision,
    SourceDocument,
    Supplier,
    UserRoleAssignment,
)
from procurement.models import Role as RoleModel
from procurement.models.enums import ApprovalDecision, SupplierStatus
from procurement.repositories.catalog import (
    InquiryRepository,
    LineItemRepository,
    SourceDocumentRepository,
    SupplierRepository,
)
from procurement.repositories.commercial import (
    ApprovalRepository,
    PurchaseOrderRepository,
    QuoteRepository,
    payload_digest,
)
from procurement.repositories.platform import AccessRepository, AuditLogRepository, OutboxRepository
from procurement.schemas.catalog import InquiryCreate, LineItemCreate, SupplierCreate
from procurement.schemas.commercial import (
    PurchaseOrderCreate,
    PurchaseOrderRevisionCreate,
    QuoteCreate,
    QuoteRevisionCreate,
)

SM = async_sessionmaker[AsyncSession]
MakeOrg = Callable[[str], Coroutine[Any, Any, uuid.UUID]]
SHA = "c" * 64


class Tenant:
    """Two organizations, each with an inquiry, supplier and document, created via repositories."""

    def __init__(
        self, org: uuid.UUID, inquiry: uuid.UUID, supplier: uuid.UUID, document: uuid.UUID
    ):
        self.org, self.inquiry, self.supplier, self.document = org, inquiry, supplier, document


async def seed(sm: SM, org: uuid.UUID, tag: str) -> Tenant:
    async with sm() as s, s.begin():
        inquiry = await InquiryRepository(s, org).add(
            InquiryCreate(reference=f"RFQ-{tag}"), created_by=None
        )
        supplier = await SupplierRepository(s, org).add(SupplierCreate(name=f"Supplier {tag}"))
        document = await SourceDocumentRepository(s, org).add(
            origin_ref=f"{tag}.csv", media_type="text/csv", sha256=(tag * 64)[:64], size_bytes=10
        )
        return Tenant(org, inquiry.id, supplier.id, document.id)


@pytest.fixture
async def tenants(sessionmaker: SM, make_org: MakeOrg) -> tuple[Tenant, Tenant]:
    a = await seed(sessionmaker, await make_org("org-a"), "a")
    b = await seed(sessionmaker, await make_org("org-b"), "b")
    return a, b


async def expect_fk_violation(sm: SM, obj: object) -> None:
    with pytest.raises(IntegrityError) as err:
        async with sm() as s, s.begin():
            s.add(obj)
    assert "foreign key" in str(err.value).lower()


def line_item(
    org: uuid.UUID, inquiry: uuid.UUID, document: uuid.UUID | None, n: int = 1
) -> LineItem:
    return LineItem(
        organization_id=org,
        inquiry_id=inquiry,
        source_document_id=document,
        line_number=n,
        description="Bolt",
        quantity=Decimal("1"),
    )


async def test_line_item_cannot_reference_another_orgs_inquiry(
    sessionmaker: SM, tenants: tuple[Tenant, Tenant]
) -> None:
    a, b = tenants
    await expect_fk_violation(sessionmaker, line_item(a.org, b.inquiry, None))


async def test_line_item_cannot_reference_another_orgs_document(
    sessionmaker: SM, tenants: tuple[Tenant, Tenant]
) -> None:
    a, b = tenants
    await expect_fk_violation(sessionmaker, line_item(a.org, a.inquiry, b.document))
    async with sessionmaker() as s, s.begin():  # control: same-org association works
        s.add(line_item(a.org, a.inquiry, a.document))


async def test_source_document_cannot_attach_to_foreign_inquiry(
    sessionmaker: SM, tenants: tuple[Tenant, Tenant]
) -> None:
    a, b = tenants
    await expect_fk_violation(
        sessionmaker,
        SourceDocument(
            organization_id=a.org,
            inquiry_id=b.inquiry,
            origin_ref="x",
            media_type="text/csv",
            sha256="d" * 64,
            size_bytes=1,
        ),
    )


async def test_quote_cannot_join_foreign_supplier_or_inquiry(
    sessionmaker: SM, tenants: tuple[Tenant, Tenant]
) -> None:
    a, b = tenants
    await expect_fk_violation(
        sessionmaker, Quote(organization_id=a.org, inquiry_id=a.inquiry, supplier_id=b.supplier)
    )
    await expect_fk_violation(
        sessionmaker, Quote(organization_id=a.org, inquiry_id=b.inquiry, supplier_id=a.supplier)
    )


async def test_purchase_order_cannot_use_foreign_supplier(
    sessionmaker: SM, tenants: tuple[Tenant, Tenant]
) -> None:
    a, b = tenants
    await expect_fk_violation(
        sessionmaker, PurchaseOrder(organization_id=a.org, po_number="PO-1", supplier_id=b.supplier)
    )


async def test_role_assignment_cannot_use_foreign_role(
    sessionmaker: SM,
    tenants: tuple[Tenant, Tenant],
    make_user: Callable[[str], Coroutine[Any, Any, uuid.UUID]],
) -> None:
    a, b = tenants
    user = await make_user("u@example.com")
    async with sessionmaker() as s, s.begin():
        role_b = RoleModel(organization_id=b.org, name="buyer")
        s.add(role_b)
        await s.flush()
        role_b_id = role_b.id
    await expect_fk_violation(
        sessionmaker, UserRoleAssignment(organization_id=a.org, user_id=user, role_id=role_b_id)
    )


async def test_unique_constraints_are_per_organization(sessionmaker: SM, make_org: MakeOrg) -> None:
    org1, org2 = await make_org("one"), await make_org("two")
    for org in (org1, org2):  # same reference / hash / PO number may exist in different tenants
        async with sessionmaker() as s, s.begin():
            await InquiryRepository(s, org).add(InquiryCreate(reference="RFQ-1"), created_by=None)
            await SourceDocumentRepository(s, org).add(
                origin_ref="f", media_type="text/csv", sha256=SHA, size_bytes=1
            )
    with pytest.raises(IntegrityError):  # but not twice within one tenant
        async with sessionmaker() as s, s.begin():
            await InquiryRepository(s, org1).add(InquiryCreate(reference="RFQ-1"), created_by=None)
    with pytest.raises(IntegrityError):
        async with sessionmaker() as s, s.begin():
            await SourceDocumentRepository(s, org1).add(
                origin_ref="g", media_type="text/csv", sha256=SHA, size_bytes=1
            )


async def test_repositories_never_return_other_tenants_rows(
    sessionmaker: SM, tenants: tuple[Tenant, Tenant]
) -> None:
    a, b = tenants
    async with sessionmaker() as s:
        assert await InquiryRepository(s, a.org).get(b.inquiry) is None
        assert await InquiryRepository(s, a.org).get_by_reference("RFQ-b") is None
        assert await SupplierRepository(s, a.org).get(b.supplier) is None
        assert await SourceDocumentRepository(s, a.org).get(b.document) is None
        assert await SourceDocumentRepository(s, a.org).get_by_sha256("b" * 64) is None
        assert [i.reference for i in await InquiryRepository(s, a.org).list()] == ["RFQ-a"]
        assert [x.name for x in await SupplierRepository(s, b.org).list()] == ["Supplier b"]
        assert await LineItemRepository(s, a.org).list_for_inquiry(b.inquiry) == []
        assert (
            await SupplierRepository(s, a.org).find_by_exact_normalized_name("  SUPPLIER   B ")
            == []
        )
        assert (
            len(await SupplierRepository(s, b.org).find_by_exact_normalized_name("  SUPPLIER   B "))
            == 1
        )


async def test_new_suppliers_are_never_approved(
    sessionmaker: SM, tenants: tuple[Tenant, Tenant]
) -> None:
    async with sessionmaker() as s:
        supplier = await SupplierRepository(s, tenants[0].org).get(tenants[0].supplier)
        assert supplier is not None and supplier.status is SupplierStatus.PENDING_REVIEW


async def test_line_item_repository_roundtrip_keeps_decimal_precision(
    sessionmaker: SM, tenants: tuple[Tenant, Tenant]
) -> None:
    a, _ = tenants
    async with sessionmaker() as s, s.begin():
        await LineItemRepository(s, a.org).add(
            a.inquiry,
            LineItemCreate(
                line_number=1,
                description="Bolt",
                quantity=Decimal("0.333333"),
                target_unit_price=Decimal("0.1234"),
                currency="EUR",
            ),
            source_document_id=a.document,
        )
    async with sessionmaker() as s:
        [item] = await LineItemRepository(s, a.org).list_for_inquiry(a.inquiry)
        assert item.quantity == Decimal("0.333333") and item.target_unit_price == Decimal("0.1234")
        assert item.created_at.tzinfo is not None


async def test_database_check_constraints(sessionmaker: SM, tenants: tuple[Tenant, Tenant]) -> None:
    a, _ = tenants
    base: dict[str, Any] = dict(
        organization_id=a.org,
        inquiry_id=a.inquiry,
        line_number=1,
        description="x",
        quantity=Decimal("1"),
    )
    for bad in [
        {"quantity": Decimal("0")},
        {"line_number": 0},
        {"target_unit_price": Decimal("-1"), "currency": "EUR"},
        {"target_unit_price": Decimal("1")},  # price without currency
        {"currency": "eur"},
    ]:
        with pytest.raises(IntegrityError) as err:
            async with sessionmaker() as s, s.begin():
                s.add(LineItem(**{**base, **bad}))
        assert "check constraint" in str(err.value).lower()
    with pytest.raises(IntegrityError, match=r"(?i)check constraint"):
        async with sessionmaker() as s, s.begin():
            await s.execute(text("UPDATE suppliers SET status='bogus'"))


# ------------------------------------------------------------------ commercial history


async def make_quote(sm: SM, t: Tenant) -> tuple[uuid.UUID, uuid.UUID]:
    async with sm() as s, s.begin():
        quote, rev = await QuoteRepository(s, t.org).add(
            QuoteCreate(
                inquiry_id=t.inquiry,
                supplier_id=t.supplier,
                first_revision=QuoteRevisionCreate(
                    currency="EUR", total_amount=Decimal("100.5000")
                ),
            )
        )
        return quote.id, rev.id


async def test_quote_revisions_are_numbered_and_preserved(
    sessionmaker: SM, tenants: tuple[Tenant, Tenant]
) -> None:
    a, _ = tenants
    quote_id, _ = await make_quote(sessionmaker, a)
    async with sessionmaker() as s, s.begin():
        await QuoteRepository(s, a.org).add_revision(
            quote_id, QuoteRevisionCreate(currency="EUR", total_amount=Decimal("90"))
        )
    async with sessionmaker() as s:
        repo = QuoteRepository(s, a.org)
        revisions = await repo.list_revisions(quote_id)
        assert [r.revision_number for r in revisions] == [1, 2]
        assert revisions[0].total_amount == Decimal("100.5000")  # original untouched
        latest = await repo.latest_revision(quote_id)
        assert latest is not None and latest.revision_number == 2


async def test_concurrent_revisions_stay_gapless(
    sessionmaker: SM, tenants: tuple[Tenant, Tenant]
) -> None:
    a, _ = tenants
    quote_id, _ = await make_quote(sessionmaker, a)

    async def add(amount: int) -> None:
        async with sessionmaker() as s, s.begin():
            await QuoteRepository(s, a.org).add_revision(
                quote_id, QuoteRevisionCreate(currency="EUR", total_amount=Decimal(amount))
            )

    await asyncio.gather(*(add(i) for i in range(8)))
    async with sessionmaker() as s:
        numbers = [
            r.revision_number for r in await QuoteRepository(s, a.org).list_revisions(quote_id)
        ]
    assert numbers == list(range(1, 10))


async def test_revision_for_foreign_quote_is_refused(
    sessionmaker: SM, tenants: tuple[Tenant, Tenant]
) -> None:
    a, b = tenants
    quote_id, _ = await make_quote(sessionmaker, b)
    async with sessionmaker() as s, s.begin():
        with pytest.raises(LookupError):
            await QuoteRepository(s, a.org).add_revision(
                quote_id, QuoteRevisionCreate(currency="EUR", total_amount=Decimal("1"))
            )


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE quote_revisions SET total_amount = 1",
        "DELETE FROM quote_revisions",
    ],
)
async def test_quote_revisions_are_immutable(
    sessionmaker: SM, tenants: tuple[Tenant, Tenant], statement: str
) -> None:
    await make_quote(sessionmaker, tenants[0])
    with pytest.raises(DBAPIError, match="append-only"):
        async with sessionmaker() as s, s.begin():
            await s.execute(text(statement))
    async with sessionmaker() as s:
        assert (await s.execute(select(QuoteRevision))).scalars().all()


async def test_purchase_order_revisions_and_immutability(
    sessionmaker: SM, tenants: tuple[Tenant, Tenant]
) -> None:
    a, _ = tenants
    async with sessionmaker() as s, s.begin():
        po, rev = await PurchaseOrderRepository(s, a.org).add(
            PurchaseOrderCreate(
                po_number="PO-1",
                supplier_id=a.supplier,
                inquiry_id=a.inquiry,
                first_revision=PurchaseOrderRevisionCreate(
                    currency="EUR", total_amount=Decimal("10")
                ),
            ),
            created_by=None,
        )
        await PurchaseOrderRepository(s, a.org).add_revision(
            po.id, PurchaseOrderRevisionCreate(currency="EUR", total_amount=Decimal("11"))
        )
    async with sessionmaker() as s:
        assert [
            r.revision_number for r in await PurchaseOrderRepository(s, a.org).list_revisions(po.id)
        ] == [1, 2]
    with pytest.raises(DBAPIError, match="append-only"):
        async with sessionmaker() as s, s.begin():
            await s.execute(text("DELETE FROM purchase_order_revisions"))
    assert rev.revision_number == 1


async def test_approval_binds_exact_revision_payload_and_is_immutable(
    sessionmaker: SM,
    tenants: tuple[Tenant, Tenant],
    make_user: Callable[[str], Coroutine[Any, Any, uuid.UUID]],
) -> None:
    a, b = tenants
    actor = await make_user("approver@example.com")
    quote_id, rev_id = await make_quote(sessionmaker, a)
    payload = {"quote_revision_id": str(rev_id), "total_amount": "100.5000", "currency": "EUR"}
    async with sessionmaker() as s, s.begin():
        approval = await ApprovalRepository(s, a.org).record(
            actor_user_id=actor,
            decision=ApprovalDecision.APPROVED,
            rationale="Best price, in budget",
            approved_payload=payload,
            quote_revision_id=rev_id,
        )
    assert approval.payload_sha256 == payload_digest(payload)
    assert payload_digest({"b": 1, "a": 2}) == payload_digest({"a": 2, "b": 1})
    # cross-tenant: org B cannot approve org A's revision
    with pytest.raises(IntegrityError, match="foreign key"):
        async with sessionmaker() as s, s.begin():
            await ApprovalRepository(s, b.org).record(
                actor_user_id=actor,
                decision=ApprovalDecision.APPROVED,
                rationale="x",
                approved_payload=payload,
                quote_revision_id=rev_id,
            )
    # exactly one subject, non-blank rationale
    for kwargs in [{}, {"rationale": "  "}]:
        with pytest.raises(IntegrityError, match="check constraint"):
            async with sessionmaker() as s, s.begin():
                await ApprovalRepository(s, a.org).record(
                    **{
                        "actor_user_id": actor,
                        "decision": ApprovalDecision.APPROVED,
                        "rationale": "ok",
                        "approved_payload": payload,
                        **kwargs,
                    }
                )  # type: ignore[arg-type]
    for statement in ("UPDATE approvals SET rationale='changed'", "DELETE FROM approvals"):
        with pytest.raises(DBAPIError, match="append-only"):
            async with sessionmaker() as s, s.begin():
                await s.execute(text(statement))
    assert quote_id and (await _count(sessionmaker, Approval)) == 1


async def _count(sm: SM, model: type) -> int:
    async with sm() as s:
        return len((await s.execute(select(model))).scalars().all())


# ------------------------------------------------------------------ platform tables


async def test_audit_log_is_append_only(sessionmaker: SM, tenants: tuple[Tenant, Tenant]) -> None:
    a, b = tenants
    async with sessionmaker() as s, s.begin():
        entry = await AuditLogRepository(s, a.org).append(
            action="supplier.created",
            entity_type="supplier",
            entity_id=a.supplier,
            actor_user_id=None,
        )
    for statement in (
        "UPDATE audit_logs SET action='x'",
        "DELETE FROM audit_logs",
        "TRUNCATE audit_logs",
    ):
        with pytest.raises(DBAPIError, match="append-only"):
            async with sessionmaker() as s, s.begin():
                await s.execute(text(statement))
    async with sessionmaker() as s:
        assert [
            e.id for e in await AuditLogRepository(s, a.org).list_for_entity("supplier", a.supplier)
        ] == [entry.id]
        assert await AuditLogRepository(s, b.org).list_for_entity("supplier", a.supplier) == []
        assert (await s.execute(select(AuditLog))).scalars().one().action == "supplier.created"


async def test_outbox_enqueue_is_idempotent_and_claims_once(
    sessionmaker: SM, tenants: tuple[Tenant, Tenant]
) -> None:
    a, b = tenants
    kwargs: dict[str, Any] = dict(
        aggregate_type="quote",
        aggregate_id=uuid.uuid4(),
        event_type="quote.approved",
        payload={"k": 1},
        idempotency_key="approval-1",
    )
    async with sessionmaker() as s, s.begin():
        first = await OutboxRepository(s, a.org).enqueue(**kwargs)
    async with sessionmaker() as s, s.begin():
        again = await OutboxRepository(s, a.org).enqueue(**kwargs)
        other_tenant = await OutboxRepository(s, b.org).enqueue(
            **kwargs
        )  # same key, different tenant: allowed
    assert first[1] is True and again == (first[0], False) and other_tenant[1] is True
    async with sessionmaker() as s, s.begin():
        claimed = await OutboxRepository(s, a.org).claim_pending()
        assert [e.id for e in claimed] == [first[0]]
    async with sessionmaker() as s, s.begin():
        assert await OutboxRepository(s, a.org).claim_pending() == []  # already PROCESSING


async def test_permissions_are_resolved_per_organization(
    sessionmaker: SM,
    tenants: tuple[Tenant, Tenant],
    make_user: Callable[[str], Coroutine[Any, Any, uuid.UUID]],
) -> None:
    from procurement.models import Permission, RolePermission

    a, b = tenants
    user = await make_user("buyer@example.com")
    async with sessionmaker() as s, s.begin():
        perm = Permission(code="quote.approve")
        role = RoleModel(organization_id=a.org, name="approver")
        s.add_all([perm, role])
        await s.flush()
        s.add(RolePermission(role_id=role.id, permission_id=perm.id))
        s.add(UserRoleAssignment(organization_id=a.org, user_id=user, role_id=role.id))
    async with sessionmaker() as s:
        assert await AccessRepository(s, a.org).permission_codes(user) == {"quote.approve"}
        assert await AccessRepository(s, a.org).is_member(user)
        assert await AccessRepository(s, b.org).permission_codes(user) == frozenset()
        assert not await AccessRepository(s, b.org).is_member(user)


async def test_orm_models_have_expected_registry(sessionmaker: SM) -> None:
    async with sessionmaker() as s:
        assert (await s.execute(select(Supplier))).scalars().all() == []
        assert (await s.execute(select(Inquiry))).scalars().all() == []
