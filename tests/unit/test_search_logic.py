from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from pydantic import SecretStr

from procurement.core.config import Settings
from procurement.core.errors import AppError
from procurement.models.enums import AvailabilityStatus as S
from procurement.models.enums import SearchKind
from procurement.services.search.availability import (
    LABEL_NOT_VERIFIED,
    LABEL_STALE,
    LABEL_UNKNOWN,
    CheckView,
    derive_state,
)
from procurement.services.search.identity import SearchInput, build_identity, cache_key
from procurement.services.search.providers import serper, tavily
from procurement.services.search.providers.base import (
    Listing,
    ProviderError,
    ProviderQuery,
    keep_safe,
)
from procurement.services.search.providers.demo import DemoProvider
from procurement.services.search.providers.factory import UnconfiguredProvider, build_provider
from procurement.services.search.service import candidate_confidence, candidate_verification
from procurement.services.search.urlsafety import is_public_http_url

NOW = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)


def ident(**kw: object):  # type: ignore[no-untyped-def]
    return build_identity(SearchInput(**kw))  # type: ignore[arg-type]


# ---------------------------------------------------------------- identity & cache key
def test_cache_key_ignores_case_whitespace_and_unicode_form() -> None:
    a = ident(query="Hex  Bolt M10", manufacturer="Brandt")
    b = ident(query="hex bolt m10", manufacturer="BRANDT ")
    assert cache_key(a, "demo", SearchKind.DISCOVERY) == cache_key(b, "demo", SearchKind.DISCOVERY)


@pytest.mark.parametrize(
    "other",
    [
        {"model": "HB-2"},
        {"product_code": "X1"},
        {"specification": "A4 stainless"},
        {"region": "DE"},
        {"currency": "EUR"},
        {"manufacturer": "Other"},
    ],
)
def test_materially_different_products_never_share_a_key(other: dict[str, str]) -> None:
    base = ident(query="hex bolt", manufacturer="Brandt", model="HB-1")
    changed = ident(**{"query": "hex bolt", "manufacturer": "Brandt", "model": "HB-1", **other})
    assert cache_key(base, "demo", SearchKind.DISCOVERY) != cache_key(
        changed, "demo", SearchKind.DISCOVERY
    )


def test_cache_key_separates_provider_and_kind() -> None:
    i = ident(query="bolt")
    keys = {
        cache_key(i, p, k)
        for p in ("demo", "tavily")
        for k in (SearchKind.DISCOVERY, SearchKind.AVAILABILITY)
    }
    assert len(keys) == 4


def test_search_input_requires_something_to_search_and_valid_fields() -> None:
    with pytest.raises(ValueError, match="Enter a product"):
        SearchInput()
    with pytest.raises(ValueError):
        SearchInput(query="x", region="Germany")
    with pytest.raises(ValueError):
        SearchInput(query="x", unknown_field=1)  # type: ignore[call-arg]


def test_identity_prefers_typed_values_over_catalog_and_rejects_ambiguous_currency() -> None:
    inp = SearchInput(model="TYPED")
    i = build_identity(
        inp, catalog_name="Cat name", catalog_manufacturer="CatMfr", catalog_model="CAT"
    )
    assert (i.query, i.manufacturer, i.model) == ("Cat name", "CatMfr", "TYPED")
    with pytest.raises(AppError):
        ident(query="x", currency="$")
    assert ident(query="x", currency="eur").currency == "EUR"
    assert ident(manufacturer="Acme", product_code="A-1").query == "Acme A-1"


# ---------------------------------------------------------------- availability states
def view(
    status: S, *, age_min: int = 1, valid_min: int = 15, evidence: str | None = "stmt"
) -> CheckView:
    checked = NOW - timedelta(minutes=age_min)
    return CheckView(
        status, evidence, "https://x.example/p", checked, checked + timedelta(minutes=valid_min)
    )


def test_no_evidence_is_never_available() -> None:
    assert derive_state(None, provider_checks_availability=False, now=NOW) == (
        S.UNKNOWN,
        LABEL_NOT_VERIFIED,
    )
    assert derive_state(None, provider_checks_availability=True, now=NOW) == (
        S.UNKNOWN,
        LABEL_UNKNOWN,
    )


def test_fresh_evidence_gives_available_or_unavailable() -> None:
    st, label = derive_state(view(S.AVAILABLE), provider_checks_availability=True, now=NOW)
    assert st is S.AVAILABLE and label.startswith("Available")
    st, label = derive_state(view(S.UNAVAILABLE), provider_checks_availability=True, now=NOW)
    assert st is S.UNAVAILABLE and label.startswith("Unavailable")


def test_expired_evidence_is_stale_not_available() -> None:
    st, label = derive_state(
        view(S.AVAILABLE, age_min=30), provider_checks_availability=True, now=NOW
    )
    assert (st, label) == (S.STALE, LABEL_STALE)
    assert (
        derive_state(view(S.UNAVAILABLE, age_min=16), provider_checks_availability=True, now=NOW)[0]
        is S.STALE
    )


