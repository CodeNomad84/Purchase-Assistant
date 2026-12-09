from collections.abc import Sequence

import httpx

from procurement.core.config import Settings
from procurement.core.errors import AppError, ErrorCode
from procurement.services.ai.metering import AiRuntime, platform_runtime
from procurement.services.search.providers.ai_web import AiWebProvider
from procurement.services.search.providers.base import (
    AvailabilityEvidence,
    Listing,
    ProviderError,
    ProviderQuery,
    SearchProvider,
)
from procurement.services.search.providers.demo import DemoProvider
from procurement.services.search.providers.duckduckgo import DuckDuckGoProvider
from procurement.services.search.providers.serper import SerperProvider
from procurement.services.search.providers.tavily import TavilyProvider

SETUP_MESSAGE = (
    "External search is not set up for this deployment. An administrator must set "
    "TAVILY_API_KEY or SERPER_API_KEY."
)
FREE_SETUP_MESSAGE = (
    "Free search is not set up for this deployment. An administrator must set AI_API_KEY for "
    "AI web discovery, or TAVILY_API_KEY / SERPER_API_KEY for verified search results."
)


class UnconfiguredProvider:
    """Stands in when a live provider cannot be built. It reports a setup notice, never demo data.

    The API still starts (so the rest of the product works); only external discovery explains that
    it is not configured. Demo data is never substituted for a live provider.
    """

    name = "unconfigured"
    is_demo = False
    supports_availability = False
    configured = False

    async def discover(self, query: ProviderQuery) -> list[Listing]:
        raise ProviderError("SEARCH_NOT_CONFIGURED", SETUP_MESSAGE)

    async def check_availability(
        self, listings: Sequence[Listing]
    ) -> dict[str, AvailabilityEvidence]:
        return {}


def build_provider(
    settings: Settings, transport: httpx.AsyncBaseTransport | None = None
) -> SearchProvider:
    """Pick the provider from configuration. A configured-but-failing live provider is never
    silently replaced by demo data; only an unconfigured local/test deployment uses the demo
    provider. In staging/production the demo provider is refused and a setup notice is shown."""
    choice = settings.search_provider
    tavily = settings.tavily_api_key.get_secret_value() if settings.tavily_api_key else None
    serper = settings.serper_api_key.get_secret_value() if settings.serper_api_key else None
    timeout = settings.search_timeout_seconds
    strict = settings.app_env in ("staging", "production")
    if choice == "auto":
        choice = "tavily" if tavily else "serper" if serper else "demo"
    if choice == "tavily":
        if not tavily:
            if strict:
                return UnconfiguredProvider()
            raise AppError(ErrorCode.SEARCH_NOT_CONFIGURED, "TAVILY_API_KEY is not set.")
        return TavilyProvider(tavily, timeout, transport)
    if choice == "serper":
        if not serper:
            if strict:
                return UnconfiguredProvider()
            raise AppError(ErrorCode.SEARCH_NOT_CONFIGURED, "SERPER_API_KEY is not set.")
        return SerperProvider(serper, timeout, transport)
    if strict:
        return UnconfiguredProvider()
    return DemoProvider()


def build_free_provider(
    settings: Settings, transport: httpx.AsyncBaseTransport | None = None
) -> SearchProvider | None:
    """The free engine, or ``None`` when this deployment has none.

    Order of preference behind ``SEARCH_FREE_ENGINE=auto``:

    1. AI web discovery, when an AI key is configured. It needs no search account, is billed to a
       key the product already uses, and - crucially - cannot be silently bot-blocked.
    2. DuckDuckGo's HTML endpoint, in local/test only. Scrapers get challenged from datacentre IPs,
       so staging/production fall through to ``None`` and the caller shows
       :data:`FREE_SETUP_MESSAGE` instead of a failure users would read as "no suppliers exist".

    It is never a stand-in for a paid provider: the caller only reaches it when ``mode="free"`` is
    requested or when the deployment's default mode resolves to free because no paid key is set.
    """
    if not settings.search_free_enabled:
        return None
    strict = settings.app_env in ("staging", "production")
    if settings.search_free_engine == "duckduckgo":
        return DuckDuckGoProvider(settings.search_timeout_seconds, transport)
    # "auto" and "ai" both try AI web discovery first, in every environment: it is the one free
    # engine that works from a datacentre address, which is exactly where this product runs.
    ai = ai_web_provider(settings, transport)
    if ai is not None:
        return ai
    if settings.search_free_engine == "ai" or strict:
        return None
    return DuckDuckGoProvider(settings.search_timeout_seconds, transport)


def ai_web_provider(
    settings: Settings, transport: httpx.AsyncBaseTransport | None = None
) -> AiWebProvider | None:
    """AI web discovery over the deployment's own AI key, or ``None`` without one."""
    runtime = platform_runtime(settings)
    if runtime is None or not runtime.text_model:
        return None
    if settings.search_ai_model:
        runtime = AiRuntime(
            api_base=runtime.api_base,
            api_key=runtime.api_key,
            text_model=settings.search_ai_model,
            vision_model=runtime.vision_model,
            key_source=runtime.key_source,
        )
    return AiWebProvider(runtime, settings, transport)


def build_providers(
    settings: Settings, transport: httpx.AsyncBaseTransport | None = None
) -> tuple[SearchProvider, SearchProvider | None]:
    """``(paid_or_default, free_or_None)`` - the pair a :class:`SearchService` chooses between."""
    return build_provider(settings, transport), build_free_provider(settings, transport)
