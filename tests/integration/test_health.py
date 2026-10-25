import httpx
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from procurement.api.app import create_app
from procurement.core.config import Settings


def settings_for(url: str) -> Settings:
    return Settings(database_url=url, _env_file=None)  # type: ignore[arg-type,call-arg]


async def test_liveness_and_database_health_are_separate(
    database_url: str, engine: AsyncEngine
) -> None:
    app = create_app(settings_for(database_url), engine=engine)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t"
    ) as client:
        assert (await client.get("/health")).json() == {"status": "ok"}
        response = await client.get("/health/db")
        assert response.status_code == 200 and response.json() == {"status": "ok"}


async def test_database_outage_degrades_only_the_db_check_without_leaking_secrets() -> None:
    dead_url = "postgresql+asyncpg://user:topsecret@127.0.0.1:1/none"
    engine = create_async_engine(dead_url, poolclass=NullPool, connect_args={"timeout": 1})
    app = create_app(settings_for(dead_url), engine=engine)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t"
    ) as client:
        assert (await client.get("/health")).status_code == 200  # app is up
        response = await client.get("/health/db")
    assert response.status_code == 503
    assert response.json() == {"status": "unavailable", "error_code": "DB_UNAVAILABLE"}
    assert "topsecret" not in response.text
    await engine.dispose()
