"""Requested line items: upload -> deterministic extraction -> automatic supplier search.

Uses a LIVE-style provider so the shortlist is populated by a real (fake) discovery call, and the
demo organization's seeded roles for the confidentiality checks.
"""

import uuid
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from procurement.api.app import create_app
from procurement.core.config import Settings
from procurement.models import Organization
from procurement.seed.run import seed
from procurement.services.search.providers.base import (
    AvailabilityEvidence,
    Listing,
    ProviderQuery,
)
from tests.integration.workflow_support import World

CUSTOMERS = "/api/v1/customers"
REQUESTS = "/api/v1/sales-requests"
BUYER_ROLE = "Buyer / Purchaser"
EXEC_ROLE = "CEO / Executive Approver"

CSV_FILE = (
    "Name,Qty,Unit,Code\n"
    "Hex bolt M10,1200,PCS,HB-10\n"
    'Bolt M12,"1,200",,\n'  # ambiguous quantity: reported, never guessed
    "Washer M10,,,\n"
)


class FakeProvider:
    """A contract-compliant live-style provider: two listings for any query."""

    name = "fakelive"
    is_demo = False
    supports_availability = False

    def __init__(self) -> None:
        self.calls = 0

    async def discover(self, query: ProviderQuery) -> list[Listing]:
        self.calls += 1
        return [
            Listing(f"https://shop-a.example/p/{self.calls}", title="Bolt A"),
            Listing(f"https://shop-b.example/p/{self.calls}", title="Bolt B"),
        ]

    async def check_availability(
        self, listings: Sequence[Listing]
    ) -> dict[str, AvailabilityEvidence]:
        return {}


@pytest.fixture
async def ctx(
    database_url: str,
    engine: AsyncEngine,
    sessionmaker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> AsyncIterator[tuple[World, FakeProvider]]:
    async with sessionmaker() as session, session.begin():
        await seed(session)
        org = (
            await session.execute(select(Organization).where(Organization.slug == "demo-northwind"))
        ).scalar_one()
        demo_org = org.id
    provider = FakeProvider()
    settings = Settings(
        database_url=database_url,
        _env_file=None,
        storage_dir=str(tmp_path / "uploads"),
        search_min_refresh_interval_seconds=0,
    )
    app = create_app(settings, engine=engine, search_provider=provider)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t"
    ) as client:
        world = World(client, sessionmaker, demo_org, demo_org, uuid.uuid4(), {})
        yield world, provider


async def new_request(world: World, headers: dict[str, str], **body: Any) -> dict[str, Any]:
    r = await world.client.post(
        CUSTOMERS, headers=headers, json={"name": f"Acme {uuid.uuid4().hex[:6]}"}
    )
    assert r.status_code == 201, r.text
    r = await world.client.post(
        REQUESTS, headers=headers, json={"customer_id": r.json()["id"], **body}
    )
    assert r.status_code == 201, r.text
    return r.json()  # type: ignore[no-any-return]


async def upload(
    world: World, request_id: str, headers: dict[str, str], content: str = CSV_FILE
) -> httpx.Response:
    return await world.client.post(
        f"{REQUESTS}/{request_id}/items",
        headers=headers,
        files={"file": ("request.csv", content.encode("utf-8"))},
    )


