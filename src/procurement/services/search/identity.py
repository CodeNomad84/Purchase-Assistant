"""What is being searched for, and the cache key derived from it.

The key covers every field that makes products materially different (code, manufacturer, model,
specification, region, currency) plus the provider and kind, so two different products - or the
same query against demo vs live providers - never share a cache entry.
"""

import hashlib
import json
import uuid
from dataclasses import dataclass
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from procurement.core.errors import AppError, ErrorCode
from procurement.core.text import collapse_whitespace, normalize_name
from procurement.legacy.normalize import NormalizationError, parse_currency
from procurement.models.enums import SearchKind

CACHE_SCHEMA_VERSION: Final = 1
# "paid" = the configured live provider (Tavily/Serper/demo in a local deployment);
# "free" = the keyless DuckDuckGo engine. They never share a cache entry.
SearchMode = Literal["free", "paid"]


class SearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    query: str | None = Field(default=None, max_length=200)
    product_code: str | None = Field(default=None, max_length=100)
    manufacturer: str | None = Field(default=None, max_length=100)
    model: str | None = Field(default=None, max_length=100)
    specification: str | None = Field(default=None, max_length=300)
    region: str | None = Field(default=None, pattern=r"^[A-Za-z]{2}$")
    currency: str | None = Field(default=None, max_length=3)
    product_id: uuid.UUID | None = None
    refresh: bool = False  # explicit manual refresh: bypass the fresh-cache shortcut
    external: bool = True
    # Which engine to ask. None = the deployment's configured default (paid when a paid key
    # exists, otherwise the free engine). An explicit choice is honored and audited.
    mode: SearchMode | None = None
    # Confidential run: only the member who ran it (and the executive level) can reopen it.
    is_private: bool = False

    @model_validator(mode="after")
    def _something_to_search(self) -> "SearchInput":
        if not any((self.query, self.product_code, self.manufacturer, self.model, self.product_id)):
            raise ValueError("Enter a product name, code, manufacturer or model to search for.")
        return self


@dataclass(frozen=True)
class Identity:
    query: str
    normalized_query: str
    product_code: str | None
    manufacturer: str | None
    model: str | None
    specification: str | None
    region: str | None
    currency: str | None
    product_id: uuid.UUID | None

    def as_parameters(self) -> dict[str, str | None]:
        return {
            "query": self.query,
            "product_code": self.product_code,
            "manufacturer": self.manufacturer,
            "model": self.model,
            "specification": self.specification,
            "region": self.region,
            "currency": self.currency,
            "product_id": str(self.product_id) if self.product_id else None,
        }

    @classmethod
    def from_parameters(cls, query: str, normalized: str, params: dict[str, object]) -> "Identity":
        def get(key: str) -> str | None:
            value = params.get(key)
            return str(value) if value else None

        pid = get("product_id")
        return cls(
            query=query,
            normalized_query=normalized,
            product_code=get("product_code"),
            manufacturer=get("manufacturer"),
            model=get("model"),
            specification=get("specification"),
            region=get("region"),
            currency=get("currency"),
            product_id=uuid.UUID(pid) if pid else None,
        )


def _clean(value: str | None) -> str | None:
    return collapse_whitespace(value) or None if value else None


def build_identity(
    inp: SearchInput,
    *,
    catalog_name: str | None = None,
    catalog_code: str | None = None,
    catalog_manufacturer: str | None = None,
    catalog_model: str | None = None,
) -> Identity:
    """Typed values win over the catalog product's; nothing is inferred beyond what is given."""
    code = _clean(inp.product_code) or _clean(catalog_code)
    manufacturer = _clean(inp.manufacturer) or _clean(catalog_manufacturer)
    model = _clean(inp.model) or _clean(catalog_model)
    query = (
        _clean(inp.query)
        or _clean(catalog_name)
        or " ".join(p for p in (manufacturer, code, model) if p)
    )
    currency: str | None = None
    if inp.currency:
        try:
            currency = parse_currency(inp.currency)
        except NormalizationError as exc:
            raise AppError(ErrorCode.SEARCH_INVALID, f"Currency: {exc.message}") from exc
    return Identity(
        query=query,
        normalized_query=normalize_name(query),
        product_code=code,
        manufacturer=manufacturer,
        model=model,
        specification=_clean(inp.specification),
        region=inp.region.upper() if inp.region else None,
        currency=currency,
        product_id=inp.product_id,
    )


def cache_key(identity: Identity, provider: str, kind: SearchKind) -> str:
    def norm(value: str | None) -> str | None:
        return normalize_name(value) if value else None

    material = {
        "v": CACHE_SCHEMA_VERSION,
        "kind": kind.value,
        "provider": provider,
        "q": identity.normalized_query,
        "code": norm(identity.product_code),
        "mfr": norm(identity.manufacturer),
        "model": norm(identity.model),
        "spec": norm(identity.specification),
        "region": identity.region,
        "currency": identity.currency,
    }
    return hashlib.sha256(json.dumps(material, sort_keys=True).encode()).hexdigest()