@pytest.mark.parametrize(
    "check",
    [
        view(S.AVAILABLE, evidence=None),
        view(S.AVAILABLE, evidence=""),
        view(S.UNKNOWN),
        CheckView(S.AVAILABLE, "stmt", None, NOW, NOW + timedelta(minutes=5)),
    ],
)
def test_positive_state_requires_evidence_text_and_source(check: CheckView) -> None:
    assert derive_state(check, provider_checks_availability=True, now=NOW)[0] is S.UNKNOWN


# ---------------------------------------------------------------- url safety
@pytest.mark.parametrize(
    "url",
    [
        "https://supplier.example/p/1",
        "http://www.acme.com/a?b=1",
        "https://93.184.216.34/x",
    ],
)
def test_public_urls_pass(url: str) -> None:
    assert is_public_http_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "",
        "ftp://acme.com/x",
        "javascript:alert(1)",
        "http://localhost/x",
        "http://127.0.0.1/x",
        "http://10.0.0.5/x",
        "http://192.168.1.1/x",
        "http://169.254.169.254/latest/meta-data",
        "http://[::1]/x",
        "http://2130706433/",
        "http://0x7f000001/",
        "http://printer.local/x",
        "http://metadata.google.internal/x",
        "http://intranet/x",
        "https://user:pass@acme.com/x",
        "https://acme.com:notaport/x",
        "https://acme.com/a b",
        "https://acme.com/" + "a" * 2100,
    ],
)
def test_private_or_malformed_urls_are_rejected(url: str) -> None:
    assert not is_public_http_url(url)


def test_keep_safe_counts_dropped() -> None:
    safe, dropped = keep_safe([Listing("https://a.example/x"), Listing("http://127.0.0.1/x")])
    assert [s.source_url for s in safe] == ["https://a.example/x"] and dropped == 1


# ---------------------------------------------------------------- demo provider
def query(text: str = "hex bolt") -> ProviderQuery:
    return ProviderQuery(text, None, None, None, None, None, None, 8)


async def test_demo_provider_is_deterministic_labeled_and_fictional() -> None:
    a = await DemoProvider().discover(query())
    b = await DemoProvider().discover(query())
    assert a == b and len(a) == 4
    assert all(item.title and item.title.startswith("[DEMO]") for item in a)
    assert all(item.source_url.split("/")[2].endswith(".example") for item in a)
    assert all(isinstance(item.price, Decimal) and item.price > 0 for item in a)
    assert a != await DemoProvider().discover(query("other thing"))


async def test_demo_availability_evidence_is_partial_and_labeled() -> None:
    listings = await DemoProvider().discover(query())
    evidence = await DemoProvider().check_availability(listings)
    urls = [item.source_url for item in listings]
    assert [evidence[u].status if u in evidence else None for u in urls] == [
        "in_stock",
        "out_of_stock",
        None,
        None,
    ]
    assert all("DEMO" in e.text and e.source_url == u for u, e in evidence.items())


# ---------------------------------------------------------------- live adapters (contract tests)
TAVILY_OK = {
    "results": [
        {
            "title": "Hex bolts <b>M10</b>",
            "url": "https://shop.example/m10",
            "content": "In stock now! $0.10 each " * 100,
            "score": 0.9,
        },
        {"title": "Internal", "url": "http://10.0.0.1/admin", "content": "x"},
        {"url": 5},
        "garbage",
    ]
}
SERPER_OK = {
    "organic": [
        {
            "title": "Bolt M10",
            "link": "https://a.example/b",
            "snippet": "Price 1.50 EUR, in stock",
            "position": 1,
        },
        {"title": "No link"},
    ]
}


def mock(
    status: int, body: object | None = None, *, raw: bytes | None = None
) -> httpx.MockTransport:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if raw is not None:
            return httpx.Response(status, content=raw)
        return httpx.Response(status, json=body)

    transport = httpx.MockTransport(handler)
    transport.seen = seen  # type: ignore[attr-defined]
    return transport


async def test_tavily_never_invents_prices_stock_or_suppliers() -> None:
    transport = mock(200, TAVILY_OK)
    provider = tavily.TavilyProvider("sekret-key", 5, transport)
    listings = await provider.discover(query())
    assert [item.source_url for item in listings] == [
        "https://shop.example/m10",
        "http://10.0.0.1/admin",
    ]
    first = listings[0]
    assert first.price is None and first.currency is None and first.supplier_name is None
    assert first.moq is None and first.lead_time_days is None
    assert first.snippet is not None and len(first.snippet) <= 1000
    assert await provider.check_availability(listings) == {}
    assert provider.supports_availability is False and provider.is_demo is False
    request = transport.seen[0]  # type: ignore[attr-defined]
    assert request.headers["authorization"] == "Bearer sekret-key"
    assert b"supplier" in request.content


async def test_serper_parses_organic_results_only() -> None:
    transport = mock(200, SERPER_OK)
    provider = serper.SerperProvider("k", 5, transport)
    listings = await provider.discover(query())
    assert len(listings) == 1 and listings[0].price is None and listings[0].supplier_name is None
    assert transport.seen[0].headers["x-api-key"] == "k"  # type: ignore[attr-defined]


