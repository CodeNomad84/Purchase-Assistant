import secrets
from concurrent.futures import ThreadPoolExecutor

import asyncpg
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

import procurement.models  # noqa: F401
from procurement.db.base import Base
from tests.conftest import _admin, _with_database, alembic_config, migrate, run_sync

EXPECTED_TABLES = {
    "organizations",
    "users",
    "permissions",
    "roles",
    "role_permissions",
    "user_role_assignments",
    "suppliers",
    "inquiries",
    "source_documents",
    "line_items",
    "extraction_runs",
    "sourcing_runs",
    "sourcing_candidates",
    "quotes",
    "quote_revisions",
    "approvals",
    "purchase_orders",
    "purchase_order_revisions",
    "outbox_events",
    "audit_logs",
    "legacy_import_records",
    "supplier_review_candidates",
    "products",
    "product_aliases",
    "supplier_products",
    "historical_quotes",
    "import_jobs",
    "inquiry_approvals",
    "search_caches",
    "search_cache_results",
    "availability_checks",
    "alembic_version",
}


async def _inspect(url: str):  # type: ignore[no-untyped-def]
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            tables = await conn.run_sync(lambda c: set(inspect(c).get_table_names()))
            diffs = await conn.run_sync(
                lambda c: compare_metadata(
                    MigrationContext.configure(c, opts={"compare_type": True}), Base.metadata
                )
            )
            triggers = (
                await conn.execute(
                    text("SELECT event_object_table, trigger_name FROM information_schema.triggers")
                )
            ).all()
            version = (
                await conn.execute(text("SELECT version_num FROM alembic_version"))
            ).scalar_one()
        return tables, diffs, triggers, version
    finally:
        await engine.dispose()


def test_upgrade_from_empty_database_creates_full_schema(admin_url: str) -> None:
    name = f"mig_{secrets.token_hex(6)}"
    url = _with_database(admin_url, name)
    run_sync(_admin(admin_url, f'CREATE DATABASE "{name}"'))
    try:
        migrate(url)
        tables, diffs, triggers, version = run_sync(_inspect(url))
        head = ScriptDirectory.from_config(alembic_config(url)).get_current_head()
        assert tables == EXPECTED_TABLES
        assert version == head
        assert diffs == [], "models and migration have drifted"
        protected = {t for t, _ in triggers}
        assert protected == {
            "audit_logs",
            "quote_revisions",
            "purchase_order_revisions",
            "approvals",
            "inquiry_approvals",
        }
    finally:
        run_sync(_admin(admin_url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


def test_downgrade_then_upgrade_round_trips(admin_url: str) -> None:
    name = f"mig_{secrets.token_hex(6)}"
    url = _with_database(admin_url, name)
    run_sync(_admin(admin_url, f'CREATE DATABASE "{name}"'))
    try:
        migrate(url)
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(command.downgrade, alembic_config(url), "base").result()
        tables, _, triggers, _ = run_sync(_inspect_after_downgrade(url))
        assert tables == {"alembic_version"}
        assert triggers == []
        migrate(url)
        tables, diffs, *_ = run_sync(_inspect(url))
        assert tables == EXPECTED_TABLES and diffs == []
    finally:
        run_sync(_admin(admin_url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


async def _inspect_after_downgrade(url: str):  # type: ignore[no-untyped-def]
    conn = await asyncpg.connect(url.replace("+asyncpg", ""))
    try:
        tables = {
            r["tablename"]
            for r in await conn.fetch("SELECT tablename FROM pg_tables WHERE schemaname='public'")
        }
        triggers = await conn.fetch("SELECT 1 FROM pg_trigger WHERE NOT tgisinternal")
        functions = await conn.fetch("SELECT 1 FROM pg_proc WHERE proname='forbid_mutation'")
        assert functions == []
        return tables, None, list(triggers), None
    finally:
        await conn.close()


def test_offline_sql_generation_works() -> None:
    """`alembic upgrade head --sql` renders without a database (review aid for DBAs)."""
    import io
    from contextlib import redirect_stdout

    config = alembic_config("postgresql+asyncpg://u:p@localhost/none")
    buffer = io.StringIO()
    with ThreadPoolExecutor(max_workers=1) as pool, redirect_stdout(buffer):
        pool.submit(command.upgrade, config, "head", True).result()
    assert "CREATE TABLE line_items" in buffer.getvalue()
