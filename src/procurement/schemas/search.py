import uuid
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from procurement.schemas.products import ProductListItem, QuoteOut


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class IdentityOut(_Out):
    query: str
    normalized_query: str
    product_code: str | None
    manufacturer: str | None
    model: str | None
    specification: str | None
    region: str | None
    currency: str | None
    catalog_product_id: uuid.UUID | None
    basis: Literal["catalog product", "typed input"]


class InternalMatchOut(_Out):
    product: ProductListItem
    reason: Literal["exact product code", "exact name", "text match"]


class HistoricalQuoteOut(_Out):
    product_id: uuid.UUID
    product_name: str
    quote: QuoteOut


class ErrorOut(_Out):
    code: str
    message: str


class CacheInfo(_Out):
    search_id: uuid.UUID
    kind: Literal["discovery", "availability"]
    provider: str
    is_demo: bool
    is_private: bool
    status: Literal["completed", "failed"]
    cache_status: Literal[
        "fetched", "refreshed", "hit_fresh", "failure_cooldown", "recent_refresh", "history"
    ]
    retrieved_at: datetime
    refresh_after: datetime
    age_seconds: int
    fresh: bool
    forced_refresh: bool
    errors: list[ErrorOut]


class AvailabilityOut(_Out):
    state: Literal["available", "unavailable", "unknown", "stale"]
    label: str
    evidence: str | None
    checked_at: datetime | None
    valid_until: datetime | None
    is_demo: bool


class KnownSupplierOut(_Out):
    id: uuid.UUID
    name: str
    status: str
    # Recorded by this organization, never inferred from a search result.
    is_trusted: bool = False
    credit_rating: str | None = None
    payment_terms: str | None = None
    incoterms: str | None = None


class CandidateOut(_Out):
    result_id: uuid.UUID
    supplier_name: str | None
    source_host: str
    source_url: str
    title: str | None
    snippet: str | None
    reported_price: Decimal | None
    currency: str | None
    moq: Decimal | None
    lead_time_days: int | None
    observed_at: datetime
    availability: AvailabilityOut
    # ``provider_listing`` = the engine returned this site; ``ai_suggested`` = a model proposed it
    # and nobody has opened the page. The UI must show the difference.
    verification: Literal["provider_listing", "ai_suggested"] = "provider_listing"
    confidence: Literal["high", "medium", "low"] | None = None
    known_supplier: KnownSupplierOut | None
    uncertainty: list[str]


class ExternalOut(_Out):
    mode: Literal["demo", "live"]
    # Which engine answered: the paid provider, or the keyless free one.
    search_mode: Literal["free", "paid"]
    provider: str
    requested: bool
    notice: str
    discovery: CacheInfo | None
    availability: CacheInfo | None
    candidates: list[CandidateOut]


class RunSummary(_Out):
    id: uuid.UUID
    retrieved_at: datetime
    status: str
    forced_refresh: bool
    result_count: int
    provider: str


class SearchResponse(_Out):
    search_id: uuid.UUID | None
    identity: IdentityOut
    internal_matches: list[InternalMatchOut]
    historical_quotes: list[HistoricalQuoteOut]
    external: ExternalOut
    previous_runs: list[RunSummary]


class SearchHistoryItem(_Out):
    id: uuid.UUID
    query: str
    normalized_query: str
    provider: str
    is_demo: bool
    is_private: bool
    status: str
    retrieved_at: datetime
    refresh_after: datetime
    age_seconds: int
    fresh: bool
    result_count: int
    source_hosts: list[str]
    forced_refresh: bool
    error_codes: list[str]
    cache_key: str
    run_count_for_query: int


# ------------------------------------------------------- automated follow-up after an import
class FromImportRequest(BaseModel):
    """Ask the web about every product one confirmed import created, in one call."""

    model_config = ConfigDict(extra="forbid")

    # Which engine to use for all of them. None = the deployment default (paid if a key exists,
    # else the free one) - the same rule a single search follows.
    mode: Literal["free", "paid"] | None = None
    # A bounded fan-out: one provider call per product, so the reviewer waits for a predictable few.
    max_products: int = Field(default=5, ge=1, le=10)
    external: bool = True


class FromImportItem(_Out):
    """One product's outcome. A failed product reports ``error`` and never hides the others."""

    product_id: uuid.UUID
    product_name: str
    search_id: uuid.UUID | None
    search_mode: Literal["free", "paid"] | None
    provider: str | None
    mode: Literal["demo", "live"] | None
    notice: str | None
    candidates: int
    top_supplier: str | None
    top_price: Decimal | None
    top_currency: str | None
    top_url: str | None
    error: str | None


class FromImportOut(_Out):
    job_id: uuid.UUID
    mode: Literal["free", "paid"] | None
    requested_external: bool
    items: list[FromImportItem]
    searched: int
    failed: int
