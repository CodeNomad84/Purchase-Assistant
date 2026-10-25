"""A deterministic, isolated OpenID Connect provider for TESTS ONLY.

It implements just enough of the protocol (discovery, JWKS, authorization code + PKCE, token,
end-session) to exercise the relying-party code against real signatures, and exposes knobs to
produce every kind of bad token. It is NOT an identity provider: do not deploy it.

Run standalone for browser tests:

    python -m tests.support.oidc_provider --port 5100 --issuer http://localhost:5100 \\
        --client-id procurement-web --redirect-uri http://localhost:5000/api/v1/auth/callback \\
        --user maria.keller@demo.example
"""

import argparse
import base64
import hashlib
import html
import json
import secrets
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route


@dataclass
class SigningKey:
    kid: str
    private_pem: bytes
    public_jwk: dict[str, Any]


def make_key(kid: str) -> SigningKey:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    jwk = json.loads(RSAAlgorithm.to_jwk(key.public_key()))
    jwk.update({"kid": kid, "use": "sig", "alg": "RS256"})
    return SigningKey(kid=kid, private_pem=pem, public_jwk=jwk)


@dataclass
class TestUser:
    __test__ = False
    sub: str
    email: str
    email_verified: bool = True
    name: str = ""


@dataclass
class OidcTestProvider:
    __test__ = False
    issuer: str = "http://idp.test"
    client_id: str = "procurement-web"
    client_secret: str | None = None
    redirect_uri: str = "http://localhost:5000/api/v1/auth/callback"
    users: dict[str, TestUser] = field(default_factory=dict)
    keys: list[SigningKey] = field(default_factory=list)
    codes: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Knobs for negative tests; applied to the next token(s) issued.
    claim_overrides: dict[str, Any] = field(default_factory=dict)
    drop_claims: set[str] = field(default_factory=set)
    signing_alg: str = "RS256"
    sign_with: SigningKey | None = None
    publish_keys: bool = True
    token_status: int = 200
    jwks_requests: int = 0

    def __post_init__(self) -> None:
        if not self.keys:
            self.keys = [make_key("key-1")]

    # --- tokens -----------------------------------------------------------------------------
    def add_user(self, sub: str, email: str, *, verified: bool = True) -> TestUser:
        user = TestUser(sub=sub, email=email, email_verified=verified, name=email.split("@")[0])
        self.users[sub] = user
        return user

    def rotate(self) -> SigningKey:
        """New signing key; the old one is withdrawn from the JWKS (a real rotation)."""
        new = make_key(f"key-{len(self.keys) + 1}")
        self.keys = [new]
        return new

    def id_token(self, user: TestUser, nonce: str, **extra: Any) -> str:
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": self.issuer,
            "aud": self.client_id,
            "sub": user.sub,
            "email": user.email,
            "email_verified": user.email_verified,
            "name": user.name,
            "iat": now,
            "exp": now + 300,
            "nonce": nonce,
        }
        claims.update(self.claim_overrides)
        claims.update(extra)
        for name in self.drop_claims:
            claims.pop(name, None)
        key = self.sign_with or self.keys[-1]
        if self.signing_alg == "none":
            return jwt.encode(claims, key=None, algorithm="none", headers={"kid": key.kid})
        if self.signing_alg.startswith("HS"):
            secret = base64.b64encode(b"x" * 40).decode()
            return jwt.encode(claims, secret, algorithm=self.signing_alg, headers={"kid": key.kid})
        return jwt.encode(
            claims, key.private_pem, algorithm=self.signing_alg, headers={"kid": key.kid}
        )

    # --- authorization ----------------------------------------------------------------------
    def approve(self, authorize_url: str, sub: str) -> str:
        """Simulate the user signing in: returns the callback URL (``redirect_uri?code&state``)."""
        query = {k: v[0] for k, v in parse_qs(urlparse(authorize_url).query).items()}
        assert query["client_id"] == self.client_id
        assert query["redirect_uri"] == self.redirect_uri
        assert query["response_type"] == "code" and query["code_challenge_method"] == "S256"
        code = secrets.token_urlsafe(16)
        self.codes[code] = {
            "sub": sub,
            "nonce": query["nonce"],
            "challenge": query["code_challenge"],
            "redirect_uri": query["redirect_uri"],
        }
        return f"{self.redirect_uri}?{urlencode({'code': code, 'state': query['state']})}"

    # --- ASGI app ---------------------------------------------------------------------------
    def app(self) -> Starlette:
        provider = self

        async def discovery(_: Request) -> JSONResponse:
            return JSONResponse(
                {
                    "issuer": provider.issuer,
                    "authorization_endpoint": f"{provider.issuer}/authorize",
                    "token_endpoint": f"{provider.issuer}/token",
                    "jwks_uri": f"{provider.issuer}/jwks",
                    "end_session_endpoint": f"{provider.issuer}/logout",
                    "id_token_signing_alg_values_supported": ["RS256"],
                    "code_challenge_methods_supported": ["S256"],
                }
            )

        async def jwks(_: Request) -> JSONResponse:
            provider.jwks_requests += 1
            keys = [k.public_jwk for k in provider.keys] if provider.publish_keys else []
            return JSONResponse({"keys": keys})

        async def authorize(request: Request) -> Response:
            """Browser login page: pick a user (test provider; no passwords by design)."""
            url = str(request.url)
            if request.method == "POST":
                form = await request.form()
                sub = str(form["sub"])
                if sub not in provider.users:
                    return Response("unknown user", status_code=400)
                return RedirectResponse(provider.approve(str(form["authorize_url"]), sub), 303)
            options = "".join(
                f'<option value="{html.escape(u.sub)}">{html.escape(u.email)}</option>'
                for u in provider.users.values()
            )
            return HTMLResponse(
                "<!doctype html><title>Test identity provider</title>"
                "<h1>Test identity provider</h1>"
                f'<form method="post" action="/authorize"><input type="hidden" '
                f'name="authorize_url" value="{html.escape(url)}">'
                f'<select name="sub" id="sub">{options}</select>'
                '<button type="submit">Sign in</button></form>'
            )

        async def token(request: Request) -> JSONResponse:
            if provider.token_status != 200:
                return JSONResponse({"error": "server_error"}, status_code=provider.token_status)
            form = await request.form()
            record = provider.codes.pop(str(form.get("code", "")), None)  # single use
            if record is None or form.get("grant_type") != "authorization_code":
                return JSONResponse({"error": "invalid_grant"}, status_code=400)
            verifier = str(form.get("code_verifier", ""))
            digest = hashlib.sha256(verifier.encode()).digest()
            challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
            if (
                challenge != record["challenge"]
                or form.get("redirect_uri") != record["redirect_uri"]
            ):
                return JSONResponse({"error": "invalid_grant"}, status_code=400)
            if provider.client_secret is not None:
                expected = base64.b64encode(
                    f"{provider.client_id}:{provider.client_secret}".encode()
                ).decode()
                if request.headers.get("authorization") != f"Basic {expected}":
                    return JSONResponse({"error": "invalid_client"}, status_code=401)
            user = provider.users[record["sub"]]
            return JSONResponse(
                {
                    "token_type": "Bearer",
                    "access_token": secrets.token_urlsafe(8),
                    "id_token": provider.id_token(user, record["nonce"]),
                }
            )

        async def logout(request: Request) -> Response:
            target = request.query_params.get("post_logout_redirect_uri")
            return RedirectResponse(target, 303) if target else Response("signed out")

        return Starlette(
            routes=[
                Route("/.well-known/openid-configuration", discovery),
                Route("/jwks", jwks),
                Route("/authorize", authorize, methods=["GET", "POST"]),
                Route("/token", token, methods=["POST"]),
                Route("/logout", logout),
            ]
        )


def main() -> None:  # pragma: no cover - manual / browser-test entry point
    import uvicorn

    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=5100)
    parser.add_argument("--issuer", default="http://localhost:5100")
    parser.add_argument("--client-id", default="procurement-web")
    parser.add_argument("--redirect-uri", default="http://localhost:5000/api/v1/auth/callback")
    parser.add_argument("--user", action="append", default=[], help="email (sub derived)")
    args = parser.parse_args()
    provider = OidcTestProvider(
        issuer=args.issuer, client_id=args.client_id, redirect_uri=args.redirect_uri
    )
    for email in args.user:
        provider.add_user(f"sub-{email}", email)
    uvicorn.run(provider.app(), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
