"""Upload -> search: one confirmed import fans out into one grounded search per new product."""

from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from procurement.api.app import create_app
from procurement.core.config import Settings
from procurement.seed.run import seed
from procurement.services.search.providers.base import (
    AvailabilityEvidence,
    Listing,
    ProviderQuery,
)

MANAGER = {"X-Dev-User": "maria.keller@demo.example"}
VIEWER = {"X-Dev-User": "lena.novak@demo.example"}

HEADER = "Name,Product Code,Manufacturer,Category,Unit\n"
CATALOG_CSV = (
    HEADER
    + "Hex bolt M12x60 A2,FX-HB-M12-60,Brandt Fasteners,Fasteners,pcs\n"
    + "Gasket 80mm,SW-GK-80,Seal Works,Sealing,pcs\n"
)


class FakeProvider:
    """A contract-compliant LIVE-style provider: deterministic listings, no network."""

    supports_availability = False

    def __init__(self, name: str = "fakelive", supplier: str = "Northern Bolt Co") -> None:
        self.name = name
        self.is_demo = False
        self.supplier = supplier
        self.queries: list[str] = []

    async def discover(self, query: ProviderQuery) -> list[Listing]:
        self.queries.append(query.query)
        slug = f"{self.name}-{query.query.lower().replace(' ', '-')}"
        return [
            Listing(
                source_url=f"https://{slug}.example/offer",
                supplier_name=self.supplier,
                title=f"{query.query} - {self.supplier}",
                snippet="Stock item, ships in 7 days.",
            )
        ]

    async def check_availability(
        self, listings: Sequence[Listing]
    ) -> dict[str, AvailabilityEvidence]:
        return {}


def make_settings(url: str, tmp: Path) -> Settings:
    return Settings(
        database_url=url,
        _env_file=None,
        storage_dir=str(tmp / "up"),
        search_min_refresh_interval_seconds=0,
    )


@pytest.fixture
async def client(
    database_url: str,
    engine: AsyncEngine,
    sessionmaker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> AsyncIterator[httpx.AsyncClient]:
    async with sessionmaker() as session, session.begin():
        await seed(session)
    app = create_app(
        make_settings(database_url, tmp_path),
        engine=engine,
        search_provider=FakeProvider(),
        # A keyless free engine, so the free|paid choice can be proven end to end.
        free_search_provider=FakeProvider(name="fakefree", supplier="Free Listing Co"),
    )

    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")
    try:
        yield c
    finally:
        await c.aclose()


async def confirmed_job(client: httpx.AsyncClient) -> str:
    """Upload a catalog file and confirm it: the state the search automation starts from."""
    response = await client.post(
        "/api/v1/imports", files={"file": ("catalog.csv", CATALOG_CSV.encode())}, headers=MANAGER
    )
    assert response.status_code in (200, 201), response.text
    job: dict[str, Any] = response.json()
    confirmed = await client.post(
        f"/api/v1/imports/{job['id']}/confirm",
        json={"preview_sha256": job["preview"]["preview_sha256"], "acknowledge_rejected_rows": True},
        headers=MANAGER,
    )
    assert confirmed.status_code == 200, confirmed.text
    return str(job["id"])


async def from_import(
    client: httpx.AsyncClient, job_id: str, headers: dict[str, str] = MANAGER, **body: Any
) -> httpx.Response:
    return await client.post(f"/api/v1/searches/from-import/{job_id}", json=body, headers=headers)


async def test_one_search_per_imported_product(client: httpx.AsyncClient) -> None:
    job_id = await confirmed_job(client)
    response = await from_import(client, job_id)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["job_id"] == job_id and body["requested_external"] is True
    assert (body["searched"], body["failed"]) == (2, 0)
    assert [i["product_name"] for i in body["items"]] == ["Gasket 80mm", "Hex bolt M12x60 A2"]
    for item in body["items"]:
        assert item["error"] is None
        assert item["search_id"]
        assert (item["search_mode"], item["provider"]) == ("paid", "fakelive")
        assert item["candidates"] == 1
        assert item["top_supplier"] == "Northern Bolt Co"
        assert item["top_url"].startswith("https://fakelive-")


async def test_fan_out_is_bounded_and_respects_an_explicit_engine(client: httpx.AsyncClient) -> None:
    job_id = await confirmed_job(client)
    one = (await from_import(client, job_id, max_products=1)).json()
    assert len(one["items"]) == 1 and one["items"][0]["product_name"] == "Gasket 80mm"
    # An explicit engine is honoured per product, and the reported mode is the engine that
    # actually answered - the free run never borrows the paid engine's evidence, or vice versa.
    free = (await from_import(client, job_id, mode="free")).json()
    assert [i["search_mode"] for i in free["items"]] == ["free", "free"]
    assert [i["provider"] for i in free["items"]] == ["fakefree", "fakefree"]
    paid = (await from_import(client, job_id, mode="paid")).json()
    assert [i["search_mode"] for i in paid["items"]] == ["paid", "paid"]
    assert [i["provider"] for i in paid["items"]] == ["fakelive", "fakelive"]
    # Free and paid runs are separate runs of the same product: reopening one must not show the
    # other engine's results.
    reopened = (
        await client.get(f"/api/v1/searches/{paid['items'][0]['search_id']}", headers=MANAGER)
    ).json()
    assert (reopened["external"]["search_mode"], reopened["external"]["provider"]) == (
        "paid",
        "fakelive",
    )
    free_reopened = (
        await client.get(f"/api/v1/searches/{free['items'][0]['search_id']}", headers=MANAGER)
    ).json()
    assert free_reopened["external"]["search_mode"] == "free"
    # External lookup can be switched off entirely for a catalog-only pass.
    off = (await from_import(client, job_id, external=False)).json()
    assert off["requested_external"] is False
    assert all(i["candidates"] == 0 and i["search_id"] is None for i in off["items"])


async def test_refusals(client: httpx.AsyncClient) -> None:
    job_id = await confirmed_job(client)
    # A viewer may read stored results but never trigger provider calls.
    assert (await from_import(client, job_id, headers=VIEWER)).status_code == 403
    # An unknown import, and an import that has not been confirmed, are both refused.
    missing = await from_import(client, "00000000-0000-4000-8000-000000000000")
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "NOT_FOUND"
    # A different file, so this is a genuine unconfirmed (preview) job and not the duplicate of
    # the import already confirmed above.
    other = (CATALOG_CSV + "Washer M8,SW-WS-08,Seal Works,Sealing,pcs\n").encode()
    preview = await client.post(
        "/api/v1/imports", files={"file": ("other.csv", other)}, headers=MANAGER
    )
    assert preview.json()["status"] == "preview"
    unconfirmed = await from_import(client, str(preview.json()["id"]))
    assert unconfirmed.status_code == 422
    assert unconfirmed.json()["error"]["code"] == "SEARCH_INVALID"
