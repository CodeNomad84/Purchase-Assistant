import uuid
from collections.abc import Sequence

from sqlalchemy import select

from procurement.core.text import normalize_name
from procurement.models import Inquiry, LineItem, SourceDocument, Supplier
from procurement.models.enums import DocumentStatus, InquiryStatus, SupplierStatus
from procurement.repositories.base import TenantRepository
from procurement.schemas.catalog import InquiryCreate, LineItemCreate, SupplierCreate


class SupplierRepository(TenantRepository):
    async def add(self, data: SupplierCreate) -> Supplier:
        supplier = Supplier(
            organization_id=self._org,
            name=data.name,
            normalized_name=normalize_name(data.name),
            status=SupplierStatus.PENDING_REVIEW,  # never APPROVED on creation
            email=data.email,
            country_code=data.country_code,
            tax_id=data.tax_id,
            is_trusted=data.is_trusted,
            credit_rating=data.credit_rating,
            payment_terms=data.payment_terms,
            incoterms=data.incoterms,
        )
        self._session.add(supplier)
        await self._session.flush()
        return supplier

    async def get(self, supplier_id: uuid.UUID) -> Supplier | None:
        stmt = select(Supplier).where(
            Supplier.organization_id == self._org, Supplier.id == supplier_id
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def list(
        self, *, status: SupplierStatus | None = None, limit: int = 100, offset: int = 0
    ) -> Sequence[Supplier]:
        stmt = select(Supplier).where(Supplier.organization_id == self._org)
        if status is not None:
            stmt = stmt.where(Supplier.status == status)
        stmt = stmt.order_by(Supplier.normalized_name, Supplier.id).limit(limit).offset(offset)
        return (await self._session.execute(stmt)).scalars().all()

    async def find_by_exact_normalized_name(self, name: str) -> Sequence[Supplier]:
        stmt = select(Supplier).where(
            Supplier.organization_id == self._org,
            Supplier.normalized_name == normalize_name(name),
        )
        return (await self._session.execute(stmt)).scalars().all()


class InquiryRepository(TenantRepository):
    async def add(self, data: InquiryCreate, *, created_by: uuid.UUID | None) -> Inquiry:
        inquiry = Inquiry(
            organization_id=self._org,
            reference=data.reference,
            title=data.title,
            status=InquiryStatus.DRAFT,
            created_by_user_id=created_by,
        )
        self._session.add(inquiry)
        await self._session.flush()
        return inquiry

    async def get(self, inquiry_id: uuid.UUID) -> Inquiry | None:
        stmt = select(Inquiry).where(Inquiry.organization_id == self._org, Inquiry.id == inquiry_id)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_by_reference(self, reference: str) -> Inquiry | None:
        stmt = select(Inquiry).where(
            Inquiry.organization_id == self._org, Inquiry.reference == reference
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def list(self, *, limit: int = 100, offset: int = 0) -> Sequence[Inquiry]:
        stmt = (
            select(Inquiry)
            .where(Inquiry.organization_id == self._org)
            .order_by(Inquiry.created_at.desc(), Inquiry.id)
            .limit(limit)
            .offset(offset)
        )
        return (await self._session.execute(stmt)).scalars().all()


class SourceDocumentRepository(TenantRepository):
    async def get(self, document_id: uuid.UUID) -> SourceDocument | None:
        stmt = select(SourceDocument).where(
            SourceDocument.organization_id == self._org, SourceDocument.id == document_id
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_by_sha256(self, sha256: str) -> SourceDocument | None:
        stmt = select(SourceDocument).where(
            SourceDocument.organization_id == self._org, SourceDocument.sha256 == sha256
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def add(
        self,
        *,
        origin_ref: str,
        media_type: str,
        sha256: str,
        size_bytes: int,
        inquiry_id: uuid.UUID | None = None,
        storage_uri: str | None = None,
    ) -> SourceDocument:
        document = SourceDocument(
            organization_id=self._org,
            inquiry_id=inquiry_id,
            origin_ref=origin_ref,
            storage_uri=storage_uri,
            media_type=media_type,
            sha256=sha256,
            size_bytes=size_bytes,
            status=DocumentStatus.REGISTERED,
        )
        self._session.add(document)
        await self._session.flush()
        return document


class LineItemRepository(TenantRepository):
    async def add(
        self,
        inquiry_id: uuid.UUID,
        data: LineItemCreate,
        *,
        source_document_id: uuid.UUID | None = None,
    ) -> LineItem:
        item = LineItem(
            organization_id=self._org,
            inquiry_id=inquiry_id,
            source_document_id=source_document_id,
            **data.model_dump(),
        )
        self._session.add(item)
        await self._session.flush()
        return item

    async def get(self, line_item_id: uuid.UUID) -> LineItem | None:
        stmt = select(LineItem).where(
            LineItem.organization_id == self._org, LineItem.id == line_item_id
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def list_for_inquiry(self, inquiry_id: uuid.UUID) -> Sequence[LineItem]:
        stmt = (
            select(LineItem)
            .where(LineItem.organization_id == self._org, LineItem.inquiry_id == inquiry_id)
            .order_by(LineItem.line_number)
        )
        return (await self._session.execute(stmt)).scalars().all()
