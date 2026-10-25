"""Application sessions: opaque cookie token (SHA-256 stored), sliding idle + absolute expiry."""

import hashlib
import secrets
import uuid
from datetime import datetime, timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from procurement.core.clock import utcnow
from procurement.core.config import Settings
from procurement.models import AuthLoginAttempt, AuthSession

TOUCH_INTERVAL = timedelta(seconds=60)  # bound write amplification of the sliding idle timeout
MAX_RETURN_TO = 500


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def safe_return_to(value: str | None) -> str:
    """Only same-site relative paths: blocks open redirects (``//evil``, ``/\\evil``, schemes)."""
    if not value or len(value) > MAX_RETURN_TO:
        return "/"
    if not value.startswith("/") or value.startswith(("//", "/\\")):
        return "/"
    if any(ord(c) < 0x20 or c == "\x7f" or c == "\\" for c in value):
        return "/"
    return value


async def create_login_attempt(
    session: AsyncSession,
    settings: Settings,
    *,
    state: str,
    nonce: str,
    verifier: str,
    return_to: str,
) -> None:
    now = utcnow()
    await session.execute(delete(AuthLoginAttempt).where(AuthLoginAttempt.expires_at < now))
    session.add(
        AuthLoginAttempt(
            state_hash=hash_token(state),
            nonce=nonce,
            code_verifier=verifier,
            return_to=return_to,
            expires_at=now + timedelta(seconds=settings.oidc_login_ttl_seconds),
        )
    )


async def consume_login_attempt(session: AsyncSession, state: str) -> AuthLoginAttempt | None:
    """Atomically delete-and-return: a state value can be redeemed once."""
    row = (
        await session.execute(
            delete(AuthLoginAttempt)
            .where(AuthLoginAttempt.state_hash == hash_token(state))
            .returning(AuthLoginAttempt)
        )
    ).scalar_one_or_none()
    if row is None or row.expires_at < utcnow():
        return None
    return row


async def create_session(
    session: AsyncSession, settings: Settings, user_id: uuid.UUID, organization_id: uuid.UUID | None
) -> tuple[str, AuthSession]:
    token = secrets.token_urlsafe(32)
    now = utcnow()
    # housekeeping: forget sessions that ended more than a week ago (keeps the table small)
    await session.execute(
        delete(AuthSession).where(AuthSession.absolute_expires_at < now - timedelta(days=7))
    )
    row = AuthSession(
        token_hash=hash_token(token),
        user_id=user_id,
        organization_id=organization_id,
        csrf_token=secrets.token_urlsafe(32),
        last_seen_at=now,
        idle_expires_at=now + timedelta(minutes=settings.session_idle_minutes),
        absolute_expires_at=now + timedelta(hours=settings.session_absolute_hours),
    )
    session.add(row)
    await session.flush()
    return token, row


async def load_session(
    session: AsyncSession, settings: Settings, token: str, *, now: datetime | None = None
) -> AuthSession | None:
    """Return the live session for a cookie token, extending the idle window; ``None`` if the
    token is unknown, revoked or expired (idle or absolute)."""
    now = now or utcnow()
    row = (
        await session.execute(
            select(AuthSession).where(AuthSession.token_hash == hash_token(token))
        )
    ).scalar_one_or_none()
    if row is None or row.revoked_at is not None:
        return None
    if row.idle_expires_at <= now or row.absolute_expires_at <= now:
        return None
    if now - row.last_seen_at >= TOUCH_INTERVAL:
        idle = min(now + timedelta(minutes=settings.session_idle_minutes), row.absolute_expires_at)
        await session.execute(
            update(AuthSession)
            .where(AuthSession.id == row.id)
            .values(last_seen_at=now, idle_expires_at=idle)
        )
        await session.commit()
    return row


async def revoke_session(session: AsyncSession, session_id: uuid.UUID) -> None:
    await session.execute(
        update(AuthSession)
        .where(AuthSession.id == session_id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=utcnow())
    )


def cookie_name(settings: Settings) -> str:
    # ``__Host-`` pins the cookie to this exact host, Secure, Path=/ and forbids a Domain attribute.
    return "__Host-procurement_session" if settings.secure_cookies else "procurement_session"
