"""WebAuthn passkeys: registration, assertion, and credential management.

The RP never sees a private key. Registration verifies the attestation and stores only the
credential id and COSE public key; authentication verifies the assertion signature and the
authenticator's signature counter. Challenges are single-use database rows that are deleted
atomically when redeemed, and every failure returns the same generic message so an attacker
cannot tell an unknown account from a bad signature.
"""

import base64
import json
import logging
import uuid
from datetime import timedelta
from typing import Any, cast

from sqlalchemy import CursorResult, delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers.exceptions import (
    InvalidAuthenticationResponse,
    InvalidRegistrationResponse,
)
from webauthn.helpers.structs import (
    AttestationConveyancePreference,
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from procurement.core.clock import utcnow
from procurement.core.config import Settings
from procurement.core.errors import AppError, ErrorCode
from procurement.models import User, WebAuthnChallenge, WebAuthnCredential
from procurement.services.auth.sessions import safe_return_to

logger = logging.getLogger(__name__)

MAX_PASSKEYS_PER_USER = 10
REGISTRATION = "registration"
AUTHENTICATION = "authentication"
_GENERIC_FAILURE = "Passkey verification failed"


def _b64e(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _b64d(value: str) -> bytes:
    padded = value + "=" * (-len(value) % 4)
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise AppError(ErrorCode.PASSKEY_FAILED, _GENERIC_FAILURE) from exc


def _require_configured(settings: Settings) -> tuple[str, list[str]]:
    rp_id = settings.passkey_rp_id
    if not settings.passkeys_configured or rp_id is None:
        raise AppError(
            ErrorCode.PASSKEY_UNAVAILABLE,
            "Passkeys are not configured. HTTPS is required outside local development.",
        )
    return rp_id, settings.passkey_origins


def _options_dict(options: Any) -> dict[str, Any]:
    parsed: dict[str, Any] = json.loads(options_to_json(options))
    return parsed


async def _new_challenge(
    session: AsyncSession,
    settings: Settings,
    *,
    purpose: str,
    user_id: uuid.UUID | None,
    return_to: str,
    challenge: bytes,
) -> uuid.UUID:
    now = utcnow()
    await session.execute(delete(WebAuthnChallenge).where(WebAuthnChallenge.expires_at < now))
    row = WebAuthnChallenge(
        challenge=_b64e(challenge),
        purpose=purpose,
        user_id=user_id,
        return_to=return_to,
        expires_at=now + timedelta(seconds=settings.passkey_challenge_ttl_seconds),
    )
    session.add(row)
    await session.flush()
    return row.id


async def _consume(
    session: AsyncSession, challenge_id: uuid.UUID, purpose: str
) -> tuple[bytes, uuid.UUID | None, str] | None:
    """Delete-and-return so a challenge can never be redeemed twice."""
    row = (
        await session.execute(
            delete(WebAuthnChallenge)
            .where(
                WebAuthnChallenge.id == challenge_id,
                WebAuthnChallenge.purpose == purpose,
            )
            .returning(
                WebAuthnChallenge.challenge,
                WebAuthnChallenge.expires_at,
                WebAuthnChallenge.user_id,
                WebAuthnChallenge.return_to,
            )
        )
    ).first()
    if row is None or row.expires_at <= utcnow():
        return None
    return _b64d(row.challenge), row.user_id, row.return_to


async def start_registration(
    session: AsyncSession, settings: Settings, user: User
) -> tuple[uuid.UUID, dict[str, Any]]:
    rp_id, _ = _require_configured(settings)
    credentials = (
        await session.execute(
            select(WebAuthnCredential).where(WebAuthnCredential.user_id == user.id)
        )
    ).scalars()
    existing = list(credentials)
    if len(existing) >= MAX_PASSKEYS_PER_USER:
        raise AppError(
            ErrorCode.PASSKEY_CONFLICT,
            f"At most {MAX_PASSKEYS_PER_USER} passkeys can be registered per account.",
        )
    options = generate_registration_options(
        rp_id=rp_id,
        rp_name=settings.webauthn_rp_name,
        user_id=user.id.bytes,
        user_name=user.email,
        user_display_name=user.display_name,
        timeout=settings.passkey_challenge_ttl_seconds * 1000,
        attestation=AttestationConveyancePreference.NONE,
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
        exclude_credentials=[
            PublicKeyCredentialDescriptor(id=_b64d(row.credential_id)) for row in existing
        ],
    )
    challenge_id = await _new_challenge(
        session,
        settings,
        purpose=REGISTRATION,
        user_id=user.id,
        return_to="/",
        challenge=options.challenge,
    )
    return challenge_id, _options_dict(options)


async def finish_registration(
    session: AsyncSession,
    settings: Settings,
    user: User,
    *,
    challenge_id: uuid.UUID,
    credential: dict[str, Any],
    label: str,
) -> WebAuthnCredential:
    rp_id, origins = _require_configured(settings)
    consumed = await _consume(session, challenge_id, REGISTRATION)
    if consumed is None or consumed[1] != user.id:
        raise AppError(ErrorCode.PASSKEY_FAILED, _GENERIC_FAILURE)
    try:
        verified = verify_registration_response(
            credential=credential,
            expected_challenge=consumed[0],
            expected_rp_id=rp_id,
            expected_origin=origins,
            require_user_verification=True,
        )
    except (InvalidRegistrationResponse, ValueError, KeyError, TypeError) as exc:
        logger.info("passkey registration rejected", extra={"reason": type(exc).__name__})
        raise AppError(ErrorCode.PASSKEY_FAILED, _GENERIC_FAILURE) from exc
    credential_id = _b64e(verified.credential_id)
    duplicate = (
        await session.execute(
            select(WebAuthnCredential.id).where(WebAuthnCredential.credential_id == credential_id)
        )
    ).scalar_one_or_none()
    if duplicate is not None:
        raise AppError(ErrorCode.PASSKEY_CONFLICT, "This passkey is already registered")
    response = credential.get("response")
    transports = response.get("transports") if isinstance(response, dict) else None
    clean = (
        ",".join(str(t)[:20] for t in transports if isinstance(t, str))[:200]
        if isinstance(transports, list)
        else ""
    )
    row = WebAuthnCredential(
        user_id=user.id,
        credential_id=credential_id,
        public_key=_b64e(verified.credential_public_key),
        sign_count=verified.sign_count,
        transports=clean or None,
        label=label,
    )
    session.add(row)
    await session.flush()
    return row


async def start_authentication(
    session: AsyncSession,
    settings: Settings,
    *,
    email: str | None,
    return_to: str | None,
) -> tuple[uuid.UUID, dict[str, Any]]:
    """Options for a passkey assertion. Unknown accounts get the same shape as known ones."""
    rp_id, _ = _require_configured(settings)
    user_id: uuid.UUID | None = None
    descriptors: list[PublicKeyCredentialDescriptor] = []
    if email:
        user = (
            await session.execute(select(User).where(User.email == email, User.is_active))
        ).scalar_one_or_none()
        if user is not None:
            user_id = user.id
            rows = (
                await session.execute(
                    select(WebAuthnCredential).where(WebAuthnCredential.user_id == user.id)
                )
            ).scalars()
            descriptors = [
                PublicKeyCredentialDescriptor(id=_b64d(row.credential_id)) for row in rows
            ]
    options = generate_authentication_options(
        rp_id=rp_id,
        timeout=settings.passkey_challenge_ttl_seconds * 1000,
        allow_credentials=descriptors or None,
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    challenge_id = await _new_challenge(
        session,
        settings,
        purpose=AUTHENTICATION,
        user_id=user_id,
        return_to=safe_return_to(return_to),
        challenge=options.challenge,
    )
    return challenge_id, _options_dict(options)


async def finish_authentication(
    session: AsyncSession,
    settings: Settings,
    *,
    challenge_id: uuid.UUID,
    credential: dict[str, Any],
) -> tuple[User, str]:
    rp_id, origins = _require_configured(settings)
    consumed = await _consume(session, challenge_id, AUTHENTICATION)
    if consumed is None:
        raise AppError(ErrorCode.PASSKEY_FAILED, _GENERIC_FAILURE)
    expected_challenge, challenge_user_id, return_to = consumed
    credential_id = credential.get("id")
    if not isinstance(credential_id, str):
        raise AppError(ErrorCode.PASSKEY_FAILED, _GENERIC_FAILURE)
    stored = (
        await session.execute(
            select(WebAuthnCredential).where(WebAuthnCredential.credential_id == credential_id)
        )
    ).scalar_one_or_none()
    if stored is None or (challenge_user_id is not None and stored.user_id != challenge_user_id):
        raise AppError(ErrorCode.PASSKEY_FAILED, _GENERIC_FAILURE)
    try:
        verified = verify_authentication_response(
            credential=credential,
            expected_challenge=expected_challenge,
            expected_rp_id=rp_id,
            expected_origin=origins,
            credential_public_key=_b64d(stored.public_key),
            credential_current_sign_count=stored.sign_count,
            require_user_verification=True,
        )
    except (InvalidAuthenticationResponse, ValueError, KeyError, TypeError) as exc:
        logger.info("passkey assertion rejected", extra={"reason": type(exc).__name__})
        raise AppError(ErrorCode.PASSKEY_FAILED, _GENERIC_FAILURE) from exc
    user = (
        await session.execute(select(User).where(User.id == stored.user_id, User.is_active))
    ).scalar_one_or_none()
    if user is None:
        raise AppError(ErrorCode.PASSKEY_FAILED, _GENERIC_FAILURE)
    await session.execute(
        update(WebAuthnCredential)
        .where(WebAuthnCredential.id == stored.id)
        .values(sign_count=verified.new_sign_count, last_used_at=utcnow())
    )
    return user, return_to


async def list_credentials(
    session: AsyncSession, user_id: uuid.UUID
) -> list[WebAuthnCredential]:
    rows = (
        await session.execute(
            select(WebAuthnCredential)
            .where(WebAuthnCredential.user_id == user_id)
            .order_by(WebAuthnCredential.created_at.desc())
        )
    ).scalars()
    return list(rows)


async def delete_credential(
    session: AsyncSession, user_id: uuid.UUID, credential_pk: uuid.UUID
) -> bool:
    result = await session.execute(
        delete(WebAuthnCredential).where(
            WebAuthnCredential.id == credential_pk, WebAuthnCredential.user_id == user_id
        )
    )
    return bool(cast(CursorResult[Any], result).rowcount)


def serialize(row: WebAuthnCredential) -> dict[str, Any]:
    return {
        "id": row.id,
        "label": row.label,
        "created_at": row.created_at,
        "last_used_at": row.last_used_at,
        "transports": [t for t in (row.transports or "").split(",") if t],
    }