async def test_upload_extracts_lines_and_searches_each_one_automatically(
    ctx: tuple[World, FakeProvider],
) -> None:
    world, provider = ctx
    buyer = await world.make_member("items.buyer@demo.example", BUYER_ROLE)
    request = await new_request(world, buyer, title="Fasteners")

    r = await upload(world, request["id"], buyer)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["duplicate"] is False
    assert [i["name"] for i in body["items"]] == ["Hex bolt M10", "Washer M10"]
    assert [i["line_number"] for i in body["items"]] == [1, 2]
    assert body["items"][0]["quantity"] == "1200.000000"
    assert body["items"][0]["unit"] == "PCS"
    assert body["items"][1]["quantity"] is None  # never defaulted
    assert [i["code"] for i in body["issues"]] == ["AMBIGUOUS_DECIMAL"]

    # The background task ran before the response was returned, so the shortlist is already there.
    r = await world.client.get(f"{REQUESTS}/{request['id']}/items", headers=buyer)
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert all(i["searched_at"] is not None for i in items)
    assert all(i["search_error"] is None for i in items)
    first = items[0]["candidates"]
    assert [c["rank"] for c in first] == [1, 2]
    assert first[0]["source_url"] == "https://shop-a.example/p/1"
    assert provider.calls >= 2

    # Same file again: idempotent, not duplicated.
    r = await upload(world, request["id"], buyer)
    assert r.status_code == 201, r.text
    assert r.json()["duplicate"] is True
    assert len(r.json()["items"]) == 2

    # A different file on the same request is refused rather than merged.
    r = await upload(world, request["id"], buyer, content="Name\nNut M8\n")
    assert r.status_code == 409, r.text
    assert r.json()["error"]["code"] == "SALES_CONFLICT"


async def test_only_draft_requests_take_files_and_only_readable_formats(
    ctx: tuple[World, FakeProvider],
) -> None:
    world, _ = ctx
    buyer = await world.make_member("items.draft@demo.example", BUYER_ROLE)
    request = await new_request(world, buyer)

    r = await world.client.post(
        f"{REQUESTS}/{request['id']}/items",
        headers=buyer,
        files={"file": ("request.pdf", b"%PDF-1.7\n")},
    )
    assert r.status_code == 415, r.text

    r = await upload(world, request["id"], buyer, content="Price\n10\n")
    assert r.status_code == 422, r.text
    assert "product-name column" in r.json()["error"]["message"]

    r = await world.client.post(
        f"{REQUESTS}/{request['id']}/submit", headers=buyer, json={"expected_version": 1}
    )
    assert r.status_code == 200, r.text
    r = await upload(world, request["id"], buyer)
    assert r.status_code == 409, r.text
    assert r.json()["error"]["code"] == "SALES_INVALID_STATE"


async def test_confidential_items_are_invisible_to_peers_but_not_to_the_executive_level(
    ctx: tuple[World, FakeProvider],
) -> None:
    world, _ = ctx
    owner = await world.make_member("items.owner@demo.example", BUYER_ROLE)
    peer = await world.make_member("items.peer@demo.example", BUYER_ROLE)
    execu = await world.make_member("items.exec@demo.example", EXEC_ROLE)
    request = await new_request(world, owner, title="Secret tender", is_private=True)
    r = await upload(world, request["id"], owner)
    assert r.status_code == 201, r.text

    # A peer with the very same role sees nothing at all - not even that the request exists.
    for path in (f"{REQUESTS}/{request['id']}", f"{REQUESTS}/{request['id']}/items"):
        r = await world.client.get(path, headers=peer)
        assert r.status_code == 404, (path, r.text)
    r = await world.client.get(REQUESTS, headers=peer)
    assert request["id"] not in [i["id"] for i in r.json()["items"]]
    r = await upload(world, request["id"], peer)
    assert r.status_code == 404, r.text

    # The executive level may read (and audit) it.
    r = await world.client.get(f"{REQUESTS}/{request['id']}/items", headers=execu)
    assert r.status_code == 200, r.text
    assert len(r.json()["items"]) == 2
    r = await world.client.get(f"{REQUESTS}/{request['id']}", headers=execu)
    assert r.status_code == 200 and r.json()["is_private"] is True

    # Only the creator (or the executive level) may lift the confidentiality.
    r = await world.client.put(
        f"{REQUESTS}/{request['id']}",
        headers=peer,
        json={"is_private": False, "expected_version": 1},
    )
    assert r.status_code == 404, r.text
    r = await world.client.put(
        f"{REQUESTS}/{request['id']}",
        headers=owner,
        json={"is_private": False, "expected_version": 1},
    )
    assert r.status_code == 200, r.text
    assert r.json()["is_private"] is False
    r = await world.client.get(f"{REQUESTS}/{request['id']}/items", headers=peer)
    assert r.status_code == 200 and len(r.json()["items"]) == 2
