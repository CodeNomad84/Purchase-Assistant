"""Free web-search adapter: DuckDuckGo's HTML endpoint. No key, no account, no quota contract.

It returns the same thing a paid engine does - links and snippets - and nothing more: price, MOQ,
lead time and supplier identity stay ``None`` and availability is never claimed. DuckDuckGo
publishes no SLA for this endpoint and may answer with a bot challenge; that is reported as a
``ProviderError`` so the caller shows "search unavailable" instead of pretending the web was empty.

Parsing uses the standard library (``html.parser``) on purpose: the response is untrusted markup,
so only two class-named nodes are read and every link is resolved back to its real target before
the service re-checks it with ``is_public_http_url``.
"""

from collections.abc import Sequence
from html.parser import HTMLParser
from typing import Any, Final
from urllib.parse import parse_qs, unquote, urlparse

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

ENDPOINT: Final = "https://html.duckduckgo.com/html/"
# A plain bot user agent is challenged more often than a browser one; nothing else is sent.
USER_AGENT: Final = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)
MAX_HTML_BYTES: Final = 2_000_000
# Both markups are accepted: the "html" endpoint and the lighter "lite" one.
TITLE_CLASSES: Final = ("result__a", "result-link")
SNIPPET_CLASSES: Final = ("result__snippet", "result-snippet")
BLOCKED_MARKERS: Final = ("anomaly", "px-captcha", "challenge-form")


class DuckDuckGoProvider:
    """A keyless live engine: ``configured`` is always true, so it can back ``mode="free"``."""

    name = "duckduckgo"
    is_demo = False
    supports_availability = False
    configured = True

    def __init__(self, timeout: float, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._timeout = timeout
        self._transport = transport

    async def discover(self, query: ProviderQuery) -> list[Listing]:
        payload = {"q": query.text(), "kl": "wt-wt"}
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout, transport=self._transport, follow_redirects=True
            ) as client:
                response = await client.post(
                    ENDPOINT, data=payload, headers={"User-Agent": USER_AGENT}
                )
        except httpx.TimeoutException as exc:
            raise ProviderError("PROVIDER_TIMEOUT", "The search provider timed out.") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                "PROVIDER_UNREACHABLE", "The search provider is unreachable."
            ) from exc
        if response.status_code == 429:
            raise ProviderError("PROVIDER_RATE_LIMITED", "The search provider is rate limiting us.")
        # 202 and 403 are how the free endpoint reports a bot check, not a bad query.
        if response.status_code in (202, 403, 418):
            raise ProviderError(
                "PROVIDER_BLOCKED",
                "The free search engine refused this request. Try again, or use the paid engine.",
            )
        if response.status_code >= 400:
            raise ProviderError(
                "PROVIDER_ERROR", f"Search provider error (HTTP {response.status_code})."
            )
        if len(response.content) > MAX_HTML_BYTES:
            raise ProviderError(
                "PROVIDER_BAD_RESPONSE", "The search provider returned an unexpectedly large page."
            )
        try:
            return parse_results(response.text, max_results=query.max_results)
        except ProviderError:
            raise
        except Exception as exc:  # malformed markup must not crash a search
            raise ProviderError(
                "PROVIDER_BAD_RESPONSE", "Unexpected response from the search provider."
            ) from exc

    async def check_availability(
        self, listings: Sequence[Listing]
    ) -> dict[str, AvailabilityEvidence]:
        return {}  # a search snippet is not stock evidence


class _DuckDuckGoHTML(HTMLParser):
    """Collects result links and snippets. Anything else in the page is ignored."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self.snippets: list[str] = []
        self._href: str | None = None
        self._title_text: list[str] = []
        self._snippet_tag: str | None = None
        self._snippet_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Any]]) -> None:
        if self._href is not None:
            return  # inside the title anchor: only its text matters
        attributes = dict(attrs)
        classes = str(attributes.get("class") or "").split()
        if tag == "a" and any(name in TITLE_CLASSES for name in classes):
            self._href = str(attributes.get("href") or "")
            self._title_text = []
        elif self._snippet_tag is None and any(name in SNIPPET_CLASSES for name in classes):
            self._snippet_tag = tag
            self._snippet_text = []

    def handle_endtag(self, tag: str) -> None:
        if self._href is not None and tag == "a":
            href, text = self._href, _tidy(self._title_text)
            self._href, self._title_text = None, []
            if href:
                self.links.append((href, text))
        elif self._snippet_tag is not None and tag == self._snippet_tag:
            text = _tidy(self._snippet_text)
            self._snippet_tag, self._snippet_text = None, []
            if text:
                self.snippets.append(text)

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._title_text.append(data)
        elif self._snippet_tag is not None:
            self._snippet_text.append(data)


def _tidy(chunks: Sequence[str]) -> str:
    return " ".join("".join(chunks).split())


def unwrap_result_url(href: str) -> str | None:
    """Resolve DuckDuckGo's ``/l/?uddg=`` redirect to the real target; ``None`` if unusable."""
    url = href.strip()
    if not url:
        return None
    if url.startswith("//"):
        url = f"https:{url}"
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host == "duckduckgo.com" or host.endswith(".duckduckgo.com"):
        target = parse_qs(parsed.query).get("uddg")
        if not target:
            return None  # an internal link (settings, ads), not a result
        url = unquote(target[0]).strip()
        parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None
    return url


def parse_results(html: str, *, max_results: int) -> list[Listing]:
    """Turn the page into listings, pairing each title with the snippet in the same position."""
    parser = _DuckDuckGoHTML()
    parser.feed(html)
    parser.close()
    listings: list[Listing] = []
    for index, (href, title) in enumerate(parser.links):
        url = unwrap_result_url(href)
        if url is None:
            continue
        snippet = parser.snippets[index] if index < len(parser.snippets) else None
        listings.append(
            Listing(
                source_url=url,
                title=clip(title, MAX_TITLE),
                snippet=clip(snippet, MAX_SNIPPET),
            )
        )
        if len(listings) >= max_results:
            break
    if not listings:
        lowered = html.lower()
        if any(marker in lowered for marker in BLOCKED_MARKERS):
            raise ProviderError(
                "PROVIDER_BLOCKED",
                "The free search engine refused this request. Try again, or use the paid engine.",
            )
    return listings
