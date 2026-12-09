"""Request line items: the uploaded ask, and the supplier search each line triggers by itself.

Flow: the sales member uploads the customer's request sheet -> the rows are read by the same
deterministic CSV/XLSX parsers as supplier imports -> one ``SalesRequestItem`` per accepted line ->
a supplier search runs for each line in the background and its stored results are linked back as
``SalesRequestItemCandidate`` rows. Nothing is inferred: a line without a name or with a broken
quantity is reported, not repaired, and a failed search is recorded on the line instead of leaving
it silently empty.

Confidentiality is inherited from the request: a request the caller may not see is "not found",
and its line items and discovered suppliers are equally invisible.
"""

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator, Sequence
from pathlib import Path

from pydantic import ValidationError
from sqlalchemy import delete, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from procurement.api.deps import Principal
from procurement.core.clock import utcnow
from procurement.core.config import Settings
from procurement.core.errors import AppError, ErrorCode
from procurement.legacy.models import FileKind, Issue, ParseOptions, RawRecord
from procurement.legacy.parsers.factory import parser_for
from procurement.models import (
    AuditLog,
    SalesRequest,
    SalesRequestItem,
    SalesRequestItemCandidate,
    SearchCacheResult,
    SourceDocument,
)
from procurement.models.enums import DocumentStatus
from procurement.models.enums import SalesRequestStatus as S
from procurement.schemas.imports import IssueOut
from procurement.schemas.sales import (
    RequestItemCandidateOut,
    RequestItemOut,
    RequestItemsOut,
    RequestItemsSearchOut,
)
from procurement.services.imports.files import (
    MEDIA_TYPES,
    FileStorage,
    MalwareScanner,
    detect_csv_options,
    kind_for,
    safe_display_name,
)
from procurement.services.imports.mapping import header_score
from procurement.services.sales.request_items import RequestedItem, extract_items, map_headers
from procurement.services.sales.service import MANAGE_QUOTE, READ_QUOTE, SalesService
from procurement.services.search.identity import SearchInput
from procurement.services.search.providers.base import SearchProvider
from procurement.services.search.service import SearchService

logger = logging.getLogger(__name__)

# A request file is read row by row from a real table, so only formats with a header row are
# accepted here. A PDF is refused like an image is: a scan has no text layer at all, and even a
# text PDF is the document the customer sent, not a spreadsheet of lines. The importer reads PDFs.
REQUEST_ITEM_KINDS = (FileKind.CSV, FileKind.XLSX, FileKind.XLS, FileKind.DOCX)
MAX_CANDIDATES = 5  # per requested line: a short, reviewable shortlist, not a data dump
MAX_REPORTED_ISSUES = 20
SOURCE_PARSER_NAME = "request_items"
SOURCE_PARSER_VERSION = "1"


def _issues_out(issues: Sequence[Issue]) -> list[IssueOut]:
    return [
        IssueOut(code=i.code, message=i.message, field=i.field, severity=i.severity)
        for i in issues[:MAX_REPORTED_ISSUES]
    ]


