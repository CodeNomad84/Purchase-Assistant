"""Password lifecycle for tenant administrators.

Two mechanisms, both platform-triggered:

* **temporary password** - the operator receives a generated (or chosen) password once, hands it to
  the administrator out of band; it is bcrypt-hashed into the identity provider immediately.
* **reset link** - a single-use, expiring URL. Only the SHA-256 of the token is stored, so a
  database leak does not yield working links, and the plaintext password never travels through the
  operator.

Both write the bcrypt hash to the Dex password table through :class:`PasswordStore`. When no store
is configured (e.g. an identity provider with its own credential reset) the platform reports
``CAPABILITY_DISABLED`` instead of silently doing nothing.
"""

from __future__ import annotations

import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from procurement.api.deps import PlatformActor
from procurement.core.errors import AppError, ErrorCode
from procurement.core.passwords import generate_temporary_password, hash_password
from procurement.models import AuditLog, AuthSession, PasswordResetToken, User
from procurement.services.administration.dex_store import PasswordStore

RESET_PATH = "/reset-password"


def hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ResetTokenState:
    email: str
    expires_at: datetime
    valid: bool
    row: PasswordResetToken | None = None


class PasswordManager:
    def __init__(
        self,
        session: AsyncSession,
        actor: PlatformActor | None = None,
        store: PasswordStore | None = None,
        *,
        web_base_url: str,
        ttl_minutes: int,
    ) -> None:
        self._s = session
        self._a = actor
        self._store = store
        self._web = web_base_url.rstrip("/")
        self._ttl = timedelta(minutes=ttl_minutes)

    @property
    def available(self) -> bool:
        return self._store is not None

    def _require_store(self) -> PasswordStore:
        if self._store is None:
            raise AppError(
                ErrorCode.CAPABILITY_DISABLED,
                "Password management is not configured for this deployment.",
            )
        return self._store

    async def set_initial_password(
        self, *, email: str, display_name: str, password: str | None
    ) -> str:
        """Set (or generate) a password immediately and return the plaintext exactly once."""
        store = self._require_store()
        plain = password or generate_temporary_password()
        await store.upsert_password(email, hash_password(plain), display_name)
        return plain

    async def issue_link(
        self, *, user_id: uuid.UUID, email: str, organization_id: uuid.UUID | None
    ) -> tuple[str, datetime]:
        self._require_store()
        # One live link at a time: earlier unused links for the same account stop working.
        await self._s.execute(
            delete(PasswordResetToken).where(
                PasswordResetToken.user_id == user_id,
                PasswordResetToken.used_at.is_(None),
            )
        )
        raw = secrets.token_urlsafe(32)
        expires_at = datetime.now(UTC) + self._ttl
        self._s.add(
            PasswordResetToken(
                token_hash=hash_token(raw),
                user_id=user_id,
                organization_id=organization_id,
                created_by_user_id=self._a.user_id if self._a else None,
                expires_at=expires_at,
            )
        )
        await self._s.flush()
        return f"{self._web}{RESET_PATH}?token={raw}", expires_at

    async def inspect(self, raw_token: str) -> ResetTokenState:
        """Public, side-effect free: does this link still work, and for whom?"""
        row = (
            await self._s.execute(
                select(PasswordResetToken, User.email)
                .join(User, User.id == PasswordResetToken.user_id)
                .where(PasswordResetToken.token_hash == hash_token(raw_token))
            )
        ).first()
        if row is None:
            return ResetTokenState(email="", expires_at=datetime.now(UTC), valid=False)
        token, email = row
        valid = token.used_at is None and token.expires_at > datetime.now(UTC)
        return ResetTokenState(email=email, expires_at=token.expires_at, valid=valid, row=token)

    async def redeem(self, raw_token: str, new_password: str) -> str:
        """Consume a link and apply the chosen password. Returns the account's e-mail."""
        store = self._require_store()
        row = (
            await self._s.execute(
                select(PasswordResetToken)
                .where(PasswordResetToken.token_hash == hash_token(raw_token))
                .with_for_update()
            )
        ).scalar_one_or_none()
        now = datetime.now(UTC)
        if row is None or row.used_at is not None or row.expires_at <= now:
            raise AppError(
                ErrorCode.AUTH_FAILED, "This password reset link is invalid or has expired."
            )
        user = (
            await self._s.execute(select(User).where(User.id == row.user_id, User.is_active))
        ).scalar_one_or_none()
        if user is None:
            raise AppError(
                ErrorCode.AUTH_FAILED, "This password reset link is invalid or has expired."
            )
        await store.upsert_password(user.email, hash_password(new_password), user.display_name)
        row.used_at = now
        # A reset invalidates every existing browser session for that account.
        await self._s.execute(delete(AuthSession).where(AuthSession.user_id == user.id))
        await self._s.execute(
            delete(PasswordResetToken).where(
                PasswordResetToken.user_id == user.id,
                PasswordResetToken.id != row.id,
            )
        )
        if row.organization_id is not None:
            self._s.add(
                AuditLog(
                    organization_id=row.organization_id,
                    actor_user_id=user.id,
                    action="auth.password.reset",
                    entity_type="user",
                    entity_id=user.id,
                    details={"via": "reset_link"},
                )
            )
        await self._s.flush()
        return user.email
