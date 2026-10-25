"""Search orchestration: internal catalog search + cached external discovery + availability.

Cache semantics (all timestamps UTC):
* Discovery results are reused until ``refresh_after`` (DISCOVERY_TTL). Availability evidence is
  cached separately and much shorter (AVAILABILITY_TTL): it ages independently.
* A failed provider call is stored (status FAILED) and not retried until a short cooldown ends.
* ``refresh=True`` bypasses both, except a double-click guard (min refresh interval).
* Every execution is a new row; earlier observations are kept as history.
* GET paths never call a provider. A configured live provider is never replaced by demo data.
"""

import asyncio
import logging
import uuid
from collections import Counter
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy import Select, and_, case, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from procurement.api.deps import Principal
from procurement.core.clock import utcnow
from procurement.core.config import Settings
from procurement.core.errors import AppError, ErrorCode
from procurement.core.text import normalize_name
from procurement.models import (
    AuditLog,
    AvailabilityCheck,
    HistoricalQuote,
    Product,
    SearchCache,
    SearchCacheResult,
    SourceDocument,
    Supplier,
)
from procurement.models.enums import AvailabilityStatus, SearchKind, SearchStatus
from procurement.schemas.products import QuoteOut
from procurement.schemas.search import (
    AvailabilityOut,
    CacheInfo,
    CandidateOut,
    ErrorOut,
    ExternalOut,
    HistoricalQuoteOut,
    IdentityOut,
    InternalMatchOut,
    KnownSupplierOut,
    RunSummary,
    SearchHistoryItem,
    SearchResponse,
)
from procurement.services.catalog import CatalogService, source_label
from procurement.services.search.availability import CheckView, derive_state
from procurement.services.search.identity import (
    CACHE_SCHEMA_VERSION,
    Identity,
    SearchInput,
    build_identity,
    cache_key,
)
from procurement.services.search.providers.base import (
    AvailabilityEvidence,
    Listing,
    ProviderError,
    ProviderQuery,
    SearchProvider,
    clip,
    keep_safe,
)
from procurement.services.search.urlsafety import host_of

logger = logging.getLogger(__name__)

CacheStatus = Literal["fetched", "refreshed", "hit_fresh", "failure_cooldown", "recent_refresh"]
INTERNAL_LIMIT = 10
QUOTE_LIMIT = 30
RUN_HISTORY_LIMIT = 10
HISTORY_LIMIT = 100
MAX_EVIDENCE_TEXT = 500
CLOCK_SKEW = timedelta(minutes=5)


