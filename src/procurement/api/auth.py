"""OIDC login (authorization code + PKCE), session, organization selection and logout.

Backend-for-Frontend: the browser holds only an opaque HttpOnly cookie. Identity-provider tokens
are validated server-side and discarded. Browser-navigation endpoints (login/callback) answer with
redirects to the web app carrying a short, non-revealing ``auth_error`` code; the real reason is
logged.
"""

import logging
import uuid
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from procurement.api.deps import SessionDep, get_session_identity, load_memberships
from procurement.core.config import Settings
from procurement.core.errors import AppError, ErrorCode
from procurement.models import AuditLog, PlatformAdmin, User
from procurement.schemas.auth import (
    AuthSessionOut,
    LogoutOut,
    OrganizationChoice,
    PasskeyAuthenticationIn,
    PasskeyAuthenticationOptionsIn,
    PasskeyLoginOut,
    PasskeyOptionsOut,
    PasskeyOut,
    PasskeyRegistrationIn,
    RedeemResetToken,
    ResetRedeemedOut,
    ResetTokenInfoOut,
    SelectOrganization,
    SessionUser,
)
from procurement.services.administration.credentials import PasswordManager
from procurement.services.auth import passkeys
from procurement.services.auth.oidc import AuthFailure, OidcClient, new_secret
from procurement.services.auth.sessions import (
    consume_login_attempt,
    cookie_name,
    create_login_attempt,
    create_session,
    revoke_session,
    safe_return_to,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


def _oidc(request: Request) -> OidcClient:
    client: OidcClient | None = request.app.state.oidc
    if client is None:
        raise AuthFailure("oidc_not_configured")
    return client


def _back(settings: Settings, error: str) -> RedirectResponse:
    return RedirectResponse(
        f"{settings.web_base_url.rstrip('/')}/?auth_error={quote(error)}", status_code=303
    )


def _set_cookie(response: Response, settings: Settings, token: str) -> None:
    response.set_cookie(
        cookie_name(settings),
        token,
        max_age=settings.session_absolute_hours * 3600,
        httponly=True,
        secure=settings.secure_cookies,
        samesite="lax",
        path="/",
    )


def _clear_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        cookie_name(settings),
        httponly=True,
        secure=settings.secure_cookies,
        samesite="lax",
        path="/",
    )


@router.get("/login")
async def login(
    request: Request, session: SessionDep, return_to: Annotated[str | None, Query()] = None
) -> RedirectResponse:
    settings: Settings = request.app.state.settings
    try:
        client = _oidc(request)
        state, nonce, verifier = new_secret(), new_secret(), new_secret(48)
        url = await client.authorization_url(state, nonce, verifier)
    except AuthFailure as exc:
        logger.warning("auth login start failed", extra={"reason": exc.reason})
        return _back(settings, "unavailable")
    await create_login_attempt(
        session,
        settings,
        state=state,
        nonce=nonce,
        verifier=verifier,
        return_to=safe_return_to(return_to),
    )
    await session.commit()
    return RedirectResponse(url, status_code=303)


async def _resolve_user(session: AsyncSession, settings: Settings, claims: dict[str, Any]) -> User:
    """Map a validated identity to a PRE-PROVISIONED user. No just-in-time user creation, and an
    email is only used to claim an existing, not-yet-linked account when the provider asserts it is
    verified."""
    provider, subject = settings.oidc_provider_id, claims["sub"]
    user = (
        await session.execute(
            select(User).where(User.identity_provider == provider, User.external_subject == subject)
        )
    ).scalar_one_or_none()
    if user is None:
        email = claims.get("email")
        verified = claims.get("email_verified")
        if not isinstance(email, str) or verified not in (True, "true"):
            raise AuthFailure("email_not_verified")
        user = (
            await session.execute(
                select(User).where(User.email == email.strip().lower()).with_for_update()
            )
        ).scalar_one_or_none()
        if user is None:
            raise AuthFailure("user_not_provisioned")
        if user.identity_provider is not None:
            raise AuthFailure("email_linked_to_other_identity")
        user.identity_provider, user.external_subject = provider, subject
        await session.flush()
    if not user.is_active:
        raise AuthFailure("user_disabled")
    return user