@pytest.mark.parametrize("module", [tavily.TavilyProvider, serper.SerperProvider])
@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, "PROVIDER_AUTH"),
        (403, "PROVIDER_AUTH"),
        (429, "PROVIDER_RATE_LIMITED"),
        (500, "PROVIDER_ERROR"),
    ],
)
async def test_http_failures_map_to_stable_codes_without_leaking_the_key(
    module: type, status: int, code: str
) -> None:
    provider = module("sekret-key", 5, mock(status, {"error": "sekret-key leaked"}))
    with pytest.raises(ProviderError) as exc:
        await provider.discover(query())
    assert exc.value.code == code and "sekret" not in exc.value.message


@pytest.mark.parametrize("module", [tavily.TavilyProvider, serper.SerperProvider])
async def test_non_json_and_unreachable_provider_responses(module: type) -> None:
    with pytest.raises(ProviderError) as bad:
        await module("k", 5, mock(200, raw=b"<html>not json</html>")).discover(query())
    assert bad.value.code == "PROVIDER_BAD_RESPONSE"

    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("slow")

    with pytest.raises(ProviderError) as timeout:
        await module("k", 5, httpx.MockTransport(slow)).discover(query())
    assert timeout.value.code == "PROVIDER_TIMEOUT"

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    with pytest.raises(ProviderError) as down:
        await module("k", 5, httpx.MockTransport(refuse)).discover(query())
    assert down.value.code == "PROVIDER_UNREACHABLE"


async def test_unexpected_json_shapes() -> None:
    with pytest.raises(ProviderError) as bad:
        await tavily.TavilyProvider("k", 5, mock(200, {"unexpected": []})).discover(query())
    assert bad.value.code == "PROVIDER_BAD_RESPONSE"
    # Serper omits "organic" when there are no hits: that is an empty result, not an error.
    assert (
        await serper.SerperProvider("k", 5, mock(200, {"searchParameters": {}})).discover(query())
        == []
    )


# ---------------------------------------------------------------- factory
def settings(**kw: object) -> Settings:
    return Settings(database_url="postgresql+asyncpg://u:p@h/d", _env_file=None, **kw)  # type: ignore[arg-type,call-arg]


def test_provider_selection() -> None:
    assert build_provider(settings()).name == "demo"
    assert build_provider(settings(tavily_api_key="k")).name == "tavily"
    assert build_provider(settings(serper_api_key="k")).name == "serper"
    assert build_provider(settings(tavily_api_key="k", search_provider="demo")).name == "demo"
    with pytest.raises(AppError):
        build_provider(settings(search_provider="tavily"))
    with pytest.raises(AppError):
        build_provider(settings(search_provider="serper"))


def test_staging_and_production_never_fall_back_to_demo_data() -> None:
    for env in ("staging", "production"):
        strict = settings().model_copy(update={"app_env": env})
        # No key at all: the API still starts, but external discovery reports a setup notice.
        for choice in ("auto", "tavily", "serper", "demo"):
            provider = build_provider(
                strict.model_copy(update={"search_provider": choice}),
            )
            assert isinstance(provider, UnconfiguredProvider), (env, choice)
            assert provider.configured is False and provider.is_demo is False
        # A configured live provider still wins, and `auto` prefers Tavily over Serper.
        both = strict.model_copy(
            update={
                "search_provider": "auto",
                "tavily_api_key": SecretStr("t"),
                "serper_api_key": SecretStr("s"),
            }
        )
        assert build_provider(both).name == "tavily"
        serper_only = strict.model_copy(
            update={"search_provider": "auto", "serper_api_key": SecretStr("s")}
        )
        assert build_provider(serper_only).name == "serper"


def test_api_keys_are_secret_in_settings_repr() -> None:
    assert "sekret" not in repr(settings(tavily_api_key="sekret"))


# ------------------------------------------------- AI suggestions are labelled, never disguised
def test_an_ai_suggestion_is_never_shown_as_a_provider_listing() -> None:
    # The badge is the only thing telling a buyer that nothing opened this link, so the mapping has
    # to be exact: the label the provider wrote, or a search-engine listing - there is no third state.
    assert candidate_verification({"verification": "ai_suggested"}) == "ai_suggested"
    assert candidate_verification({"verification": "provider_listing"}) == "provider_listing"
    assert candidate_verification({}) == "provider_listing"
    assert candidate_verification(None) == "provider_listing"
    # A near miss is not a suggestion: it stays a listing rather than inventing a third category.
    assert candidate_verification({"verification": "AI_SUGGESTED"}) == "provider_listing"
    assert candidate_verification({"snippet": "ai_suggested"}) == "provider_listing"


def test_confidence_is_one_of_three_words_or_nothing() -> None:
    for word in ("high", "medium", "low"):
        assert candidate_confidence({"confidence": word}) == word
    assert candidate_confidence({"confidence": "certain"}) is None
    assert candidate_confidence({"confidence": 0.9}) is None
    assert candidate_confidence({}) is None
    assert candidate_confidence(None) is None
