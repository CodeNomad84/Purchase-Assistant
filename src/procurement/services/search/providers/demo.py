"""Deterministic FICTIONAL results for running without credentials. Always labeled as demo."""

import hashlib
import re
from collections.abc import Sequence
from decimal import Decimal

from procurement.core.clock import utcnow
from procurement.services.search.providers.base import (
    AvailabilityEvidence,
    Listing,
    ProviderQuery,
)

_SUPPLIERS = (
    ("Demo Fasteners Direct", "demo-fasteners.example", Decimal("0.92"), "EUR", 100, 5),
    ("Sample Industrial Trading", "sample-industrial.example", Decimal("1.00"), "USD", 500, 12),
    ("Fictional Parts Ltd", "fictional-parts.example", Decimal("1.08"), "GBP", 50, 3),
    ("Placeholder Supply Co", "placeholder-supply.example", Decimal("1.15"), "EUR", 250, 9),
)
_PRICE_QUANT = Decimal("0.0001")


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.casefold()).strip("-")[:60] or "item"


class DemoProvider:
    name = "demo"
    is_demo = True
    supports_availability = True

    async def discover(self, query: ProviderQuery) -> list[Listing]:
        digest = int(hashlib.sha256(query.text().casefold().encode()).hexdigest()[:8], 16)
        base = Decimal(200 + digest % 4000) / 100
        slug = _slug(query.query)
        listings = []
        for rank, (name, domain, factor, currency, moq, lead) in enumerate(
            _SUPPLIERS[: query.max_results], start=1
        ):
            listings.append(
                Listing(
                    source_url=f"https://{domain}/catalog/{slug}",
                    supplier_name=name,
                    title=f"[DEMO] {query.query} - {name}",
                    snippet="Fictional sample listing generated for demonstration. "
                    "This is not live research.",
                    price=(base * factor).quantize(_PRICE_QUANT),
                    currency=currency,
                    moq=Decimal(moq),
                    lead_time_days=lead,
                    raw={"rank": rank, "demo": True},
                )
            )
        return listings

    async def check_availability(
        self, listings: Sequence[Listing]
    ) -> dict[str, AvailabilityEvidence]:
        """Fictional stock statements so every UI state can be demonstrated, deterministically:
        by result position, #1 'in stock', #2 'out of stock', the rest give no evidence at all."""
        now = utcnow()
        evidence: dict[str, AvailabilityEvidence] = {}
        for position, item in enumerate(listings):
            if position == 0:
                evidence[item.source_url] = AvailabilityEvidence(
                    "in_stock",
                    "DEMO: fictional supplier statement - 'in stock'",
                    now,
                    item.source_url,
                )
            elif position == 1:
                evidence[item.source_url] = AvailabilityEvidence(
                    "out_of_stock",
                    "DEMO: fictional supplier statement - 'out of stock'",
                    now,
                    item.source_url,
                )
        return evidence