@router.get("/callback")
async def callback(
    request: Request,
    session: SessionDep,
    code: Annotated[str | None, Query(max_length=2048)] = None,
    state: Annotated[str | None, Query(max_length=256)] = None,
    error: Annotated[str | None, Query(max_length=256)] = None,
) -> RedirectResponse:
    settings: Settings = request.app.state.settings
    try:
        client = _oidc(request)
        if not state:
            raise AuthFailure("state_missing")
        attempt = await consume_login_attempt(session, state)
        await session.commit()  # the state is spent whatever happens next
        if attempt is None:
            raise AuthFailure("state_unknown_or_expired")
        if error or not code:
            raise AuthFailure(f"provider_error:{(error or 'no_code')[:64]}")
        id_token = await client.exchange_code(code, attempt.code_verifier)
        claims = await client.validate_id_token(id_token, attempt.nonce)
        user = await _resolve_user(session, settings, claims)
        members = await load_memberships(session, user.id)
        if not members and not await _is_platform_admin(session, user.id):
            raise AuthFailure("no_membership")
        org_id = next(iter(members)) if len(members) == 1 else None
        token, row = await create_session(session, settings, user.id, org_id)
        if org_id is not None:
            session.add(
                AuditLog(
                    organization_id=org_id,
                    actor_user_id=user.id,
                    action="auth.login",
                    entity_type="auth_session",
                    entity_id=row.id,
                    details={"method": "oidc"},
                )
            )
        await session.commit()
    except AuthFailure as exc:
        await session.rollback()
        logger.warning("auth callback rejected", extra={"reason": exc.reason})
        public = "not_authorized" if exc.reason in _ACCESS_REASONS else "failed"
        return _back(settings, public)
    response = RedirectResponse(
        f"{settings.web_base_url.rstrip('/')}{attempt.return_to}", status_code=303
    )
    _set_cookie(response, settings, token)
    return response


async def _is_platform_admin(session: AsyncSession, user_id: Any) -> bool:
    return (
        await session.execute(select(PlatformAdmin.user_id).where(PlatformAdmin.user_id == user_id))
    ).scalar_one_or_none() is not None


_ACCESS_REASONS = {"user_not_provisioned", "user_disabled", "no_membership", "email_not_verified"}


@router.get("/session", response_model=AuthSessionOut)
async def current_session(request: Request, session: SessionDep) -> AuthSessionOut:
    """Never 401s: an anonymous caller learns how it may sign in; nothing else."""
    settings: Settings = request.app.state.settings
    base: dict[str, Any] = {
        "login_available": request.app.state.oidc is not None,
        "dev_auth_enabled": settings.dev_auth_enabled,
        "passkey_login_available": settings.passkeys_configured,
    }
    try:
        identity = await get_session_identity(request, session, enforce_csrf=False)
    except AppError:
        identity = None
    if identity is None:
        return AuthSessionOut(authenticated=False, auth_mode="none", **base)
    user, auth = identity
    members = await load_memberships(session, user.id)
    choices = sorted(
        (
            OrganizationChoice(id=m.organization_id, name=m.organization_name)
            for m in members.values()
        ),
        key=lambda c: c.name,
    )
    active = None
    if auth.organization_id in members:
        m = members[auth.organization_id]
        active = OrganizationChoice(id=m.organization_id, name=m.organization_name)
    elif auth.organization_id is None and len(choices) == 1:
        active = choices[0]
    return AuthSessionOut(
        authenticated=True,
        auth_mode="session",
        user=SessionUser(email=user.email, display_name=user.display_name),
        is_platform_admin=await _is_platform_admin(session, user.id),
        organization=active,
        organizations=choices,
        needs_organization=active is None and bool(choices),
        csrf_token=auth.csrf_token,
        expires_at=min(auth.idle_expires_at, auth.absolute_expires_at),
        **base,
    )


