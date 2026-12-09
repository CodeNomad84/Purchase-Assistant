"""The keyless free engine: how it parses, how it fails, and when the service picks it."""

import uuid
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from procurement.core.config import Settings
from procurement.services.search.providers.base import ProviderError, ProviderQuery
from procurement.services.search.providers.demo import DemoProvider
from procurement.services.search.providers.duckduckgo import (
    DuckDuckGoProvider,
    parse_results,
    unwrap_result_url,
)
from procurement.services.search.providers.factory import (
    UnconfiguredProvider,
    build_free_provider,
    build_providers,
)
from procurement.services.search.service import SearchService

HTML_PAGE = """
<html><body>
<div class="result results_links results_links_deep web-result">
  <h2 class="result__title">
    <a rel="nofollow" class="result__a"
       href="//duckduckgo.com/l/?uddg=https%3A%2F%2Ffasteners.example%2Fhex-bolt-m10&amp;rut=abc">
       Hex <b>bolt</b> M10</a>
  </h2>
  <a class="result__snippet" href="#">Box of 100 zinc plated hex bolts.</a>
</div>
<div class="result results_links">
  <h2 class="result__title">
    <a class="result__a" href="https://www.bolts.example/catalogue/m10">M10 fasteners</a>
  </h2>
  <a class="result__snippet" href="#">Distributor of metric fasteners.</a>
</div>
<div class="result results_links">
  <h2 class="result__title"><a class="result__a" href="https://duckduckgo.com/y.js?ad=1">Ads</a></h2>
</div>
</body></html>
"""

LITE_PAGE = """
<table>
  <tr><td>1.</td><td><a rel="nofollow" class="result-link" href="https://lite.example/a">A</a></td></tr>
  <tr><td></td><td class="result-snippet">Stock and price on request.</td></tr>
</table>
"""

BLOCKED_PAGE = (
    "<html><body><div class='anomaly-modal'>Unfortunately, bots use DuckDuckGo too.</div></body></html>"
)


def settings(**kw: object) -> Settings:
    return Settings(database_url="postgresql+asyncpg://u:p@h/d", _env_file=None, **kw)  # type: ignore[arg-type,call-arg]


def query(**kw: object) -> ProviderQuery:
    base: dict[str, Any] = {
        "query": "hex bolt m10",
        "product_code": None,
        "manufacturer": None,
        "model": None,
        "specification": None,
        "region": None,
        "currency": None,
        "max_results": 5,
    }
    return ProviderQuery(**{**base, **kw})  # type: ignore[arg-type]


def mock(status: int, body: str) -> httpx.MockTransport:
    return httpx.MockTransport(lambda request: httpx.Response(status, text=body))


# ---------------------------------------------------------------- parsing
def test_html_page_yields_titles_snippets_and_real_targets() -> None:
    listings = parse_results(HTML_PAGE, max_results=10)
    assert [item.source_url for item in listings] == [
        "https://fasteners.example/hex-bolt-m10",
        "https://www.bolts.example/catalogue/m10",
    ]
    assert listings[0].title == "Hex bolt M10"
    assert listings[0].snippet == "Box of 100 zinc plated hex bolts."
    # A snippet is not a price: every commercial field stays unknown.
    assert listings[0].price is None and listings[0].moq is None
    assert listings[0].lead_time_days is None and listings[0].supplier_name is None


def test_lite_markup_is_understood_too() -> None:
    listings = parse_results(LITE_PAGE, max_results=5)
    assert [(i.source_url, i.title, i.snippet) for i in listings] == [
        ("https://lite.example/a", "A", "Stock and price on request.")
    ]


def test_max_results_is_respected() -> None:
    assert len(parse_results(HTML_PAGE, max_results=1)) == 1


def test_internal_and_unsafe_links_are_dropped() -> None:
    assert unwrap_result_url("https://duckduckgo.com/y.js?ad=1") is None
    assert unwrap_result_url("mailto:sales@example.com") is None
    assert unwrap_result_url("javascript:alert(1)") is None
    assert unwrap_result_url("   ") is None
    assert unwrap_result_url("https://shop.example/p?x=1") == "https://shop.example/p?x=1"
    assert unwrap_result_url("//duckduckgo.com/l/?uddg=https%3A%2F%2Fa.example%2Fb") == (
        "https://a.example/b"
    )


