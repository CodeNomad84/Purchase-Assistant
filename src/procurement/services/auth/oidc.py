"""Provider-independent OpenID Connect relying party: discovery, PKCE code exchange, and strict
id_token validation against the provider's JWKS.

Fail-closed: any problem raises :class:`AuthFailure`; callers must never fall back to trusting the
token. Only asymmetric algorithms from an explicit allow-list are accepted (never ``none``/HS*).
"""

import base64
import hashlib
import logging
import secrets
import time
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt

from procurement.core.config import Settings

logger = logging.getLogger(__name__)

DISCOVERY_TTL_SECONDS = 3600
JWKS_TTL_SECONDS = 3600
JWKS_MIN_REFRESH_SECONDS = 10  # a token naming an unknown kid triggers at most one refetch / 10 s


class AuthFailure(Exception):
    """Authentication failed. ``reason`` is for server logs only, never shown to the client."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def new_secret(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


class OidcClient:
    def __init__(self, settings: Settings, http: httpx.AsyncClient | None = None) -> None:
        if not settings.oidc_configured:
            raise AuthFailure("oidc_not_configured")
        self._s = settings
        self._issuer = (settings.oidc_issuer or "").rstrip("/")
        self._client_id = settings.oidc_client_id or ""
        self._http = http or httpx.AsyncClient(
            timeout=settings.oidc_http_timeout_seconds, follow_redirects=False
        )
        self._discovery: dict[str, Any] | None = None
        self._discovery_at = 0.0
        self._jwks: dict[str, Any] | None = None
        self._jwks_at = 0.0
        self.redirect_uri = f"{settings.public_api_url.rstrip('/')}/api/v1/auth/callback"

    # --- HTTP helpers -----------------------------------------------------------------------
    def _check_url(self, url: str) -> None:
        if url.startswith("https://") or (
            self._s.oidc_allow_insecure_http and url.startswith("http://")
        ):
            return
        raise AuthFailure("insecure_endpoint")

    async def _get_json(self, url: str) -> dict[str, Any]:
        self._check_url(url)
        try:
            response = await self._http.get(url)
            response.raise_for_status()
            body = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise AuthFailure(f"fetch_failed:{type(exc).__name__}") from exc
        if not isinstance(body, dict):
            raise AuthFailure("fetch_not_object")
        return body

    # --- discovery / JWKS -------------------------------------------------------------------
    async def discovery(self) -> dict[str, Any]:
        now = time.monotonic()
        if self._discovery is None or now - self._discovery_at > DISCOVERY_TTL_SECONDS:
            doc = await self._get_json(f"{self._issuer}/.well-known/openid-configuration")
            if str(doc.get("issuer", "")).rstrip("/") != self._issuer:
                raise AuthFailure("discovery_issuer_mismatch")
            for key in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
                if not isinstance(doc.get(key), str):
                    raise AuthFailure(f"discovery_missing:{key}")
                self._check_url(doc[key])
            self._discovery, self._discovery_at = doc, now
        return self._discovery

    async def _jwks_keys(self, *, force: bool) -> list[dict[str, Any]]:
        now = time.monotonic()
        stale = self._jwks is None or now - self._jwks_at > JWKS_TTL_SECONDS
        throttled = now - self._jwks_at < self._s.oidc_jwks_min_refresh_seconds
        if stale or (force and not throttled):
            doc = await self.discovery()
            jwks = await self._get_json(doc["jwks_uri"])
            if not isinstance(jwks.get("keys"), list):
                raise AuthFailure("jwks_malformed")
            self._jwks, self._jwks_at = jwks, now
        assert self._jwks is not None
        return [k for k in self._jwks["keys"] if isinstance(k, dict)]

    async def _signing_key(self, kid: str | None, alg: str) -> Any:
        for force in (False, True):  # second pass handles key rotation
            keys = await self._jwks_keys(force=force)
            matches = [
                k
                for k in keys
                if (kid is None or k.get("kid") == kid) and k.get("use", "sig") == "sig"
            ]
            if kid is None and len(matches) != 1:
                matches = []  # without a kid the key must be unambiguous
            for jwk in matches:
                try:
                    return jwt.PyJWK(jwk, algorithm=alg).key
                except jwt.PyJWTError:
                    continue
        raise AuthFailure("unknown_signing_key")

    # --- flow -------------------------------------------------------------------------------
    async def authorization_url(self, state: str, nonce: str, verifier: str) -> str:
        doc = await self.discovery()
        query = urlencode(
            {
                "response_type": "code",
                "client_id": self._client_id,
                "redirect_uri": self.redirect_uri,
                "scope": self._s.oidc_scopes,
                "state": state,
                "nonce": nonce,
                "code_challenge": pkce_challenge(verifier),
                "code_challenge_method": "S256",
            }
        )
        sep = "&" if "?" in doc["authorization_endpoint"] else "?"
        return f"{doc['authorization_endpoint']}{sep}{query}"

    async def exchange_code(self, code: str, verifier: str) -> str:
        doc = await self.discovery()
        data = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self.redirect_uri,
            "code_verifier": verifier,
        }
        secret = self._s.oidc_client_secret
        auth = (
            httpx.BasicAuth(self._client_id, secret.get_secret_value())
            if secret is not None
            else None
        )
        if auth is None:
            data["client_id"] = self._client_id
        try:
            if auth is None:
                response = await self._http.post(doc["token_endpoint"], data=data)
            else:
                response = await self._http.post(doc["token_endpoint"], data=data, auth=auth)
            body = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise AuthFailure(f"token_request_failed:{type(exc).__name__}") from exc
        if response.status_code != 200 or not isinstance(body, dict):
            raise AuthFailure(f"token_endpoint_status:{response.status_code}")
        token = body.get("id_token")
        if not isinstance(token, str) or not token:
            raise AuthFailure("id_token_missing")
        return token

    async def validate_id_token(self, token: str, nonce: str) -> dict[str, Any]:
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise AuthFailure("token_malformed") from exc
        alg = header.get("alg")
        if not isinstance(alg, str) or alg not in self._s.oidc_allowed_algorithms:
            raise AuthFailure(f"algorithm_not_allowed:{alg}")
        kid = header.get("kid")
        key = await self._signing_key(kid if isinstance(kid, str) else None, alg)
        try:
            claims: dict[str, Any] = jwt.decode(
                token,
                key,
                algorithms=[alg],
                audience=self._client_id,
                issuer=self._issuer,
                leeway=self._s.oidc_clock_skew_seconds,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except jwt.PyJWTError as exc:
            raise AuthFailure(f"token_invalid:{type(exc).__name__}") from exc
        aud = claims.get("aud")
        if isinstance(aud, list) and len(aud) > 1 and claims.get("azp") != self._client_id:
            raise AuthFailure("azp_mismatch")
        if not secrets.compare_digest(str(claims.get("nonce", "")), nonce):
            raise AuthFailure("nonce_mismatch")
        if not isinstance(claims["sub"], str) or not claims["sub"] or len(claims["sub"]) > 255:
            raise AuthFailure("sub_invalid")
        return claims

    async def end_session_url(self) -> str | None:
        try:
            doc = await self.discovery()
        except AuthFailure:
            return None
        endpoint = doc.get("end_session_endpoint")
        if not isinstance(endpoint, str):
            return None
        try:
            self._check_url(endpoint)
        except AuthFailure:
            return None
        query = urlencode(
            {
                "client_id": self._client_id,
                "post_logout_redirect_uri": self._s.web_base_url.rstrip("/") + "/",
            }
        )
        return f"{endpoint}{'&' if '?' in endpoint else '?'}{query}"
