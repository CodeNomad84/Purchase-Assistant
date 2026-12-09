"""Operator CLI for platform administrators.

    python -m procurement.platform_cli grant  user@example.com [--display-name NAME]
    python -m procurement.platform_cli set-password user@example.com [--generate]
    python -m procurement.platform_cli revoke user@example.com
    python -m procurement.platform_cli list
    python -m procurement.platform_cli sync-roles

This is the ONLY way to create a platform administrator: there is no API for it and no identity
provider claim confers it. Every change is written to the append-only ``platform_audit_events``.

``sync-roles`` is the operator step after a deployment that adds a permission (for example
``confidential.read_all``): it materializes the global permission catalogue and extends every
organization's template roles with what the catalogue now requires. It only ever adds, so it is
safe to re-run.
"""

import argparse
import asyncio
import getpass
import sys

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from procurement.core.config import Settings, get_settings
from procurement.core.passwords import generate_temporary_password, password_issues
from procurement.db.session import create_engine, create_sessionmaker
from procurement.models import Organization, PlatformAdmin, PlatformAuditEvent, User
from procurement.services.administration.catalogue import sync_role_templates
from procurement.services.administration.credentials import PasswordManager
from procurement.services.administration.dex_store import DexPasswordStore


async def _sync_roles(session: AsyncSession) -> int:
    """Extend every organization's template roles with the current permission catalogue."""
    org_ids = list((await session.execute(select(Organization.id))).scalars())
    for org_id in org_ids:
        await sync_role_templates(session, org_id)
    await session.commit()
    print(f"role templates synchronized for {len(org_ids)} organization(s)")
    return 0


async def _set_password(session: AsyncSession, args: argparse.Namespace, settings: Settings) -> int:
    """Create the account if needed and write a bcrypt hash into Dex's local password table.

    This is the bootstrap path for a brand-new production deployment: there is no platform
    administrator yet, so the API reset endpoint cannot be called. Outputting the generated
    password exactly once mirrors the API's "secret once" contract.
    """
    url = settings.dex_password_db_url
    if url is None:
        print(
            "DEX_PASSWORD_DB_URL is not configured: this deployment has no local password store.",
            file=sys.stderr,
        )
        return 2
    email = args.email.strip().lower()
    user = (await session.execute(select(User).where(User.email == email))).scalar_one_or_none()
    if user is None:
        if not args.display_name:
            print("Unknown user: pass --display-name to create it.", file=sys.stderr)
            return 2
        user = User(email=email, display_name=args.display_name)
        session.add(user)
        await session.flush()
    if not user.is_active:
        print("User is disabled.", file=sys.stderr)
        return 2

    if args.generate:
        plain = generate_temporary_password()
    elif args.password_stdin:
        plain = sys.stdin.readline().rstrip("\n")
    else:
        plain = getpass.getpass("New password: ")
        if plain != getpass.getpass("Repeat password: "):
            print("Passwords do not match.", file=sys.stderr)
            return 2
    issues = password_issues(plain)
    if issues:
        print("\n".join(issues), file=sys.stderr)
        return 2

    store = DexPasswordStore(url.get_secret_value())
    try:
        manager = PasswordManager(
            session,
            store=store,
            web_base_url=settings.web_base_url,
            ttl_minutes=settings.password_reset_ttl_minutes,
        )
        await manager.set_initial_password(
            email=user.email, display_name=user.display_name, password=plain
        )
        session.add(
            PlatformAuditEvent(
                action="platform.admin.password_set",
                target_type="user",
                target_id=user.id,
                details={
                    "operator": getpass.getuser(),
                    "channel": "cli",
                    "generated": bool(args.generate),
                },
            )
        )
        await session.commit()
    finally:
        await store.close()

    if args.generate:
        print(plain)
    else:
        print("password updated")
    return 0


async def run(args: argparse.Namespace) -> int:
    settings = get_settings()
    engine = create_engine(settings)
    maker = create_sessionmaker(engine)
    try:
        async with maker() as session:
            if args.command == "set-password":
                return await _set_password(session, args, settings)
            if args.command == "list":
                rows = (
                    await session.execute(
                        select(User.email).join(PlatformAdmin, PlatformAdmin.user_id == User.id)
                    )
                ).scalars()
                for email in rows:
                    print(email)
                return 0
            if args.command == "sync-roles":
                return await _sync_roles(session)
            email = args.email.strip().lower()
            user = (
                await session.execute(select(User).where(User.email == email))
            ).scalar_one_or_none()
            existing = (
                None
                if user is None
                else (
                    await session.execute(
                        select(PlatformAdmin).where(PlatformAdmin.user_id == user.id)
                    )
                ).scalar_one_or_none()
            )
            operator = {"operator": getpass.getuser(), "channel": "cli"}
            if args.command == "grant":
                if user is None:
                    if not args.display_name:
                        print("Unknown user: pass --display-name to create it.")
                        return 2
                    user = User(email=email, display_name=args.display_name)
                    session.add(user)
                    await session.flush()
                if not user.is_active:
                    print("User is disabled.")
                    return 2
                if existing is None:
                    session.add(PlatformAdmin(user_id=user.id))
                    session.add(
                        PlatformAuditEvent(
                            action="platform.admin.granted",
                            target_type="user",
                            target_id=user.id,
                            details=operator,
                        )
                    )
                await session.commit()
                print("granted" if existing is None else "already a platform administrator")
            else:
                if existing is None or user is None:
                    print("not a platform administrator")
                    return 0
                await session.delete(existing)
                session.add(
                    PlatformAuditEvent(
                        action="platform.admin.revoked",
                        target_type="user",
                        target_id=user.id,
                        details=operator,
                    )
                )
                await session.commit()
                print("revoked")
        return 0
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(prog="procurement.platform_cli")
    sub = parser.add_subparsers(dest="command", required=True)
    grant = sub.add_parser("grant")
    grant.add_argument("email")
    grant.add_argument("--display-name")
    revoke = sub.add_parser("revoke")
    revoke.add_argument("email")
    sub.add_parser("list")
    sub.add_parser("sync-roles")
    password = sub.add_parser("set-password")
    password.add_argument("email")
    password.add_argument("--display-name")
    mode = password.add_mutually_exclusive_group()
    mode.add_argument("--generate", action="store_true", help="print a generated password once")
    mode.add_argument("--password-stdin", action="store_true", help="read one line from stdin")
    raise SystemExit(asyncio.run(run(parser.parse_args())))


if __name__ == "__main__":
    main()
