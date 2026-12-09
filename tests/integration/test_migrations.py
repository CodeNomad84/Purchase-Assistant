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
    "customers",
    "sales_requests",
    "customer_quotes",
    "customer_quote_revisions",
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
    "sales_request_items",
    "sales_request_item_candidates",
    "availability_checks",
    "auth_sessions",
    "auth_login_attempts",
    "password_reset_tokens",  # belongs to a user; organization_id is audit context only
    "webauthn_credentials",  # passkeys belong to a user, not an organization
    "webauthn_challenges",
    "ai_usage_logs",  # token metering per organization
    "organization_memberships",
    "platform_admins",
    "platform_audit_events",
    "comparisons",
    "comparison_entries",
    "approval_policies",
    "approval_requests",
    "approval_steps",
    "approval_step_decisions",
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
            "customer_quote_revisions",
            "approvals",
            "inquiry_approvals",
            "platform_audit_events",
            "approval_step_decisions",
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


def test_organization_settings_migration_backfills_and_round_trips(admin_url: str) -> None:
    """0003 -> 0004 backfills International defaults without touching other data; the downgrade
    removes the columns and the permission; re-upgrade works."""
    import json

    name = f"mig_{secrets.token_hex(6)}"
    url = _with_database(admin_url, name)
    run_sync(_admin(admin_url, f'CREATE DATABASE "{name}"'))
    try:
        migrate(url, "0003")
        run_sync(
            _admin(
                url,
                "INSERT INTO organizations (name, slug, status) VALUES ('Legacy Org', 'legacy-org', 'active')",
            )
        )
        migrate(url, "head")

        async def read() -> tuple[object, ...]:
            conn = await asyncpg.connect(url.replace("+asyncpg", ""))
            try:
                org = await conn.fetchrow(
                    "SELECT name, slug, settings::text AS s, settings_version FROM organizations"
                )
                perm = await conn.fetchval(
                    "SELECT count(*) FROM permissions WHERE code='organization.configure'"
                )
                grants = await conn.fetchval(
                    "SELECT count(*) FROM role_permissions rp JOIN permissions p "
                    "ON p.id = rp.permission_id WHERE p.code='organization.configure'"
                )
                return (
                    org["name"],
                    org["slug"],
                    json.loads(org["s"]),
                    org["settings_version"],
                    perm,
                    grants,
                )
            finally:
                await conn.close()

        name_, slug, settings, version, perm, grants = run_sync(read())
        assert (name_, slug, version, perm, grants) == ("Legacy Org", "legacy-org", 1, 1, 0)
        from procurement.schemas.organization_settings import default_settings_document

        assert settings == default_settings_document()

        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(command.downgrade, alembic_config(url), "0003").result()

        async def after_downgrade() -> tuple[set[str], int, str]:
            conn = await asyncpg.connect(url.replace("+asyncpg", ""))
            try:
                cols = {
                    r["column_name"]
                    for r in await conn.fetch(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_name='organizations'"
                    )
                }
                perms = await conn.fetchval(
                    "SELECT count(*) FROM permissions WHERE code='organization.configure'"
                )
                return cols, perms, await conn.fetchval("SELECT name FROM organizations")
            finally:
                await conn.close()

        cols, perms, org_name = run_sync(after_downgrade())
        assert "settings" not in cols and "settings_version" not in cols and perms == 0
        assert org_name == "Legacy Org"  # organization data survives the downgrade
        migrate(url)
        tables, diffs, *_ = run_sync(_inspect(url))
        assert tables == EXPECTED_TABLES and diffs == []
    finally:
        run_sync(_admin(admin_url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


def test_membership_migration_backfills_existing_assignments_and_round_trips(
    admin_url: str,
) -> None:
    """0005 -> 0006: every existing role assignment gets exactly one ACTIVE membership; nothing
    existing is changed or lost; the downgrade restores the 0005 shape and re-upgrade works."""
    name = f"mig_{secrets.token_hex(6)}"
    url = _with_database(admin_url, name)
    run_sync(_admin(admin_url, f'CREATE DATABASE "{name}"'))
    plain = url.replace("+asyncpg", "")
    try:
        migrate(url, "0005")

        async def seed_legacy() -> None:
            conn = await asyncpg.connect(plain)
            try:
                org = await conn.fetchval(
                    "INSERT INTO organizations (name, slug, status) "
                    "VALUES ('Legacy', 'legacy', 'active') RETURNING id"
                )
                user = await conn.fetchval(
                    "INSERT INTO users (email, display_name) VALUES ('a@b.example', 'A') RETURNING id"
                )
                for role_name in ("r1", "r2"):  # two roles, ONE membership expected
                    role = await conn.fetchval(
                        "INSERT INTO roles (organization_id, name) VALUES ($1, $2) RETURNING id",
                        org,
                        role_name,
                    )
                    await conn.execute(
                        "INSERT INTO user_role_assignments (organization_id, user_id, role_id) "
                        "VALUES ($1, $2, $3)",
                        org,
                        user,
                        role,
                    )
            finally:
                await conn.close()

        run_sync(seed_legacy())
        migrate(url, "head")

        async def read() -> tuple[list[str], int, int]:
            conn = await asyncpg.connect(plain)
            try:
                statuses = [
                    r["status"]
                    for r in await conn.fetch("SELECT status FROM organization_memberships")
                ]
                assignments = await conn.fetchval("SELECT count(*) FROM user_role_assignments")
                template_keys = await conn.fetchval(
                    "SELECT count(*) FROM roles WHERE template_key IS NOT NULL"
                )
                return statuses, assignments, template_keys
            finally:
                await conn.close()

        assert run_sync(read()) == (["active"], 2, 0)
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(command.downgrade, alembic_config(url), "0005").result()

        async def after_downgrade() -> tuple[set[str], int]:
            conn = await asyncpg.connect(plain)
            try:
                tables = {
                    r["tablename"]
                    for r in await conn.fetch(
                        "SELECT tablename FROM pg_tables WHERE schemaname='public'"
                    )
                }
                return tables, await conn.fetchval("SELECT count(*) FROM user_role_assignments")
            finally:
                await conn.close()

        tables, assignments = run_sync(after_downgrade())
        assert not tables & {"organization_memberships", "platform_admins", "platform_audit_events"}
        assert assignments == 2  # role assignments survive the downgrade
        migrate(url, "head")
        assert run_sync(read()) == (["active"], 2, 0)
    finally:
        run_sync(_admin(admin_url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


def test_quotation_migration_keeps_existing_quotes_enforces_new_rules_and_round_trips(
    admin_url: str,
) -> None:
    """0007 -> 0008 is additive: legacy quotes/revisions survive with NULL reference/date; the new
    unique reference (per supplier, case-insensitive) and validity CHECK hold; downgrade keeps data."""
    name = f"mig_{secrets.token_hex(6)}"
    url = _with_database(admin_url, name)
    run_sync(_admin(admin_url, f'CREATE DATABASE "{name}"'))
    try:
        migrate(url, "0007")

        async def seed_legacy() -> None:
            conn = await asyncpg.connect(url.replace("+asyncpg", ""))
            try:
                org = await conn.fetchval(
                    "INSERT INTO organizations (name, slug, status) "
                    "VALUES ('Legacy Org', 'legacy-org', 'active') RETURNING id"
                )
                supplier = await conn.fetchval(
                    "INSERT INTO suppliers (organization_id, name, normalized_name, status) "
                    "VALUES ($1, 'Acme', 'acme', 'approved') RETURNING id",
                    org,
                )
                for ref in ("RFQ-1", "RFQ-2"):
                    inquiry = await conn.fetchval(
                        "INSERT INTO inquiries (organization_id, reference, status) VALUES ($1, $2, 'draft') "
                        "RETURNING id",
                        org,
                        ref,
                    )
                    quote = await conn.fetchval(
                        "INSERT INTO quotes (organization_id, inquiry_id, supplier_id, status) "
                        "VALUES ($1, $2, $3, 'received') RETURNING id",
                        org,
                        inquiry,
                        supplier,
                    )
                    await conn.execute(
                        "INSERT INTO quote_revisions (organization_id, quote_id, revision_number, "
                        "currency, total_amount) VALUES ($1, $2, 1, 'EUR', 10)",
                        org,
                        quote,
                    )
            finally:
                await conn.close()

        run_sync(seed_legacy())
        migrate(url, "head")

        async def after_upgrade() -> tuple[object, ...]:
            conn = await asyncpg.connect(url.replace("+asyncpg", ""))
            try:
                rows = await conn.fetch(
                    "SELECT q.quotation_reference, r.quoted_on, r.total_amount "
                    "FROM quotes q JOIN quote_revisions r ON r.quote_id = q.id"
                )
                quotes = await conn.fetch("SELECT id, organization_id, supplier_id FROM quotes")
                errors: list[str] = []
                # case-insensitive uniqueness of (supplier, reference) on the same supplier
                await conn.execute(
                    "UPDATE quotes SET quotation_reference = 'Q-1' WHERE id = $1", quotes[0]["id"]
                )
                try:
                    await conn.execute(
                        "UPDATE quotes SET quotation_reference = 'q-1' WHERE id = $1",
                        quotes[1]["id"],
                    )
                except asyncpg.UniqueViolationError:
                    errors.append("unique")
                try:
                    await conn.execute(
                        "UPDATE quotes SET quotation_reference = '  ' WHERE id = $1",
                        quotes[1]["id"],
                    )
                except asyncpg.CheckViolationError:
                    errors.append("blank")
                try:
                    await conn.execute(
                        "INSERT INTO quote_revisions (organization_id, quote_id, revision_number, "
                        "currency, total_amount, quoted_on, valid_until) "
                        "VALUES ($1, $2, 2, 'EUR', 1, '2026-02-01', '2026-01-01')",
                        quotes[0]["organization_id"],
                        quotes[0]["id"],
                    )
                except asyncpg.CheckViolationError:
                    errors.append("validity")
                return ([tuple(r) for r in rows], errors)
            finally:
                await conn.close()

        rows, errors = run_sync(after_upgrade())  # type: ignore[misc]
        assert len(rows) == 2 and all(r[0] is None and r[1] is None for r in rows)  # type: ignore[index]
        assert errors == ["unique", "blank", "validity"]

        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(command.downgrade, alembic_config(url), "0007").result()

        async def after_downgrade() -> tuple[int, int, set[str]]:
            conn = await asyncpg.connect(url.replace("+asyncpg", ""))
            try:
                cols = {
                    r["column_name"]
                    for r in await conn.fetch(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_name IN ('quotes', 'quote_revisions')"
                    )
                }
                return (
                    await conn.fetchval("SELECT count(*) FROM quotes"),
                    await conn.fetchval("SELECT count(*) FROM quote_revisions"),
                    cols,
                )
            finally:
                await conn.close()

        quotes_n, revisions_n, cols = run_sync(after_downgrade())
        assert (quotes_n, revisions_n) == (2, 2)  # commercial history survives the downgrade
        assert "quotation_reference" not in cols and "quoted_on" not in cols
        migrate(url)
        tables, diffs, *_ = run_sync(_inspect(url))
        assert tables == EXPECTED_TABLES and diffs == []
    finally:
        run_sync(_admin(admin_url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


def test_rfq_lifecycle_migration_backfills_statuses_audits_them_and_round_trips(
    admin_url: str,
) -> None:
    """0008 -> 0009 widens the status CHECK and derives each legacy request's state from the
    comparison / approval records it already has (those records are not touched)."""
    name = f"mig_{secrets.token_hex(6)}"
    url = _with_database(admin_url, name)
    run_sync(_admin(admin_url, f'CREATE DATABASE "{name}"'))
    try:
        migrate(url, "0008")

        async def seed_legacy() -> dict[str, str]:
            conn = await asyncpg.connect(url.replace("+asyncpg", ""))
            try:
                org = await conn.fetchval(
                    "INSERT INTO organizations (name, slug, status) "
                    "VALUES ('Legacy Org', 'legacy-org', 'active') RETURNING id"
                )
                user = await conn.fetchval(
                    "INSERT INTO users (email, display_name) VALUES ('u@x.example', 'U') RETURNING id"
                )
                supplier = await conn.fetchval(
                    "INSERT INTO suppliers (organization_id, name, normalized_name, status) "
                    "VALUES ($1, 'Acme', 'acme', 'approved') RETURNING id",
                    org,
                )
                ids: dict[str, str] = {}
                scenarios = {
                    "plain_draft": ("draft", None),
                    "draft_with_quote": ("draft", "quote"),
                    "open_untouched": ("open", None),
                    "with_comparison": ("open", "comparison"),
                    "pending": ("open", "pending"),
                    "approved": ("open", "approved"),
                    "rejected": ("imported", "rejected"),
                    "closed_stays": ("closed", "approved"),
                }
                for ref, (status, extra) in scenarios.items():
                    inquiry = await conn.fetchval(
                        "INSERT INTO inquiries (organization_id, reference, status) "
                        "VALUES ($1, $2, $3) RETURNING id",
                        org,
                        ref,
                        status,
                    )
                    ids[ref] = str(inquiry)
                    if extra is None:
                        continue
                    if extra == "quote":
                        await conn.execute(
                            "INSERT INTO quotes (organization_id, inquiry_id, supplier_id, status)"
                            " VALUES ($1, $2, $3, 'received')",
                            org,
                            inquiry,
                            supplier,
                        )
                        continue
                    comparison = await conn.fetchval(
                        "INSERT INTO comparisons (organization_id, inquiry_id, created_by_user_id, status, "
                        "price_weight, lead_time_weight) VALUES ($1, $2, $3, 'draft', 100, 0) "
                        "RETURNING id",
                        org,
                        inquiry,
                        user,
                    )
                    if extra == "comparison":
                        continue
                    await conn.execute(
                        "INSERT INTO approval_requests (organization_id, comparison_id, "
                        "comparison_version, status, payload, payload_sha256, policy_version, "
                        "block_self_approval, requested_by_user_id) "
                        "VALUES ($1, $2, 1, $3, '{}', $4, 1, true, $5)",
                        org,
                        comparison,
                        extra,
                        "0" * 64,
                        user,
                    )
                return ids
            finally:
                await conn.close()

        ids = run_sync(seed_legacy())
        migrate(url, "head")

        async def read() -> tuple[dict[str, str], int, int, int, int]:
            conn = await asyncpg.connect(url.replace("+asyncpg", ""))
            try:
                rows = await conn.fetch("SELECT reference, status FROM inquiries")
                audits = await conn.fetchval(
                    "SELECT count(*) FROM audit_logs WHERE action = 'rfq.status_backfilled'"
                )
                requests = await conn.fetchval("SELECT count(*) FROM approval_requests")
                comparisons = await conn.fetchval("SELECT count(*) FROM comparisons")
                try:
                    await conn.execute(
                        "UPDATE inquiries SET status = 'bogus' WHERE reference = 'plain_draft'"
                    )
                    bogus = 0
                except asyncpg.CheckViolationError:
                    bogus = 1
                return (
                    {r["reference"]: r["status"] for r in rows},
                    audits,
                    requests,
                    comparisons,
                    bogus,
                )

            finally:
                await conn.close()

        statuses, audits, requests, comparisons, bogus = run_sync(read())
        assert statuses == {
            "plain_draft": "draft",  # nothing to derive: stays a draft
            "draft_with_quote": "open",  # it already held a quotation
            "open_untouched": "open",
            "with_comparison": "evaluation",
            "pending": "approval_pending",
            "approved": "approved",
            "rejected": "rejected",
            "closed_stays": "closed",  # never rewritten
        }
        assert audits == 5  # every changed row is audited
        assert (requests, comparisons) == (4, 5)  # comparison/approval records untouched
        assert bogus == 1 and ids  # the widened CHECK still rejects unknown states

        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(command.downgrade, alembic_config(url), "0008").result()

        async def after_downgrade() -> tuple[set[tuple[str, str]], set[str]]:
            conn = await asyncpg.connect(url.replace("+asyncpg", ""))
            try:
                cols = {
                    (r["table_name"], r["column_name"])
                    for r in await conn.fetch(
                        "SELECT table_name, column_name FROM information_schema.columns "
                        "WHERE table_name IN ('inquiries', 'line_items')"
                    )
                }
                states = {r["status"] for r in await conn.fetch("SELECT status FROM inquiries")}
                return cols, states

            finally:
                await conn.close()

        cols, states = run_sync(after_downgrade())
        assert ("line_items", "specification") not in cols
        assert ("inquiries", "description") not in cols
        assert ("line_items", "description") in cols  # the pre-existing column is kept
        assert states <= {"draft", "imported", "open", "closed", "cancelled"}
        migrate(url)
        tables, diffs, *_ = run_sync(_inspect(url))
        assert tables == EXPECTED_TABLES and diffs == []
    finally:
        run_sync(_admin(admin_url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
