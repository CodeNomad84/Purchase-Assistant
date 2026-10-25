import httpx

from procurement.core.config import Settings
from procurement.core.errors import AppError, ErrorCode
from procurement.services.search.providers.base import SearchProvider
from procurement.services.search.providers.demo import DemoProvider
from procurement.services.search.providers.serper import SerperProvider
from procurement.services.search.providers.tavily import TavilyProvider


def build_provider(
    settings: Settings, transport: httpx.AsyncBaseTransport | None = None
) -> SearchProvider:
    """Pick the provider from configuration. A configured-but-failing live provider is never
    silently replaced by demo data; only an unconfigured deployment uses the demo provider."""
    choice = settings.search_provider
    tavily = settings.tavily_api_key.get_secret_value() if settings.tavily_api_key else None
    serper = settings.serper_api_key.get_secret_value() if settings.serper_api_key else None
    timeout = settings.search_timeout_seconds
    if choice == "auto":
        choice = "tavily" if tavily else "serper" if serper else "demo"
    if choice == "tavily":
        if not tavily:
            raise AppError(ErrorCode.SEARCH_NOT_CONFIGURED, "TAVILY_API_KEY is not set.")
        return TavilyProvider(tavily, timeout, transport)
    if choice == "serper":
        if not serper:
            raise AppError(ErrorCode.SEARCH_NOT_CONFIGURED, "SERPER_API_KEY is not set.")
        return SerperProvider(serper, timeout, transport)
    return DemoProvider()