class SearchService:
    def __init__(
        self,
        session: AsyncSession,
        principal: Principal,
        settings: Settings,
        provider: SearchProvider,
    ) -> None:
        self._s = session
        self._p = principal
        self._cfg = settings
        self._provider = provider
        self._org = principal.organization_id

    # ------------------------------------------------------------------ public
    async def search(self, inp: SearchInput) -> SearchResponse:
        identity = await self._identity(inp)
        internal = await self._internal(identity)
        quotes = await self._quotes([m.product.id for m in internal])
        discovery: SearchCache | None = None
        d_status: CacheStatus | None = None
        a_status: CacheStatus | None = None
        if inp.external:
            await self._lock(cache_key(identity, self._provider.name, SearchKind.DISCOVERY))
            discovery, d_status = await self._discover(identity, force=inp.refresh)
            _, a_status = await self._availability(identity, discovery, force=inp.refresh)
            self._s.add(
                AuditLog(
                    organization_id=self._org,
                    actor_user_id=self._p.user_id,
                    action="search.executed",
                    entity_type="search",
                    entity_id=discovery.id,
                    details={
                        "provider": self._provider.name,
                        "demo": self._provider.is_demo,
                        "cache_status": d_status,
                        "availability_cache_status": a_status,
                        "status": discovery.status.value,
                        "forced": inp.refresh,
                    },
                )
            )
            logger.info(
                "search executed",
                extra={
                    "provider": self._provider.name,
                    "cache_status": d_status,
                    "status": discovery.status.value,
                    "forced": inp.refresh,
                },
            )
        await self._s.commit()
        return await self._response(
            identity, internal, quotes, discovery, d_status, a_status, requested=inp.external
        )

    async def refresh(self, search_id: uuid.UUID) -> SearchResponse:
        row = await self._get_row(search_id)
        identity = Identity.from_parameters(row.query, row.normalized_query, row.parameters)
        inp = SearchInput(
            query=identity.query,
            product_code=identity.product_code,
            manufacturer=identity.manufacturer,
            model=identity.model,
            specification=identity.specification,
            region=identity.region,
            currency=identity.currency,
            product_id=identity.product_id,
            refresh=True,
        )
        return await self.search(inp)

    async def get(self, search_id: uuid.UUID) -> SearchResponse:
        """Reopen a stored search. Read-only: no provider call is ever made here."""
        row = await self._get_row(search_id)
        identity = Identity.from_parameters(row.query, row.normalized_query, row.parameters)
        internal = await self._internal(identity)
        quotes = await self._quotes([m.product.id for m in internal])
        return await self._response(
            identity, internal, quotes, row, "history", None, requested=True
        )

    async def history(self, q: str | None) -> list[SearchHistoryItem]:
        now = utcnow()
        stmt: Select[Any] = select(SearchCache).where(
            SearchCache.organization_id == self._org, SearchCache.kind == SearchKind.DISCOVERY
        )
        if q:
            like = f"%{q.replace(chr(92), chr(92) * 2).replace('%', chr(92) + '%')}%"
            stmt = stmt.where(SearchCache.normalized_query.ilike(like, escape="\\"))
        rows = (
            (
                await self._s.execute(
                    stmt.order_by(SearchCache.retrieved_at.desc()).limit(HISTORY_LIMIT)
                )
            )
            .scalars()
            .all()
        )
        ids = [r.id for r in rows]
        counts = await self._result_counts(ids)
        runs: Counter[str] = Counter(
            k
            for (k,) in (
                await self._s.execute(
                    select(SearchCache.cache_key).where(
                        SearchCache.organization_id == self._org,
                        SearchCache.kind == SearchKind.DISCOVERY,
                    )
                )
            ).all()
        )
        return [
            SearchHistoryItem(
                id=r.id,
                query=r.query,
                normalized_query=r.normalized_query,
                provider=r.provider,
                is_demo=r.is_demo,
                status=r.status.value,
                retrieved_at=r.retrieved_at,
                refresh_after=r.refresh_after,
                age_seconds=max(0, int((now - r.retrieved_at).total_seconds())),
                fresh=r.status is SearchStatus.COMPLETED and now < r.refresh_after,
                result_count=counts.get(r.id, 0),
                source_hosts=sorted({host_of(u) for u in r.source_urls if isinstance(u, str)}),
                forced_refresh=r.forced_refresh,
                error_codes=[str(e.get("code")) for e in r.errors if isinstance(e, dict)],
                cache_key=r.cache_key,
                run_count_for_query=runs[r.cache_key],
            )
            for r in rows
        ]

    # ------------------------------------------------------------------ identity & internal
    async def _identity(self, inp: SearchInput) -> Identity:
        product: Product | None = None
        if inp.product_id is not None:
            product = (
                await self._s.execute(
                    select(Product).where(
                        Product.organization_id == self._org, Product.id == inp.product_id
                    )
                )
            ).scalar_one_or_none()
            if product is None:
                raise AppError(ErrorCode.NOT_FOUND, "Product not found.")
        return build_identity(
            inp,
            catalog_name=product.name if product else None,
            catalog_code=product.product_code if product else None,
            catalog_manufacturer=product.manufacturer if product else None,
            catalog_model=product.model if product else None,
        )

    async def _internal(self, identity: Identity) -> list[InternalMatchOut]:
        catalog = CatalogService(self._s, self._org)
        conditions = catalog.filters(identity.query, None, None)
        if identity.manufacturer:
            conditions.append(Product.manufacturer.ilike(_like(identity.manufacturer), escape="\\"))
        if identity.model:
            conditions.append(Product.model.ilike(_like(identity.model), escape="\\"))
        if identity.product_code:
            conditions.append(func.lower(Product.product_code) == identity.product_code.casefold())
        code_keys = {k.casefold() for k in (identity.product_code, identity.query) if k}
        rank = case(
            (func.lower(Product.product_code).in_(code_keys), 0),
            (Product.normalized_name == identity.normalized_query, 1),
            else_=2,
        )
        rows = (
            await self._s.execute(
                select(Product, SourceDocument.origin_ref)
                .outerjoin(
                    SourceDocument,
                    and_(
                        SourceDocument.organization_id == Product.organization_id,
                        SourceDocument.id == Product.source_document_id,
                    ),
                )
                .where(*conditions)
                .order_by(rank, Product.normalized_name, Product.id)
                .limit(INTERNAL_LIMIT)
            )
        ).all()
        items = await catalog.summarize([(p, src) for p, src in rows])
        matches: list[InternalMatchOut] = []
        for (p, _), item in zip(rows, items, strict=True):
            code = (p.product_code or "").casefold()
            if code and code in code_keys:
                reason: Literal["exact product code", "exact name", "text match"] = (
                    "exact product code"
                )
            elif p.normalized_name == identity.normalized_query:
                reason = "exact name"
            else:
                reason = "text match"
            matches.append(InternalMatchOut(product=item, reason=reason))
        return matches

    async def _quotes(self, product_ids: list[uuid.UUID]) -> list[HistoricalQuoteOut]:
        if not product_ids:
            return []
        rows = (
            await self._s.execute(
                select(HistoricalQuote, Supplier, Product.name, SourceDocument.origin_ref)
                .join(
                    Supplier,
                    and_(
                        Supplier.organization_id == HistoricalQuote.organization_id,
                        Supplier.id == HistoricalQuote.supplier_id,
                    ),
                )
                .join(
                    Product,
                    and_(
                        Product.organization_id == HistoricalQuote.organization_id,
                        Product.id == HistoricalQuote.product_id,
                    ),
                )
                .outerjoin(
                    SourceDocument,
                    and_(
                        SourceDocument.organization_id == HistoricalQuote.organization_id,
                        SourceDocument.id == HistoricalQuote.source_document_id,
                    ),
                )
                .where(
                    HistoricalQuote.organization_id == self._org,
                    HistoricalQuote.product_id.in_(product_ids),
                )
                .order_by(HistoricalQuote.quoted_on.desc().nulls_last(), HistoricalQuote.id)
                .limit(QUOTE_LIMIT)
            )
        ).all()
        return [
            HistoricalQuoteOut(
                product_id=q.product_id,
                product_name=name,
                quote=QuoteOut(
                    id=q.id,
                    supplier_id=s.id,
                    supplier_name=s.name,
                    supplier_status=s.status.value,
                    unit_price=q.unit_price,
                    currency=q.currency,
                    quantity=q.quantity,
                    unit_of_measure=q.unit_of_measure,
                    moq=q.moq,
                    lead_time_days=q.lead_time_days,
                    quoted_on=q.quoted_on,
                    source_name=source_label(src),
                    is_demo=q.is_demo,
                ),
            )
            for q, s, name, src in rows
        ]

    # ------------------------------------------------------------------ external: discovery
    async def _lock(self, key: str) -> None:
        """Serialize identical searches so concurrent requests share one provider call."""
        await self._s.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
            {"k": f"search:{self._org}:{key}"},
        )

    async def _latest(self, key: str, kind: SearchKind) -> SearchCache | None:
        return (
            await self._s.execute(
                select(SearchCache)
                .where(
                    SearchCache.organization_id == self._org,
                    SearchCache.cache_key == key,
                    SearchCache.kind == kind,
                )
                .order_by(SearchCache.retrieved_at.desc(), SearchCache.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    def _too_recent(self, latest: SearchCache, now: datetime) -> bool:
        age = (now - latest.created_at).total_seconds()
        return age < self._cfg.search_min_refresh_interval_seconds

    async def _discover(
        self, identity: Identity, *, force: bool
    ) -> tuple[SearchCache, CacheStatus]:
        provider = self._provider
        key = cache_key(identity, provider.name, SearchKind.DISCOVERY)
        latest = await self._latest(key, SearchKind.DISCOVERY)
        now = utcnow()
        if latest is not None:
            if not force and now < latest.refresh_after:
                completed = latest.status is SearchStatus.COMPLETED
                return latest, "hit_fresh" if completed else "failure_cooldown"
            if force and self._too_recent(latest, now):
                return latest, "recent_refresh"

        errors: list[dict[str, str]] = []
        listings: list[Listing] = []
        failed = False
        query = ProviderQuery(
            query=identity.query,
            product_code=identity.product_code,
            manufacturer=identity.manufacturer,
            model=identity.model,
            specification=identity.specification,
            region=identity.region,
            currency=identity.currency,
            max_results=self._cfg.search_max_results,
        )
        try:
            async with asyncio.timeout(self._cfg.search_timeout_seconds + 2):
                found = await provider.discover(query)
            seen: set[str] = set()
            unique = []
            for item in found:
                if item.source_url not in seen:
                    seen.add(item.source_url)
                    unique.append(item)
            listings, dropped = keep_safe(unique[: self._cfg.search_max_results])
            if dropped:
                errors.append(
                    {
                        "code": "UNSAFE_URL_DROPPED",
                        "message": f"{dropped} result(s) with non-public/invalid URLs ignored.",
                    }
                )
        except ProviderError as exc:
            failed = True
            errors.append({"code": exc.code, "message": exc.message})
        except TimeoutError:
            failed = True
            errors.append({"code": "PROVIDER_TIMEOUT", "message": "The search provider timed out."})
        except Exception as exc:  # provider output/behaviour is untrusted; never leak internals
            failed = True
            logger.error("search provider failed", extra={"error_type": type(exc).__name__})
            errors.append(
                {"code": "PROVIDER_ERROR", "message": "The search provider failed unexpectedly."}
            )

        ttl = (
            self._cfg.search_failure_cooldown_seconds if failed else self._cfg.discovery_ttl_seconds
        )
        row = SearchCache(
            organization_id=self._org,
            cache_key=key,
            kind=SearchKind.DISCOVERY,
            query=identity.query,
            normalized_query=identity.normalized_query,
            parameters=identity.as_parameters(),
            provider=provider.name,
            is_demo=provider.is_demo,
            status=SearchStatus.FAILED if failed else SearchStatus.COMPLETED,
            retrieved_at=now,
            refresh_after=now + timedelta(seconds=ttl),
            source_urls=[item.source_url for item in listings],
            errors=errors,
            schema_version=CACHE_SCHEMA_VERSION,
            forced_refresh=force,
            requested_by_user_id=self._p.user_id,
        )
        self._s.add(row)
        await self._s.flush()  # no ORM relationships: parent must exist before its children
        for item in listings:
            self._s.add(
                SearchCacheResult(
                    organization_id=self._org,
                    search_cache_id=row.id,
                    supplier_name=clip(item.supplier_name, 300),
                    source_url=item.source_url,
                    title=clip(item.title, 500),
                    snippet=clip(item.snippet, 1000),
                    reported_price=item.price,
                    currency=item.currency if item.price is not None else None,
                    moq=item.moq,
                    lead_time_days=item.lead_time_days,
                    observed_at=now,
                    raw=item.raw,
                )
            )
        await self._s.flush()
        return row, "refreshed" if force else "fetched"

    # ------------------------------------------------------------------ external: availability
    async def _results(self, search_id: uuid.UUID) -> list[SearchCacheResult]:
        rows = (
            (
                await self._s.execute(
                    select(SearchCacheResult).where(
                        SearchCacheResult.organization_id == self._org,
                        SearchCacheResult.search_cache_id == search_id,
                    )
                )
            )
            .scalars()
            .all()
        )
        return sorted(rows, key=lambda r: (_rank(r), r.source_url))

    async def _checks(self, run_id: uuid.UUID) -> dict[str, AvailabilityCheck]:
        rows = (
            await self._s.execute(
                select(AvailabilityCheck).where(
                    AvailabilityCheck.organization_id == self._org,
                    AvailabilityCheck.search_cache_id == run_id,
                )
            )
        ).scalars()
        return {c.source_url: c for c in rows if c.source_url}

    async def _availability(
        self, identity: Identity, discovery: SearchCache, *, force: bool
    ) -> tuple[SearchCache | None, CacheStatus | None]:
        provider = self._provider
        if not provider.supports_availability or discovery.status is not SearchStatus.COMPLETED:
            return None, None
        results = await self._results(discovery.id)
        if not results:
            return None, None
        key = cache_key(identity, provider.name, SearchKind.AVAILABILITY)
        latest = await self._latest(key, SearchKind.AVAILABILITY)
        now = utcnow()
        urls = {r.source_url for r in results}
        if latest is not None:
            covered = set((await self._checks(latest.id)).keys())
            if not force and now < latest.refresh_after:
                if latest.status is SearchStatus.FAILED:
                    return latest, "failure_cooldown"
                if urls <= covered:
                    return latest, "hit_fresh"
            if force and self._too_recent(latest, now) and urls <= covered:
                return latest, "recent_refresh"

        listings = [
            Listing(source_url=r.source_url, supplier_name=r.supplier_name, title=r.title)
            for r in results
        ]
        errors: list[dict[str, str]] = []
        evidence: dict[str, AvailabilityEvidence] = {}
        failed = False
        try:
            async with asyncio.timeout(self._cfg.search_timeout_seconds + 2):
                evidence = await provider.check_availability(listings)
        except ProviderError as exc:
            failed = True
            errors.append({"code": exc.code, "message": exc.message})
        except TimeoutError:
            failed = True
            errors.append(
                {"code": "PROVIDER_TIMEOUT", "message": "The availability check timed out."}
            )
        except Exception as exc:
            failed = True
            logger.error("availability check failed", extra={"error_type": type(exc).__name__})
            errors.append(
                {"code": "PROVIDER_ERROR", "message": "The availability check failed unexpectedly."}
            )
        ttl = (
            self._cfg.search_failure_cooldown_seconds
            if failed
            else self._cfg.availability_ttl_seconds
        )
        run = SearchCache(
            organization_id=self._org,
            cache_key=key,
            kind=SearchKind.AVAILABILITY,
            query=identity.query,
            normalized_query=identity.normalized_query,
            parameters=identity.as_parameters(),
            provider=provider.name,
            is_demo=provider.is_demo,
            status=SearchStatus.FAILED if failed else SearchStatus.COMPLETED,
            retrieved_at=now,
            refresh_after=now + timedelta(seconds=ttl),
            source_urls=sorted(urls),
            errors=errors,
            schema_version=CACHE_SCHEMA_VERSION,
            forced_refresh=force,
            requested_by_user_id=self._p.user_id,
        )
        self._s.add(run)
        await self._s.flush()
        if not failed:
            window = timedelta(seconds=self._cfg.availability_ttl_seconds)
            for r in results:
                ev = evidence.get(r.source_url)
                # Evidence must be about this very listing; its timestamp can't be in the future.
                if ev is not None and ev.source_url == r.source_url:
                    status = {
                        "in_stock": AvailabilityStatus.AVAILABLE,
                        "out_of_stock": AvailabilityStatus.UNAVAILABLE,
                    }.get(ev.status, AvailabilityStatus.UNKNOWN)
                    checked = min(ev.checked_at, now + CLOCK_SKEW)
                    text_ = clip(ev.text, MAX_EVIDENCE_TEXT)
                else:
                    status, checked, text_ = AvailabilityStatus.UNKNOWN, now, None
                self._s.add(
                    AvailabilityCheck(
                        organization_id=self._org,
                        search_cache_id=run.id,
                        product_id=identity.product_id,
                        supplier_name=r.supplier_name,
                        source_url=r.source_url,
                        status=status,
                        evidence=text_,
                        checked_at=checked,
                        valid_until=checked + window,
                        is_demo=provider.is_demo,
                    )
                )
        await self._s.flush()
        return run, "refreshed" if force else "fetched"

    # ------------------------------------------------------------------ response
    async def _get_row(self, search_id: uuid.UUID) -> SearchCache:
        row = (
            await self._s.execute(
                select(SearchCache).where(
                    SearchCache.organization_id == self._org,
                    SearchCache.id == search_id,
                    SearchCache.kind == SearchKind.DISCOVERY,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise AppError(ErrorCode.NOT_FOUND, "Search not found.")
        return row

    async def _result_counts(self, ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
        if not ids:
            return {}
        rows = await self._s.execute(
            select(SearchCacheResult.search_cache_id, func.count())
            .where(
                SearchCacheResult.organization_id == self._org,
                SearchCacheResult.search_cache_id.in_(ids),
            )
            .group_by(SearchCacheResult.search_cache_id)
        )
        return {k: n for k, n in rows.all()}

    def _cache_info(
        self, row: SearchCache, status: CacheStatus | Literal["history"], now: datetime
    ) -> CacheInfo:
        return CacheInfo(
            search_id=row.id,
            kind=row.kind.value,
            provider=row.provider,
            is_demo=row.is_demo,
            status=row.status.value,
            cache_status=status,
            retrieved_at=row.retrieved_at,
            refresh_after=row.refresh_after,
            age_seconds=max(0, int((now - row.retrieved_at).total_seconds())),
            fresh=row.status is SearchStatus.COMPLETED and now < row.refresh_after,
            forced_refresh=row.forced_refresh,
            errors=[
                ErrorOut(code=str(e.get("code")), message=str(e.get("message")))
                for e in row.errors
                if isinstance(e, dict)
            ],
        )

    async def _response(
        self,
        identity: Identity,
        internal: list[InternalMatchOut],
        quotes: list[HistoricalQuoteOut],
        discovery: SearchCache | None,
        d_status: CacheStatus | Literal["history"] | None,
        a_status: CacheStatus | None,
        *,
        requested: bool,
    ) -> SearchResponse:
        now = utcnow()
        provider = self._provider
        candidates: list[CandidateOut] = []
        d_info = a_info = None
        previous: list[RunSummary] = []
        if discovery is not None and d_status is not None:
            d_info = self._cache_info(discovery, d_status, now)
            results = await self._results(discovery.id)
            akey = cache_key(identity, provider.name, SearchKind.AVAILABILITY)
            a_run = await self._latest(akey, SearchKind.AVAILABILITY)
            checks: dict[str, AvailabilityCheck] = {}
            if a_run is not None and discovery.provider == provider.name:
                checks = await self._checks(a_run.id)
                a_info = self._cache_info(
                    a_run, "history" if d_status == "history" else (a_status or "hit_fresh"), now
                )
            known = await self._known_suppliers([r.supplier_name for r in results])
            for r in results:
                candidates.append(
                    self._candidate(
                        r,
                        checks.get(r.source_url),
                        known,
                        discovery.is_demo,
                        discovery.provider == provider.name and provider.supports_availability,
                        now,
                    )
                )
            previous = await self._previous_runs(discovery)
        if provider.is_demo:
            notice = "DEMO DATA: fictional sample suppliers and prices. This is not live research."
        else:
            notice = f"Live results from {provider.name}. A listing is not proof of price or stock."
        if not requested:
            notice = "External search was not requested."
        basis: Literal["catalog product", "typed input"] = (
            "catalog product" if identity.product_id else "typed input"
        )
        return SearchResponse(
            search_id=discovery.id if discovery else None,
            identity=IdentityOut(
                query=identity.query,
                normalized_query=identity.normalized_query,
                product_code=identity.product_code,
                manufacturer=identity.manufacturer,
                model=identity.model,
                specification=identity.specification,
                region=identity.region,
                currency=identity.currency,
                catalog_product_id=identity.product_id,
                basis=basis,
            ),
            internal_matches=internal,
            historical_quotes=quotes,
            external=ExternalOut(
                mode="demo" if (discovery.is_demo if discovery else provider.is_demo) else "live",
                provider=discovery.provider if discovery else provider.name,
                requested=requested,
                notice=notice,
                discovery=d_info,
                availability=a_info,
                candidates=candidates,
            ),
            previous_runs=previous,
        )

    async def _known_suppliers(self, names: list[str | None]) -> dict[str, Supplier]:
        norms = {normalize_name(n) for n in names if n}
        if not norms:
            return {}
        rows = (
            await self._s.execute(
                select(Supplier).where(
                    Supplier.organization_id == self._org, Supplier.normalized_name.in_(norms)
                )
            )
        ).scalars()
        return {s.normalized_name: s for s in rows}

    def _candidate(
        self,
        r: SearchCacheResult,
        check: AvailabilityCheck | None,
        known: dict[str, Supplier],
        is_demo: bool,
        availability_supported: bool,
        now: datetime,
    ) -> CandidateOut:
        view = (
            CheckView(
                check.status, check.evidence, check.source_url, check.checked_at, check.valid_until
            )
            if check
            else None
        )
        state, label = derive_state(
            view, provider_checks_availability=availability_supported, now=now
        )
        supplier = known.get(normalize_name(r.supplier_name)) if r.supplier_name else None
        notes: list[str] = []
        if is_demo:
            notes.append("Demo data: fictional listing")
        if r.supplier_name is None:
            notes.append("Supplier identity not verified (source site only)")
        elif supplier is None:
            notes.append("Not a known supplier; unverified")
        if r.reported_price is None:
            notes.append("Price not reported by the source")
        if r.moq is None:
            notes.append("Minimum order quantity not reported")
        if r.lead_time_days is None:
            notes.append("Lead time not reported")
        return CandidateOut(
            result_id=r.id,
            supplier_name=r.supplier_name,
            source_host=host_of(r.source_url),
            source_url=r.source_url,
            title=r.title,
            snippet=r.snippet,
            reported_price=r.reported_price,
            currency=r.currency,
            moq=r.moq,
            lead_time_days=r.lead_time_days,
            observed_at=r.observed_at,
            availability=AvailabilityOut(
                state=state.value,
                label=label,
                evidence=check.evidence if check else None,
                checked_at=check.checked_at if check else None,
                valid_until=check.valid_until if check else None,
                is_demo=bool(check.is_demo) if check else is_demo,
            ),
            known_supplier=KnownSupplierOut(
                id=supplier.id, name=supplier.name, status=supplier.status.value
            )
            if supplier
            else None,
            uncertainty=notes,
        )

    async def _previous_runs(self, current: SearchCache) -> list[RunSummary]:
        rows = (
            (
                await self._s.execute(
                    select(SearchCache)
                    .where(
                        SearchCache.organization_id == self._org,
                        SearchCache.cache_key == current.cache_key,
                        SearchCache.kind == SearchKind.DISCOVERY,
                        SearchCache.id != current.id,
                    )
                    .order_by(SearchCache.retrieved_at.desc())
                    .limit(RUN_HISTORY_LIMIT)
                )
            )
            .scalars()
            .all()
        )
        counts = await self._result_counts([r.id for r in rows])
        return [
            RunSummary(
                id=r.id,
                retrieved_at=r.retrieved_at,
                status=r.status.value,
                forced_refresh=r.forced_refresh,
                result_count=counts.get(r.id, 0),
                provider=r.provider,
            )
            for r in rows
        ]


def _like(value: str) -> str:
    return "%" + value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _rank(r: SearchCacheResult) -> int:
    value = r.raw.get("rank") if isinstance(r.raw, dict) else None
    return value if isinstance(value, int) else 10_000
