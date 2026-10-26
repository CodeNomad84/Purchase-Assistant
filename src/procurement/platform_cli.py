"""Operator CLI for platform administrators.

    python -m procurement.platform_cli grant  user@example.com [--display-name NAME]
    python -m procurement.platform_cli revoke user@example.com
    python -m procurement.platform_cli list

This is the ONLY way to create a platform administrator: there is no API for it and no identity
provider claim confers it. Every change is written to the append-only ``platform_audit_events``.
"""

import argparse
import asyncio
import getpass

from sqlalchemy import select

from procurement.core.config import get_settings
from procurement.db.session import create_engine, create_sessionmaker
from procurement.models import PlatformAdmin, PlatformAuditEvent, User


async def run(args: argparse.Namespace) -> int:
    engine = create_engine(get_settings())
    maker = create_sessionmaker(engine)
    try:
        async with maker() as session:
            if args.command == "list":
                rows = (
                    await session.execute(
                        select(User.email).join(PlatformAdmin, PlatformAdmin.user_id == User.id)
                    )
                ).scalars()
                for email in rows:
                    print(email)
                return 0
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
    raise SystemExit(asyncio.run(run(parser.parse_args())))


if __name__ == "__main__":
    main()
