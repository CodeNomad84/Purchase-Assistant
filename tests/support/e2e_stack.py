"""Disposable full stack for real-browser tests (TEST USE ONLY - never run against real data).

Creates a throw-away database on the TEST_DATABASE_ADMIN_URL server (migrated + seeded + a second
tenant and a two-organization user), then serves:

* a test OIDC provider            http://localhost:<idp>
* the API with OIDC enabled       http://localhost:<api>
* the production-built frontend   http://localhost:<web>   (built from a COPY of frontend/)

Usage:  python -m tests.support.e2e_stack --work <dir> [--idp 5200 --api 5201 --web 3201]
It prints READY once everything accepts connections and tears everything down on SIGINT/SIGTERM.
"""

import argparse
import asyncio
import os
import secrets
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
import uuid
from decimal import Decimal
from pathlib import Path

import asyncpg
from alembic import command
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from procurement.models import (
    Inquiry,
    LineItem,
    Organization,
    OrganizationMembership,
    Permission,
    PlatformAdmin,
    Role,
    RolePermission,
    Supplier,
    User,
    UserRoleAssignment,
)
from procurement.models.enums import InquiryStatus, SupplierStatus
from procurement.repositories.commercial import QuoteRepository
from procurement.schemas.commercial import QuoteCreate, QuoteRevisionCreate
from procurement.seed.run import seed
from tests.conftest import ROOT, _admin_url, _with_database, alembic_config

USERS = [
    "maria.keller@demo.example",  # category manager (organization.configure)
    "omar.haddad@demo.example",  # buyer
    "lena.novak@demo.example",  # viewer
    "admin@other.example",  # second tenant
    "multi@demo.example",  # member of both tenants
    "stranger@nowhere.example",  # not provisioned
    "admin@demo.example",  # demo Organization Admin
    "platform@ops.example",  # platform administrator, member of no organization
    "newhire@demo.example",  # invited by the browser suite
    "requester@demo.example",  # Department Requester
    "requester2@demo.example",  # another Department Requester (cannot touch the first one's drafts)
    "pm@demo.example",  # Procurement Manager (reviewer)
    "fin@demo.example",  # Finance / Budget Approver (reviewer)
]


