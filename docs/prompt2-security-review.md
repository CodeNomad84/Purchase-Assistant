# Prompt 2 — Focused Security Review

Scope: authentication, sessions, authorization, upload pipeline, config. Method: code review of the diff, structural tests, adversarial tests, real-browser checks, OSV dependency query.

| Topic | Finding | Status |
|---|---|---|
| Authentication bypass | Every non-public API route must depend on `get_principal` (structural test). Invalid cookie ⇒ 401, never falls back to `X-Dev-User`. Dev header needs `DEV_AUTH_ENABLED`, a loopback client, no OIDC config, and local/test env. | Tested |
| Token validation | Algorithms allow-listed (`none`, HS* rejected; config forbids symmetric); iss/aud/exp/iat/sub/nonce required; `kid` required match; JWKS rotation with throttled refetch; bad signatures, wrong issuer/audience, expired/future tokens all rejected. | Tested (23 cases) |
| Login CSRF / replay | State single-use (atomic delete), 10-min expiry, PKCE S256, nonce. | Tested |
| Open redirect | `return_to` limited to same-site relative paths. | Tested |
| Session management | Opaque 256-bit token, stored hashed; idle + absolute expiry; revocation; new session per login; cookie HttpOnly/SameSite=Lax/`__Host-`+Secure in prod; expired-session housekeeping. | Tested |
| CSRF | Per-session token + Origin allow-list on unsafe methods; token from another session rejected. | Tested |
| CORS | Credentials only with explicit origins; `*`/`null` refused at startup. | Tested |
| Broken access control | Permissions re-read from the DB each request (removed membership/disabled user/suspended org take effect immediately). No grant APIs ⇒ no self-escalation. | Tested |
| Tenant isolation | Org from membership; client org IDs ignored; per-tenant storage dirs and path-prefix check; cross-tenant import read/preview/cancel/confirm → 404. | Tested + browser |
| Secrets | `SecretStr` for DB URL and client secret; no codes/state/tokens in logs; none committed (`.env` ignored). | Tested |
| Unsafe errors | Unhandled errors return a generic 500; auth errors are generic codes; scanner output never reaches clients. | Tested |
| Upload attacks | Allow-listed extensions, signature check, size cap (streamed + middleware), ZIP entry/size/ratio/encryption/path checks, scan before store, hash-named private files, filename never a path, temp cleanup. | Tested |
| SQL injection | SQLAlchemy parameterised queries; no string-built SQL in new code. | Reviewed |
| Audit integrity | Append-only DB triggers (existing tests); new auth/upload events audited. | Tested |
| Security headers | API: nosniff, DENY framing, no-store for `/api/v1`; web: nosniff, frame-ancestors none, referrer policy. | Verified in browser stack |
| Dependencies | certifi fixed; Next-bundled postcss 8.4.31 accepted (build-time). | See report §14 |

## Defects found and fixed during the review
1. Dev auth defaulted on even when an identity provider was configured → now off by default with OIDC and mutually exclusive.
2. CORS list could contain `*` once credentials were enabled → rejected.
3. Files were stored before being scanned → scan now precedes storage.
4. Scanner call was synchronous in the event loop → async adapter with timeouts.
5. ZIP checks lacked encryption/ratio/path tests → added.
6. certifi advisory → upgraded.

## Residual risks (no critical/high defect known in scope)
- **Medium:** no rate limiting (login, callback, upload) and no account lockout.
- **Medium:** live IdP integration unverified (claims such as `email_verified` vary by provider; some return strings — handled for `"true"`).
- **Medium:** production scanner configuration unverified; signature freshness depends on deployment.
- **Low:** web CSP lacks script restrictions; build-time postcss advisories; sessions table growth bounded only by housekeeping at login.
- **Legacy RFQ CLI:** operator-only (tested not reachable from API/UI/jobs), but it creates suppliers from text and accepts any organization ID.
- OIDC discovery/JWKS are cached in-process; multi-worker deployments each fetch independently (acceptable).