def test_a_bot_challenge_is_an_error_not_an_empty_web() -> None:
    with pytest.raises(ProviderError) as blocked:
        parse_results(BLOCKED_PAGE, max_results=5)
    assert blocked.value.code == "PROVIDER_BLOCKED"


def test_a_page_without_results_is_a_real_empty_answer() -> None:
    assert parse_results("<html><body><p>No results.</p></body></html>", max_results=5) == []


# ---------------------------------------------------------------- transport
async def test_free_provider_discovery_over_http() -> None:
    provider = DuckDuckGoProvider(5, mock(200, HTML_PAGE))
    listings = await provider.discover(query())
    assert [item.source_url for item in listings] == [
        "https://fasteners.example/hex-bolt-m10",
        "https://www.bolts.example/catalogue/m10",
    ]


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (202, "PROVIDER_BLOCKED"),
        (403, "PROVIDER_BLOCKED"),
        (429, "PROVIDER_RATE_LIMITED"),
        (500, "PROVIDER_ERROR"),
    ],
)
async def test_free_provider_reports_http_failures_with_stable_codes(status: int, code: str) -> None:
    with pytest.raises(ProviderError) as failure:
        await DuckDuckGoProvider(5, mock(status, "<html></html>")).discover(query())
    assert failure.value.code == code


async def test_free_provider_timeout_and_unreachable_are_distinguished() -> None:
    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(ProviderError) as slow:
        await DuckDuckGoProvider(5, httpx.MockTransport(timeout)).discover(query())
    assert slow.value.code == "PROVIDER_TIMEOUT"

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    with pytest.raises(ProviderError) as down:
        await DuckDuckGoProvider(5, httpx.MockTransport(refuse)).discover(query())
    assert down.value.code == "PROVIDER_UNREACHABLE"


async def test_free_provider_never_claims_availability() -> None:
    provider = DuckDuckGoProvider(5, mock(200, HTML_PAGE))
    listings = await provider.discover(query())
    assert await provider.check_availability(listings) == {}
    assert (provider.name, provider.is_demo, provider.configured) == ("duckduckgo", False, True)


# ---------------------------------------------------------------- factory & selection
def test_free_provider_can_be_switched_off() -> None:
    assert build_free_provider(settings()) is not None
    assert build_free_provider(settings(search_free_enabled=False)) is None
    assert build_providers(settings(tavily_api_key="k"))[0].name == "tavily"


def service(paid: Any, free: Any = None, **kw: object) -> SearchService:
    principal = type("P", (), {"organization_id": uuid.uuid4()})()
    return SearchService(None, principal, settings(**kw), paid, free)  # type: ignore[arg-type]


def test_auto_prefers_a_live_paid_engine_then_the_free_one() -> None:
    free = DuckDuckGoProvider(5)
    assert service(UnconfiguredProvider(), free).default_engine() is free
    # Demo data is fictional, so a real keyless engine is preferred over it...
    assert service(DemoProvider(), free).default_engine() is free
    # ...unless the deployment asked for demo data in so many words.
    pinned = service(DemoProvider(), free, search_provider="demo").default_engine()
    assert isinstance(pinned, DemoProvider)
    tavily = build_providers(settings(tavily_api_key=SecretStr("k")))[0]
    assert service(tavily, free).default_engine() is tavily


def test_an_explicit_mode_is_honoured_and_degrades_to_the_default() -> None:
    free = DuckDuckGoProvider(5)
    paid = UnconfiguredProvider()
    svc = service(paid, free)
    assert svc._engine("free") is free
    assert svc._engine("paid") is paid
    assert svc._engine(None) is free
    # A deployment without a free engine still answers a "free" request with its paid engine.
    paid_only = service(paid)
    assert paid_only._engine("free") is paid
    assert paid_only.default_engine() is paid


def test_default_mode_setting_pins_one_engine() -> None:
    free = DuckDuckGoProvider(5)
    paid = build_providers(settings(tavily_api_key=SecretStr("k")))[0]
    assert service(paid, free, search_default_mode="free").default_engine() is free
    assert service(paid, free, search_default_mode="paid").default_engine() is paid


def test_stored_runs_are_reopened_with_the_engine_that_made_them() -> None:
    free = DuckDuckGoProvider(5)
    paid = build_providers(settings(tavily_api_key=SecretStr("k")))[0]
    svc = service(paid, free)
    assert svc._engine_named("duckduckgo") is free
    assert svc._engine_named("tavily") is paid
    # An engine this deployment no longer builds cannot be silently swapped for a free one.
    assert svc._engine_named("retired") is paid
