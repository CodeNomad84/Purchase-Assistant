"""Provider-independent search boundary. Providers return untrusted data; the service validates
and stores it. A provider never decides availability from a listing alone."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal, Protocol

from procurement.services.search.urlsafety import is_public_http_url

MAX_TITLE = 300
MAX_SNIPPET = 1000


class ProviderError(Exception):
    """A provider failure with a stable code and a message that is safe to show and store."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ProviderQuery:
    query: str
    product_code: str | None
    manufacturer: str | None
    model: str | None
    specification: str | None
    region: str | None
    currency: str | None
    max_results: int

    def text(self) -> str:
        """Free-text form for providers that only take a query string."""
        parts = [self.query]
        for extra in (self.manufacturer, self.model, self.product_code, self.specification):
            if extra and extra.casefold() not in self.query.casefold():
                parts.append(extra)
        return " ".join(parts) + " supplier"


@dataclass(frozen=True)
class Listing:
    """A supplier listing as reported by the provider. Absent facts stay None - never inferred."""

    source_url: str
    supplier_name: str | None = None  # only when the provider states it; hosts are not suppliers
    title: str | None = None
    snippet: str | None = None
    price: Decimal | None = None
    currency: str | None = None
    moq: Decimal | None = None
    lead_time_days: int | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AvailabilityEvidence:
    """A provider's explicit statement about stock, with its own source and observation time."""

    status: Literal["in_stock", "out_of_stock", "unknown"]
    text: str
    checked_at: datetime
    source_url: str


class SearchProvider(Protocol):
    name: str
    is_demo: bool
    supports_availability: bool

    async def discover(self, query: ProviderQuery) -> list[Listing]: ...

    async def check_availability(
        self, listings: Sequence[Listing]
    ) -> dict[str, AvailabilityEvidence]:
        """Evidence keyed by listing URL. Listings without evidence are simply omitted."""
        ...


def clip(value: object, limit: int) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text[:limit] or None


def keep_safe(listings: Sequence[Listing]) -> tuple[list[Listing], int]:
    safe = [item for item in listings if is_public_http_url(item.source_url)]
    return safe, len(listings) - len(safe)