class SalesRequestItemService:
    """Upload, read and search the line items of one sales request."""

    def __init__(
        self,
        session: AsyncSession,
        principal: Principal,
        settings: Settings,
        storage: FileStorage,
        scanner: MalwareScanner,
    ) -> None:
        self._s = session
        self._p = principal
        self._settings = settings
        self._storage = storage
        self._scanner = scanner
        self._org = principal.organization_id

    # ------------------------------------------------------------------ shared lookups
    async def _request(self, request_id: uuid.UUID) -> SalesRequest:
        """Hidden and missing are the same answer (confidentiality is enforced by SalesService)."""
        return await SalesService(self._s, self._p).visible_request(request_id)

    async def _items(self, request_id: uuid.UUID) -> list[SalesRequestItem]:
        result = await self._s.execute(
            select(SalesRequestItem)
            .where(
                SalesRequestItem.organization_id == self._org,
                SalesRequestItem.sales_request_id == request_id,
            )
            .order_by(SalesRequestItem.line_number)
        )
        return list(result.scalars())

    async def _find_document(self, sha: str) -> SourceDocument | None:
        return (
            await self._s.execute(
                select(SourceDocument).where(
                    SourceDocument.organization_id == self._org, SourceDocument.sha256 == sha
                )
            )
        ).scalar_one_or_none()

    # ------------------------------------------------------------------ read
    async def list_items(self, request_id: uuid.UUID) -> RequestItemsOut:
        self._p.require(READ_QUOTE)
        request = await self._request(request_id)
        items = await self._items(request.id)
        candidates = await self._candidates([i.id for i in items])
        return RequestItemsOut(
            request_id=request.id,
            source_document_id=items[0].source_document_id if items else None,
            duplicate=False,
            items=[self._item_out(i, candidates.get(i.id, [])) for i in items],
            issues=[],
        )

    async def _candidates(
        self, item_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, list[RequestItemCandidateOut]]:
        if not item_ids:
            return {}
        rows = (
            await self._s.execute(
                select(SalesRequestItemCandidate, SearchCacheResult)
                .join(
                    SearchCacheResult,
                    (SearchCacheResult.organization_id == SalesRequestItemCandidate.organization_id)
                    & (SearchCacheResult.id == SalesRequestItemCandidate.search_cache_result_id),
                )
                .where(
                    SalesRequestItemCandidate.organization_id == self._org,
                    SalesRequestItemCandidate.sales_request_item_id.in_(item_ids),
                )
                .order_by(
                    SalesRequestItemCandidate.sales_request_item_id,
                    SalesRequestItemCandidate.rank,
                )
            )
        ).all()
        grouped: dict[uuid.UUID, list[RequestItemCandidateOut]] = {}
        for link, result in rows:
            grouped.setdefault(link.sales_request_item_id, []).append(
                RequestItemCandidateOut(
                    result_id=result.id,
                    rank=link.rank,
                    supplier_name=result.supplier_name,
                    source_url=result.source_url,
                    title=result.title,
                    reported_price=result.reported_price,
                    currency=result.currency,
                    observed_at=result.observed_at,
                )
            )
        return grouped

    def _item_out(
        self, item: SalesRequestItem, candidates: list[RequestItemCandidateOut]
    ) -> RequestItemOut:
        return RequestItemOut(
            id=item.id,
            line_number=item.line_number,
            name=item.name,
            product_code=item.product_code,
            manufacturer=item.manufacturer,
            model=item.model,
            quantity=item.quantity,
            unit=item.unit,
            searched_at=item.searched_at,
            search_error=item.search_error,
            candidates=candidates,
        )

    # ------------------------------------------------------------------ upload
    async def upload(
        self,
        request_id: uuid.UUID,
        filename: str,
        chunks: AsyncIterator[bytes],
        encoding: str | None,
    ) -> RequestItemsOut:
        """Register the customer's request file and turn each readable row into a line item.

        Re-uploading the identical file is idempotent (``duplicate=True``); a different file on a
        request that already has lines is refused rather than merged, so the quotation basis can
        never silently change.
        """
        self._p.require(MANAGE_QUOTE)
        request = await self._request(request_id)
        if request.status is not S.DRAFT:
            raise AppError(
                ErrorCode.SALES_INVALID_STATE, "Line items can only be added to a draft request."
            )
        kind = kind_for(filename)
        if kind not in REQUEST_ITEM_KINDS:
            raise AppError(
                ErrorCode.UNSUPPORTED_FILE_TYPE,
                "Upload the customer request as CSV, XLSX, XLS or DOCX. A PDF or a scanned image "
                "cannot be read here: upload the export of the document instead.",
            )
        display = safe_display_name(filename)
        scan_result: list[str] = []

        async def scan_temp(tmp: Path) -> None:
            scan_result.append(await self._scanner.scan(tmp))

        stored, path = await self._storage.save(
            self._org, chunks, kind, self._settings.max_upload_bytes, inspect=scan_temp
        )
        scan = scan_result[0] if scan_result else "not_configured"

        existing = await self._items(request.id)
        doc = await self._find_document(stored.sha256)
        if existing:
            if doc is not None and all(i.source_document_id == doc.id for i in existing):
                current = await self.list_items(request.id)
                return current.model_copy(update={"duplicate": True})
            raise AppError(
                ErrorCode.SALES_CONFLICT,
                "This request already has line items from another file. Create a new request for "
                "this document instead.",
            )
        if doc is None:
            doc = SourceDocument(
                organization_id=self._org,
                origin_ref=display,
                storage_uri=stored.uri,
                media_type=MEDIA_TYPES[kind],
                sha256=stored.sha256,
                size_bytes=stored.size_bytes,
                status=DocumentStatus.REGISTERED,
            )
            self._s.add(doc)
            try:
                await self._s.flush()
            except IntegrityError:  # concurrent upload of the identical file
                await self._s.rollback()
                doc = await self._find_document(stored.sha256)
                if doc is None:
                    raise

        options = detect_csv_options(path, encoding) if kind is FileKind.CSV else ParseOptions()
        items, issues = await asyncio.to_thread(
            self._extract, path, kind, doc.sha256, doc.origin_ref, options
        )
        if not items:
            detail = "; ".join(i.message for i in issues[:5]) or "no readable rows"
            raise AppError(
                ErrorCode.VALIDATION_FAILED, f"No line items could be read from the file: {detail}"
            )

        for item in items:
            self._s.add(
                SalesRequestItem(
                    organization_id=self._org,
                    sales_request_id=request.id,
                    source_document_id=doc.id,
                    line_number=item.line_number,
                    name=item.name,
                    normalized_name=item.normalized_name,
                    product_code=item.product_code,
                    manufacturer=item.manufacturer,
                    model=item.model,
                    quantity=item.quantity,
                    unit=item.unit,
                )
            )
        doc.parser_name = SOURCE_PARSER_NAME
        doc.parser_version = SOURCE_PARSER_VERSION
        doc.status = DocumentStatus.PARSED_WITH_ERRORS if issues else DocumentStatus.PARSED
        doc.processing_errors = [i.model_dump() for i in _issues_out(issues)]
        self._s.add(
            AuditLog(
                organization_id=self._org,
                actor_user_id=self._p.user_id,
                action="sales_request.items.uploaded",
                entity_type="sales_request",
                entity_id=request.id,
                details={
                    "source_document_id": str(doc.id),
                    "accepted": len(items),
                    "rejected": len(issues),
                    "scan": scan,
                },
            )
        )
        await self._s.commit()
        logger.info(
            "request items extracted",
            extra={"request": str(request.id), "accepted": len(items), "issues": len(issues)},
        )
        return RequestItemsOut(
            request_id=request.id,
            source_document_id=doc.id,
            duplicate=False,
            items=[self._item_out(item, []) for item in await self._items(request.id)],
            issues=_issues_out(issues),
        )

    @staticmethod
    def _extract(
        path: Path, kind: FileKind, sha: str, name: str, options: ParseOptions
    ) -> tuple[list[RequestedItem], list[Issue]]:
        """Parse the file, then read each table's own header row (a header is never guessed)."""
        parser = parser_for(kind, header_score=header_score)
        parse = parser.parse(path, file_sha256=sha, source_path=name, options=options)
        tables: dict[str, list[RawRecord]] = {}
        for record in parse.records:
            tables.setdefault(record.table, []).append(record)
        accepted: list[RequestedItem] = []
        issues: list[Issue] = list(parse.errors)
        for table, records in tables.items():
            headers = [k for k in records[0].raw_fields if not k.startswith("__extra_")]
            try:
                mapping = map_headers(headers)
            except AppError as exc:
                issues.append(Issue(code="NAME_COLUMN_MISSING", message=f"{table}: {exc.message}"))
                continue
            extraction = extract_items(records, mapping)
            issues.extend(extraction.issues)
            for item in extraction.items:
                accepted.append(item.model_copy(update={"line_number": len(accepted) + 1}))
        return accepted, issues

    # ------------------------------------------------------------------ search
    async def pending(self, request_id: uuid.UUID) -> list[uuid.UUID]:
        """Ids of the lines that still need a supplier search (never searched, or it failed)."""
        request = await self._request(request_id)
        rows = await self._s.execute(
            select(SalesRequestItem.id).where(
                SalesRequestItem.organization_id == self._org,
                SalesRequestItem.sales_request_id == request.id,
                or_(
                    SalesRequestItem.searched_at.is_(None),
                    SalesRequestItem.search_error.is_not(None),
                ),
            )
        )
        return [row[0] for row in rows.all()]

    async def queue_search(self, request_id: uuid.UUID) -> RequestItemsSearchOut:
        """How many lines a queued background search will cover (the task itself runs outside)."""
        self._p.require(MANAGE_QUOTE)
        ids = await self.pending(request_id)
        return RequestItemsSearchOut(request_id=request_id, queued=len(ids))


