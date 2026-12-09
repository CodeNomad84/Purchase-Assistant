import uuid
from datetime import datetime

from sqlalchemy import ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from procurement.db.base import Base, created_at_col, uuid_pk


class WebAuthnCredential(Base):
    """A passkey registered by a user. The private key never leaves the authenticator.

    The credential id and COSE public key are stored base64url-encoded; ``sign_count`` is the
    authenticator's monotonic counter (updated after every assertion). ``label`` is a
    user-supplied device name and is never used for authentication.
    """

    __tablename__ = "webauthn_credentials"

    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    credential_id: Mapped[str] = mapped_column(String(512))
    public_key: Mapped[str] = mapped_column(Text)
    sign_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    transports: Mapped[str | None] = mapped_column(String(200))
    label: Mapped[str] = mapped_column(String(100), default="Passkey", server_default="Passkey")
    created_at: Mapped[datetime] = created_at_col()
    last_used_at: Mapped[datetime | None]

    __table_args__ = (UniqueConstraint("credential_id"),)


class WebAuthnChallenge(Base):
    """A single-use registration/authentication challenge, addressed by an opaque id.

    The challenge value itself is never sent to the browser beyond the WebAuthn options it
    belongs to, and is deleted atomically when redeemed. ``user_id`` is NULL for a sign-in
    attempt against an unknown e-mail so that options generation cannot enumerate accounts.
    """

    __tablename__ = "webauthn_challenges"

    id: Mapped[uuid.UUID] = uuid_pk()
    challenge: Mapped[str] = mapped_column(String(128))
    purpose: Mapped[str] = mapped_column(String(20))
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    return_to: Mapped[str] = mapped_column(Text, default="/", server_default="/")
    created_at: Mapped[datetime] = created_at_col()
    expires_at: Mapped[datetime]

    __table_args__ = (
        UniqueConstraint("challenge"),
        Index("ix_webauthn_challenges_expires_at", "expires_at"),
    )



class AuthSession(Base):
    """Server-side application session. Only the SHA-256 of the opaque cookie token is stored.

    No identity-provider tokens are persisted: the id_token is validated at login and discarded.
    ``organization_id`` is the active organization, always re-checked against live membership.
    """

    __tablename__ = "auth_sessions"

    id: Mapped[uuid.UUID] = uuid_pk()
    token_hash: Mapped[str] = mapped_column(String(64))
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE")
    )
    csrf_token: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = created_at_col()
    last_seen_at: Mapped[datetime]
    idle_expires_at: Mapped[datetime]
    absolute_expires_at: Mapped[datetime]
    revoked_at: Mapped[datetime | None]

    __table_args__ = (
        UniqueConstraint("token_hash"),
        Index("ix_auth_sessions_user_id", "user_id"),
    )


class AuthLoginAttempt(Base):
    """One in-flight authorization-code flow (state, nonce, PKCE verifier). Single use."""

    __tablename__ = "auth_login_attempts"

    id: Mapped[uuid.UUID] = uuid_pk()
    state_hash: Mapped[str] = mapped_column(String(64))
    nonce: Mapped[str] = mapped_column(String(64))
    code_verifier: Mapped[str] = mapped_column(String(128))
    return_to: Mapped[str] = mapped_column(Text, default="/")
    created_at: Mapped[datetime] = created_at_col()
    expires_at: Mapped[datetime]

    __table_args__ = (
        UniqueConstraint("state_hash"),
        Index("ix_auth_login_attempts_expires_at", "expires_at"),
    )


class PasswordResetToken(Base):
    """Single-use, expiring password reset link.

    Only the SHA-256 of the random token is stored: a database reader cannot redeem a link. The
    token itself is generated with 256 bits of entropy, which is why a fast hash (not bcrypt) is
    appropriate here; the *password* it eventually sets is bcrypt-hashed in the identity store.
    """

    __tablename__ = "password_reset_tokens"

    id: Mapped[uuid.UUID] = uuid_pk()
    token_hash: Mapped[str] = mapped_column(String(64))
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE")
    )
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = created_at_col()
    expires_at: Mapped[datetime]
    used_at: Mapped[datetime | None]

    __table_args__ = (
        UniqueConstraint("token_hash"),
        Index("ix_password_reset_tokens_user_id", "user_id"),
        Index("ix_password_reset_tokens_expires_at", "expires_at"),
    )
