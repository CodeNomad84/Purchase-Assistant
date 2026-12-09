"""Automation behind "upload -> search": search the web for what one confirmed import created.

The reviewer confirms a file; this runs the ordinary, grounded discovery search once per new
product, so the comparison screen has live offers without anyone retyping product names. Each
product keeps its own search run - its own cache entry, audit line and history row - because that
is exactly what a member would get by searching that product by hand.

Two promises hold here:
* The engine is chosen by the same rule as a single search (an explicit ``mode`` wins; otherwise the
  paid provider if configured, else the free one). A free run never claims paid-grade evidence.
* One product failing never hides the others: the failure is reported on that row, and the rest of
  the import is still searched.
"""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from procurement.api.deps import Principal
from procurement.core.config import Settings
from procurement.core.errors import AppError, ErrorCode
from procurement.models import Product
from procurement.models.enums import ImportJobStatus
from procurement.models.review import ImportJob
from procurement.schemas.search import FromImportItem, FromImportOut
from procurement.services.search.identity import SearchInput, SearchMode
from procurement.services.search.providers.base import SearchProvider
from procurement.services.search.service import SearchService


class FromImportSearch:
    """Run one discovery search per product created by a confirmed import."""

    def __init__(
        self,
        session: AsyncSession,
        principal: Principal,
        settings: Settings,
        provider: SearchProvider,
        free_provider: SearchProvider | None = None,
    ) -> None:
        self._s = session
        self._p = principal
        self._cfg = settings
        self._paid = provider
        self._free = free_provider
        self._org = principal.organization_id

    async def run(
        self, job_id: uuid.UUID, *, mode: SearchMode | None, max_products: int, external: bool
    ) -> FromImportOut:
        job = await self._job(job_id)
        products = await self._products(job.id, max_products)
        if not products:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "This import created no products, so there is nothing to search for.",
            )
        items = [await self._one(p, mode=mode, external=external) for p in products]
        searched = sum(1 for i in items if i.error is None)
        return FromImportOut(
            job_id=job.id,
            mode=mode,
            requested_external=external,
            items=items,
            searched=searched,
            failed=len(items) - searched,
        )

    async def _job(self, job_id: uuid.UUID) -> ImportJob:
        """The import must exist in this organization and be confirmed: nothing existed before."""
        job = (
            await self._s.execute(
                select(ImportJob).where(
                    ImportJob.organization_id == self._org, ImportJob.id == job_id
                )
            )
        ).scalar_one_or_none()
        if job is None:
            raise AppError(ErrorCode.NOT_FOUND, "That import does not exist.")
        if job.status is not ImportJobStatus.CONFIRMED:
            raise AppError(
                ErrorCode.SEARCH_INVALID,
                "Only a confirmed import can be searched for suppliers.",
            )
        return job

    async def _products(self, job_id: uuid.UUID, max_products: int) -> list[Product]:
        """Exactly the products this import created, bounded by ``max_products``."""
        rows = (
            await self._s.execute(
                select(Product)
                .where(
                    Product.organization_id == self._org,
                    Product.provenance.is_not(None),
                    Product.provenance["import_job_id"].astext == str(job_id),
                )
                .order_by(Product.name)
                .limit(max_products)
            )
        ).scalars()
        return list(rows)

    async def _one(
        self, product: Product, *, mode: SearchMode | None, external: bool
    ) -> FromImportItem:
        service = SearchService(self._s, self._p, self._cfg, self._paid, self._free)
        try:
            response = await service.search(
                SearchInput(
                    query=product.name,
                    product_id=product.id,
                    mode=mode,
                    external=external,
                )
            )
        except AppError as exc:
            # A product that cannot be searched is one failed row, not a failed import; the session
            # is rolled back so the next product starts from a clean transaction.
            await self._s.rollback()
            return FromImportItem(
                product_id=product.id,
                product_name=product.name,
                search_id=None,
                search_mode=None,
                provider=None,
                mode=None,
                notice=None,
                candidates=0,
                top_supplier=None,
                top_price=None,
                top_currency=None,
                top_url=None,
                error=exc.message,
            )
        top = response.external.candidates[0] if response.external.candidates else None
        return FromImportItem(
            product_id=product.id,
            product_name=product.name,
            search_id=response.search_id,
            search_mode=response.external.search_mode,
            provider=response.external.provider,
            mode=response.external.mode,
            notice=response.external.notice,
            candidates=len(response.external.candidates),
            top_supplier=top.supplier_name if top else None,
            top_price=top.reported_price if top else None,
            top_currency=top.currency if top else None,
            top_url=top.source_url if top else None,
            error=None,
        )
