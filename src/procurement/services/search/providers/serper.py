"""Serper (Google results API) adapter. Same honesty rules as the Tavily adapter."""

from collections.abc import Sequence
from typing import Any

import httpx

from procurement.services.search.providers.base import (
    MAX_SNIPPET,
    MAX_TITLE,
    AvailabilityEvidence,
    Listing,
    ProviderError,
    ProviderQuery,
    clip,
)

ENDPOINT = "https://google.serper.dev/search"


class SerperProvider:
    name = "serper"
    is_demo = False
    supports_availability = False

    def __init__(
        self, api_key: str, timeout: float, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._key = api_key
        self._timeout = timeout
        self._transport = transport

    async def discover(self, query: ProviderQuery) -> list[Listing]:
        payload: dict[str, Any] = {"q": query.text(), "num": query.max_results}
        if query.region:
            payload["gl"] = query.region.lower()
        try:
            async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as c:
                response = await c.post(ENDPOINT, json=payload, headers={"X-API-KEY": self._key})
        except httpx.TimeoutException as exc:
            raise ProviderError("PROVIDER_TIMEOUT", "The search provider timed out.") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                "PROVIDER_UNREACHABLE", "The search provider is unreachable."
            ) from exc
        if response.status_code in (401, 403):
            raise ProviderError("PROVIDER_AUTH", "The search provider rejected the credentials.")
        if response.status_code == 429:
            raise ProviderError("PROVIDER_RATE_LIMITED", "The search provider is rate limiting us.")
        if response.status_code >= 400:
            raise ProviderError(
                "PROVIDER_ERROR", f"Search provider error (HTTP {response.status_code})."
            )
        return parse_response(response)

    async def check_availability(
        self, listings: Sequence[Listing]
    ) -> dict[str, AvailabilityEvidence]:
        return {}


def parse_response(response: httpx.Response) -> list[Listing]:
    try:
        body: Any = response.json()
        items = body.get("organic", [])
        if not isinstance(items, list):
            raise TypeError
    except (ValueError, AttributeError, TypeError) as exc:
        raise ProviderError(
            "PROVIDER_BAD_RESPONSE", "Unexpected response from the search provider."
        ) from exc
    listings: list[Listing] = []
    for rank, item in enumerate(items, start=1):
        if not isinstance(item, dict) or not isinstance(item.get("link"), str):
            continue
        position = item.get("position")
        listings.append(
            Listing(
                source_url=item["link"],
                title=clip(item.get("title"), MAX_TITLE),
                snippet=clip(item.get("snippet"), MAX_SNIPPET),
                raw={"rank": position if isinstance(position, int) else rank},
            )
        )
    return listings