async def search_request_items(
    session: AsyncSession,
    principal: Principal,
    settings: Settings,
    provider: SearchProvider,
    request_id: uuid.UUID,
    free_provider: SearchProvider | None = None,
) -> int:
    """Search every pending line of one request, recording each outcome on its own line.

    Runs after the upload response has been sent, as the member who uploaded the file (so the
    confidentiality rule still applies to the cache it may reopen). A provider failure is stored as
    ``search_error`` on that line: the remaining lines are still searched, and the user can retry.
    """
    request = await SalesService(session, principal).visible_request(request_id)
    rows = (
        await session.execute(
            select(SalesRequestItem)
            .where(
                SalesRequestItem.organization_id == principal.organization_id,
                SalesRequestItem.sales_request_id == request.id,
                or_(
                    SalesRequestItem.searched_at.is_(None),
                    SalesRequestItem.search_error.is_not(None),
                ),
            )
            .order_by(SalesRequestItem.line_number)
        )
    ).scalars()
    search = SearchService(session, principal, settings, provider, free_provider)
    searched = 0
    for item in rows:
        searched += 1
        try:
            inp = SearchInput(
                query=item.name,
                product_code=item.product_code,
                manufacturer=item.manufacturer,
                model=item.model,
                is_private=request.is_private,
            )
        except ValidationError:
            item.search_error = "INVALID_SEARCH_INPUT"
            item.searched_at = utcnow()
            await session.commit()
            continue
        try:
            response = await search.search(inp)
        except AppError as exc:
            logger.info(
                "request item search failed",
                extra={"item": str(item.id), "code": exc.code.value},
            )
            item.search_error = exc.code.value
            item.searched_at = utcnow()
            await session.commit()
            continue
        discovery = response.external.discovery
        cache_id = discovery.search_id if discovery is not None else None
        await session.execute(
            delete(SalesRequestItemCandidate).where(
                SalesRequestItemCandidate.organization_id == principal.organization_id,
                SalesRequestItemCandidate.sales_request_item_id == item.id,
            )
        )
        item.search_cache_id = cache_id
        # No discovery run means external search is not configured here: the internal matches are
        # all there is, and that is not an error. A failed run IS recorded, so nobody mistakes an
        # empty shortlist for "no supplier exists".
        if discovery is not None and discovery.status == "failed":
            item.search_error = "SEARCH_FAILED"
        else:
            item.search_error = None
            for rank, candidate in enumerate(
                (response.external.candidates[:MAX_CANDIDATES] if cache_id else []), start=1
            ):
                session.add(
                    SalesRequestItemCandidate(
                        organization_id=principal.organization_id,
                        sales_request_item_id=item.id,
                        search_cache_id=cache_id,
                        search_cache_result_id=candidate.result_id,
                        rank=rank,
                    )
                )
        item.searched_at = utcnow()
        await session.commit()
    return searched


async def run_request_item_searches(
    sessionmaker: async_sessionmaker[AsyncSession],
    principal: Principal,
    settings: Settings,
    provider: SearchProvider,
    request_id: uuid.UUID,
    free_provider: SearchProvider | None = None,
) -> None:
    """Background-task entry point: own session, own transaction, failures are logged not raised."""
    async with sessionmaker() as session:
        try:
            await search_request_items(
                session, principal, settings, provider, request_id, free_provider
            )
        except Exception:  # never let a background failure escape into the upload response
            await session.rollback()
            logger.exception("request item search run failed", extra={"request": str(request_id)})


__all__ = [
    "MAX_CANDIDATES",
    "SalesRequestItemService",
    "run_request_item_searches",
    "search_request_items",
]