@router.post("/organization", response_model=AuthSessionOut)
async def select_organization(
    body: SelectOrganization, request: Request, session: SessionDep
) -> AuthSessionOut:
    """Choose the active organization among the caller's own memberships. This is not
    impersonation: the identity is unchanged, and non-memberships are refused."""
    identity = await get_session_identity(request, session)
    if identity is None:
        raise AppError(ErrorCode.UNAUTHENTICATED, "Authentication required")
    user, auth = identity
    members = await load_memberships(session, user.id)
    if body.organization_id not in members:
        raise AppError(ErrorCode.FORBIDDEN, "No access to that organization")
    if auth.organization_id != body.organization_id:
        auth.organization_id = body.organization_id
        session.add(
            AuditLog(
                organization_id=body.organization_id,
                actor_user_id=user.id,
                action="auth.organization.selected",
                entity_type="auth_session",
                entity_id=auth.id,
                details={},
            )
        )
        await session.commit()
    return await current_session(request, session)


@router.get("/password-reset", response_model=ResetTokenInfoOut)
async def inspect_password_reset(
    request: Request,
    session: SessionDep,
    token: Annotated[str, Query(min_length=20, max_length=200)],
) -> ResetTokenInfoOut:
    """Public: lets the reset page show the account and whether the link is still usable."""
    settings: Settings = request.app.state.settings
    manager = PasswordManager(
        session,
        None,
        request.app.state.password_store,
        web_base_url=settings.web_base_url,
        ttl_minutes=settings.password_reset_ttl_minutes,
    )
    state = await manager.inspect(token)
    return ResetTokenInfoOut(
        valid=state.valid,
        email=state.email if state.valid else None,
        expires_at=state.expires_at if state.valid else None,
    )


@router.post("/password-reset", response_model=ResetRedeemedOut)
async def redeem_password_reset(
    body: RedeemResetToken, request: Request, session: SessionDep
) -> ResetRedeemedOut:
    """Public: redeem a single-use link. All other sessions of the account are invalidated."""
    settings: Settings = request.app.state.settings
    manager = PasswordManager(
        session,
        None,
        request.app.state.password_store,
        web_base_url=settings.web_base_url,
        ttl_minutes=settings.password_reset_ttl_minutes,
    )
    email = await manager.redeem(body.token, body.password)
    await session.commit()
    return ResetRedeemedOut(email=email)


@router.post("/passkeys/register/options", response_model=PasskeyOptionsOut)
async def passkey_register_options(
    request: Request, session: SessionDep
) -> PasskeyOptionsOut:
    """Start passkey registration for the signed-in user (CSRF-protected)."""
    identity = await get_session_identity(request, session)
    if identity is None:
        raise AppError(ErrorCode.UNAUTHENTICATED, "Authentication required")
    user, _ = identity
    challenge_id, options = await passkeys.start_registration(
        session, request.app.state.settings, user
    )
    await session.commit()
    return PasskeyOptionsOut(challenge_id=challenge_id, options=options)


@router.post("/passkeys/register", response_model=PasskeyOut)
async def passkey_register(
    body: PasskeyRegistrationIn, request: Request, session: SessionDep
) -> PasskeyOut:
    identity = await get_session_identity(request, session)
    if identity is None:
        raise AppError(ErrorCode.UNAUTHENTICATED, "Authentication required")
    user, auth = identity
    row = await passkeys.finish_registration(
        session,
        request.app.state.settings,
        user,
        challenge_id=body.challenge_id,
        credential=body.credential,
        label=body.label,
    )
    if auth.organization_id is not None:
        session.add(
            AuditLog(
                organization_id=auth.organization_id,
                actor_user_id=user.id,
                action="auth.passkey.registered",
                entity_type="webauthn_credential",
                entity_id=row.id,
                details={"label": row.label},
            )
        )
    await session.commit()
    return PasskeyOut(**passkeys.serialize(row))


