"""Shared fixtures for the comparison / approval integration tests."""

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from procurement.api.app import create_app
from procurement.api.deps import PlatformActor
from procurement.core.config import Settings
from procurement.models import (
    Inquiry,
    LineItem,
    Organization,
    OrganizationMembership,
    PlatformAdmin,
    Role,
    Supplier,
    User,
    UserRoleAssignment,
)
from procurement.models.enums import InquiryStatus, SupplierStatus
from procurement.repositories.commercial import QuoteRepository
from procurement.schemas.administration import ProvisionOrganization
from procurement.schemas.commercial import QuoteCreate, QuoteRevisionCreate
from procurement.seed.run import seed
from procurement.services.administration.platform import PlatformAdministration

BUYER = {"X-Dev-User": "omar.haddad@demo.example"}  # comparison.manage + approval.submit
MANAGER = {"X-Dev-User": "maria.keller@demo.example"}  # category manager: also approval.review
VIEWER = {"X-Dev-User": "lena.novak@demo.example"}  # comparison.read only
ADMIN = {"X-Dev-User": "admin@demo.example"}  # administration + every operational permission
OTHER_ADMIN = {"X-Dev-User": "boss@other.example"}
CMP = "/api/v1/comparisons"
APR = "/api/v1/approvals"


def hdr(email: str) -> dict[str, str]:
    return {"X-Dev-User": email}


@dataclass
class World:
    client: httpx.AsyncClient
    sm: async_sessionmaker[AsyncSession]
    org: uuid.UUID
    other_org: uuid.UUID
    inquiry: uuid.UUID
    suppliers: dict[str, uuid.UUID]
    quotes: dict[str, uuid.UUID] = field(default_factory=dict)
    roles: dict[str, uuid.UUID] = field(default_factory=dict)

    async def add_quote(
        self,
        inquiry_id: uuid.UUID,
        supplier: str,
        total: str,
        *,
        currency: str = "EUR",
        lead: int | None = 10,
        valid_until: date | None = None,
        payload: dict[str, Any] | None = None,
    ) -> uuid.UUID:
        async with self.sm() as s:
            quote, _ = await QuoteRepository(s, self.org).add(
                QuoteCreate(
                    inquiry_id=inquiry_id,
                    supplier_id=self.suppliers[supplier],
                    first_revision=QuoteRevisionCreate(
                        currency=currency,
                        total_amount=Decimal(total),
                        lead_time_days=lead,
                        valid_until=valid_until,
                        payload=payload or {},
                    ),
                )
            )
            await s.commit()
            self.quotes[f"{supplier}:{currency}:{total}"] = quote.id
            return quote.id

    async def add_revision(
        self, quote_id: uuid.UUID, total: str, currency: str = "EUR", lead: int | None = 10
    ) -> None:
        async with self.sm() as s:
            await QuoteRepository(s, self.org).add_revision(
                quote_id,
                QuoteRevisionCreate(
                    currency=currency, total_amount=Decimal(total), lead_time_days=lead
                ),
            )
            await s.commit()

    async def make_member(
        self, email: str, *role_names: str, org: uuid.UUID | None = None
    ) -> dict[str, str]:
        """A user with a predefined role (by name) in the demo organization."""
        target = org or self.org
        async with self.sm() as s, s.begin():
            user = (await s.execute(select(User).where(User.email == email))).scalar_one_or_none()
            if user is None:
                user = User(email=email, display_name=email.split("@")[0])
                s.add(user)
                await s.flush()
            s.add(OrganizationMembership(organization_id=target, user_id=user.id))
            await s.flush()
            for name in role_names:
                role = (
                    await s.execute(
                        select(Role).where(Role.organization_id == target, Role.name == name)
                    )
                ).scalar_one()
                s.add(UserRoleAssignment(organization_id=target, user_id=user.id, role_id=role.id))
        return hdr(email)

    async def role_id(self, name: str) -> uuid.UUID:
        async with self.sm() as s:
            return (
                await s.execute(
                    select(Role.id).where(Role.organization_id == self.org, Role.name == name)
                )
            ).scalar_one()

    async def new_inquiry(self, reference: str) -> uuid.UUID:
        async with self.sm() as s, s.begin():
            inquiry = Inquiry(
                organization_id=self.org,
                reference=reference,
                title=reference,
                status=InquiryStatus.OPEN,  # drafts take no quotations
            )
            s.add(inquiry)
            await s.flush()
            s.add(
                LineItem(
                    organization_id=self.org,
                    inquiry_id=inquiry.id,
                    line_number=1,
                    description="Hex bolt M10",
                    quantity=Decimal("100"),
                    unit="pcs",
                )
            )
            return inquiry.id


@pytest.fixture
async def world(
    database_url: str,
    engine: AsyncEngine,
    sessionmaker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> AsyncIterator[World]:
    async with sessionmaker() as session, session.begin():
        await seed(session)
        ops = User(email="platform@ops.example", display_name="Platform Ops")
        session.add(ops)
        await session.flush()
        session.add(PlatformAdmin(user_id=ops.id))
        actor = PlatformActor(ops.id, ops.email, ops.display_name)
        org = (
            await session.execute(select(Organization).where(Organization.slug == "demo-northwind"))
        ).scalar_one()
        demo_org = org.id
    async with sessionmaker() as session:
        other = await PlatformAdministration(session, actor).provision(
            ProvisionOrganization(
                name="Other Corp",
                slug="other-corp",
                first_admin_email="boss@other.example",
                first_admin_name="Other Boss",
            )
        )
    async with sessionmaker() as session, session.begin():
        names = {
            "Acme Fasteners": SupplierStatus.APPROVED,
            "Beta Metals": SupplierStatus.APPROVED,
            "Gamma Supply": SupplierStatus.PENDING_REVIEW,
            "Delta Blocked": SupplierStatus.BLOCKED,
            "Epsilon Corp": SupplierStatus.APPROVED,
        }
        suppliers: dict[str, uuid.UUID] = {}
        for name, status in names.items():
            supplier = Supplier(
                organization_id=demo_org, name=name, normalized_name=name.lower(), status=status
            )
            session.add(supplier)
            await session.flush()
            suppliers[name] = supplier.id
    settings = Settings(database_url=database_url, _env_file=None, storage_dir=str(tmp_path / "u"))
    app = create_app(settings, engine=engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        w = World(c, sessionmaker, demo_org, other.id, uuid.uuid4(), suppliers)
        w.inquiry = await w.new_inquiry("RFQ-100")
        yield w


FUTURE = date.today() + timedelta(days=60)
PAST = date.today() - timedelta(days=3)
