import uuid
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict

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
    known_supplier: KnownSupplierOut | None
    uncertainty: list[str]


class ExternalOut(_Out):
    mode: Literal["demo", "live"]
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