async def prepare(admin_url: str, name: str) -> str:
    conn = await asyncpg.connect(admin_url.replace("+asyncpg", ""))
    try:
        await conn.execute(f'CREATE DATABASE "{name}"')
    finally:
        await conn.close()
    url = _with_database(admin_url, name)
    await asyncio.to_thread(command.upgrade, alembic_config(url), "head")
    engine = create_async_engine(url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s, s.begin():
        await seed(s)
        demo = (await s.execute(select(Organization))).scalar_one()
        other = Organization(name="Other Corp", slug="other-corp")
        s.add(other)
        await s.flush()
        manager = (
            await s.execute(
                select(Role).where(Role.organization_id == demo.id, Role.name == "category_manager")
            )
        ).scalar_one()
        viewer = (
            await s.execute(
                select(Role).where(Role.organization_id == demo.id, Role.name == "viewer")
            )
        ).scalar_one()
        other_role = Role(organization_id=other.id, name="category_manager")
        s.add(other_role)
        await s.flush()
        perms = (
            await s.execute(select(RolePermission).where(RolePermission.role_id == manager.id))
        ).scalars()
        for rp in perms:
            s.add(RolePermission(role_id=other_role.id, permission_id=rp.permission_id))
        _ = Permission  # permission catalogue already seeded
        ops = User(email="platform@ops.example", display_name="Platform Ops")
        s.add(ops)
        await s.flush()
        s.add(PlatformAdmin(user_id=ops.id))
        admin = User(email="admin@other.example", display_name="Other Admin")
        multi = User(email="multi@demo.example", display_name="Multi Tenant User")
        s.add_all([admin, multi])
        await s.flush()
        s.add_all(
            [
                OrganizationMembership(organization_id=other.id, user_id=admin.id),
                OrganizationMembership(organization_id=demo.id, user_id=multi.id),
                OrganizationMembership(organization_id=other.id, user_id=multi.id),
            ]
        )
        await s.flush()
        s.add_all(
            [
                UserRoleAssignment(
                    organization_id=other.id, user_id=admin.id, role_id=other_role.id
                ),
                UserRoleAssignment(organization_id=demo.id, user_id=multi.id, role_id=viewer.id),
                UserRoleAssignment(
                    organization_id=other.id, user_id=multi.id, role_id=other_role.id
                ),
            ]
        )
        await _seed_workflow(s, demo.id)
    await engine.dispose()
    return url


async def _seed_workflow(s: AsyncSession, org_id: uuid.UUID) -> None:
    """Synthetic RFQ with quotations in two currencies (one without lead time), two reviewers."""
    inquiry = Inquiry(
        organization_id=org_id,
        reference="RFQ-E2E-1",
        title="Bolts and nuts",
        status=InquiryStatus.OPEN,
    )
    s.add(inquiry)
    await s.flush()
    s.add(
        LineItem(
            organization_id=org_id,
            inquiry_id=inquiry.id,
            line_number=1,
            description="Hex bolt M10x50",
            quantity=Decimal("500"),
            unit="pcs",
        )
    )
    offers = [
        ("Acme Fasteners", SupplierStatus.APPROVED, "EUR", "1000.00", 12),
        ("Beta Metals", SupplierStatus.APPROVED, "EUR", "930.50", None),
        ("Gamma Supply", SupplierStatus.PENDING_REVIEW, "USD", "1100.00", 9),
    ]
    for name, status, currency, total, lead in offers:
        supplier = Supplier(
            organization_id=org_id, name=name, normalized_name=name.lower(), status=status
        )
        s.add(supplier)
        await s.flush()
        await QuoteRepository(s, org_id).add(
            QuoteCreate(
                inquiry_id=inquiry.id,
                supplier_id=supplier.id,
                first_revision=QuoteRevisionCreate(
                    currency=currency,
                    total_amount=Decimal(total),
                    lead_time_days=lead,
                    payload={"payment_terms": "Net 30"} if name == "Acme Fasteners" else {},
                ),
            )
        )
    await _seed_quotation_workflow(s, org_id)
    for email, role in (
        ("pm@demo.example", "Procurement Manager"),
        ("fin@demo.example", "Finance / Budget Approver"),
        ("requester@demo.example", "Department Requester"),
        ("requester2@demo.example", "Department Requester"),
    ):
        user = User(email=email, display_name=email.split("@")[0].upper())
        s.add(user)
        await s.flush()
        s.add(OrganizationMembership(organization_id=org_id, user_id=user.id))
        await s.flush()
        role_id = (
            await s.execute(
                select(Role.id).where(Role.organization_id == org_id, Role.name == role)
            )
        ).scalar_one()
        s.add(UserRoleAssignment(organization_id=org_id, user_id=user.id, role_id=role_id))


async def _seed_quotation_workflow(s: AsyncSession, org_id: uuid.UUID) -> None:
    """A two-line RFQ with no quotations yet, plus suppliers in every eligibility state. The
    product has no RFQ-creation feature in this milestone, so the browser suite starts from it."""
    inquiry = Inquiry(
        organization_id=org_id,
        reference="RFQ-E2E-2",
        title="Cable and connectors",
        status=InquiryStatus.OPEN,
    )
    s.add(inquiry)
    await s.flush()
    for number, description, quantity, unit in (
        (1, "Cable 3x1.5", "50", "m"),
        (2, "Connector 16A", "100", "pcs"),
    ):
        s.add(
            LineItem(
                organization_id=org_id,
                inquiry_id=inquiry.id,
                line_number=number,
                description=description,
                quantity=Decimal(quantity),
                unit=unit,
            )
        )
    for name, status in (
        ("Epsilon Corp", SupplierStatus.APPROVED),
        ("Zeta Trading", SupplierStatus.APPROVED),
        ("Delta Blocked", SupplierStatus.BLOCKED),
    ):
        s.add(
            Supplier(organization_id=org_id, name=name, normalized_name=name.lower(), status=status)
        )


def wait_http(url: str, timeout: float = 90) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            urllib.request.urlopen(url, timeout=2)
            return
        except Exception:
            time.sleep(0.5)
    raise SystemExit(f"timeout waiting for {url}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True, type=Path)
    ap.add_argument("--idp", type=int, default=5200)
    ap.add_argument("--api", type=int, default=5201)
    ap.add_argument("--web", type=int, default=3201)
    ap.add_argument("--clamd", default="", help="host:port of a clamd-compatible scanner")
    ap.add_argument("--app-env", default="local")
    args = ap.parse_args()
    work: Path = args.work
    work.mkdir(parents=True, exist_ok=True)
    admin = _admin_url()
    name = f"e2e_{secrets.token_hex(5)}"
    db_url = asyncio.run(prepare(admin, name))
    procs: list[subprocess.Popen[bytes]] = []
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    idp_url, api_url, web_url = (
        f"http://localhost:{args.idp}",
        f"http://localhost:{args.api}",
        f"http://localhost:{args.web}",
    )

    def cleanup(*_: object) -> None:
        for p in reversed(procs):
            p.terminate()
        for p in procs:
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()
        try:
            conn = asyncio.run(asyncpg.connect(admin.replace("+asyncpg", "")))
            asyncio.run(conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
            asyncio.run(conn.close())
        except Exception as exc:  # best effort; the name is unique and disposable
            print("cleanup warning:", type(exc).__name__, file=sys.stderr)
        shutil.rmtree(work / "uploads", ignore_errors=True)
        sys.exit(0)

    signal.signal(signal.SIGTERM, cleanup)
    signal.signal(signal.SIGINT, cleanup)
    try:
        idp_cmd = [
            sys.executable,
            "-m",
            "tests.support.oidc_provider",
            "--port",
            str(args.idp),
            "--issuer",
            idp_url,
            "--redirect-uri",
            f"{api_url}/api/v1/auth/callback",
        ]
        for email in USERS:
            idp_cmd += ["--user", email]
        procs.append(subprocess.Popen(idp_cmd, cwd=ROOT, env=env))
        api_env = {
            **env,
            "DATABASE_URL": db_url,
            "APP_ENV": args.app_env,
            "OIDC_ISSUER": idp_url,
            "OIDC_CLIENT_ID": "procurement-web",
            "OIDC_ALLOW_INSECURE_HTTP": "true",
            "PUBLIC_API_URL": api_url,
            "WEB_BASE_URL": web_url,
            "CORS_ORIGINS": f'["{web_url}"]',
            "STORAGE_DIR": str(work / "uploads"),
            "SESSION_IDLE_MINUTES": "30",
        }
        if args.clamd:
            api_env["CLAMD_ADDRESS"] = args.clamd
        procs.append(
            subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "procurement.api.main:app",
                    "--port",
                    str(args.api),
                ],
                cwd=ROOT,
                env=api_env,
            )
        )
        build = work / "web"
        if build.exists():
            shutil.rmtree(build)
        shutil.copytree(
            ROOT / "frontend",
            build,
            ignore=shutil.ignore_patterns("node_modules", ".next", "tests"),
        )
        (build / "node_modules").symlink_to(ROOT / "frontend" / "node_modules")
        web_env = {**env, "NEXT_PUBLIC_API_URL": api_url, "NEXT_TELEMETRY_DISABLED": "1"}
        subprocess.run(
            ["npm", "run", "build"], cwd=build, env=web_env, check=True, stdout=subprocess.DEVNULL
        )
        procs.append(
            subprocess.Popen(
                ["npx", "next", "start", "-p", str(args.web)],
                cwd=build,
                env=web_env,
                stdout=subprocess.DEVNULL,
            )
        )
        wait_http(f"{idp_url}/.well-known/openid-configuration")
        wait_http(f"{api_url}/api/v1/auth/session")
        wait_http(web_url)
        print(f"READY db={name} idp={idp_url} api={api_url} web={web_url}", flush=True)
        signal.pause()
    finally:
        cleanup()


if __name__ == "__main__":
    main()