@router.get("/passkeys", response_model=list[PasskeyOut])
async def passkey_list(request: Request, session: SessionDep) -> list[PasskeyOut]:
    identity = await get_session_identity(request, session)
    if identity is None:
        raise AppError(ErrorCode.UNAUTHENTICATED, "Authentication required")
    user, _ = identity
    rows = await passkeys.list_credentials(session, user.id)
    return [PasskeyOut(**passkeys.serialize(row)) for row in rows]


@router.delete("/passkeys/{credential_id}", status_code=204)
async def passkey_delete(
    credential_id: uuid.UUID, request: Request, session: SessionDep
) -> Response:
    """Remove one of the caller's own passkeys. Other users' ids are indistinguishable from
    missing ones."""
    identity = await get_session_identity(request, session)
    if identity is None:
        raise AppError(ErrorCode.UNAUTHENTICATED, "Authentication required")
    user, auth = identity
    removed = await passkeys.delete_credential(session, user.id, credential_id)
    if not removed:
        raise AppError(ErrorCode.NOT_FOUND, "Passkey not found")
    if auth.organization_id is not None:
        session.add(
            AuditLog(
                organization_id=auth.organization_id,
                actor_user_id=user.id,
                action="auth.passkey.removed",
                entity_type="webauthn_credential",
                entity_id=credential_id,
                details={},
            )
        )
    await session.commit()
    return Response(status_code=204)


@router.post("/passkeys/authenticate/options", response_model=PasskeyOptionsOut)
async def passkey_authentication_options(
    body: PasskeyAuthenticationOptionsIn, request: Request, session: SessionDep
) -> PasskeyOptionsOut:
    """Public: options for signing in with a passkey. Unknown e-mails get the same response
    shape as known ones, so this cannot be used to enumerate accounts."""
    challenge_id, options = await passkeys.start_authentication(
        session,
        request.app.state.settings,
        email=body.email,
        return_to=body.return_to,
    )
    await session.commit()
    return PasskeyOptionsOut(challenge_id=challenge_id, options=options)


@router.post("/passkeys/authenticate", response_model=PasskeyLoginOut)
async def passkey_authenticate(
    body: PasskeyAuthenticationIn,
    request: Request,
    response: Response,
    session: SessionDep,
) -> PasskeyLoginOut:
    settings: Settings = request.app.state.settings
    user, return_to = await passkeys.finish_authentication(
        session,
        settings,
        challenge_id=body.challenge_id,
        credential=body.credential,
    )
    members = await load_memberships(session, user.id)
    if not members and not await _is_platform_admin(session, user.id):
        await session.rollback()
        logger.warning("passkey login rejected", extra={"reason": "no_membership"})
        raise AppError(ErrorCode.PASSKEY_FAILED, "Passkey verification failed")
    org_id = next(iter(members)) if len(members) == 1 else None
    token, row = await create_session(session, settings, user.id, org_id)
    if org_id is not None:
        session.add(
            AuditLog(
                organization_id=org_id,
                actor_user_id=user.id,
                action="auth.login",
                entity_type="auth_session",
                entity_id=row.id,
                details={"method": "passkey"},
            )
        )
    await session.commit()
    _set_cookie(response, settings, token)
    return PasskeyLoginOut(return_to=return_to)


@router.post("/logout", response_model=LogoutOut)
async def logout(request: Request, response: Response, session: SessionDep) -> LogoutOut:
    settings: Settings = request.app.state.settings
    identity = None
    try:
        identity = await get_session_identity(request, session)
    except AppError as exc:
        if exc.code == ErrorCode.CSRF_FAILED:
            raise
    if identity is not None:
        user, auth = identity
        await revoke_session(session, auth.id)
        if auth.organization_id is not None:
            session.add(
                AuditLog(
                    organization_id=auth.organization_id,
                    actor_user_id=user.id,
                    action="auth.logout",
                    entity_type="auth_session",
                    entity_id=auth.id,
                    details={},
                )
            )
        await session.commit()
    _clear_cookie(response, settings)
    client: OidcClient | None = request.app.state.oidc
    return LogoutOut(end_session_url=await client.end_session_url() if client else None)
