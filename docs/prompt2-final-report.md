# Prompt 2 — Final Report

Branch `feature/prompt2-completion` (from `develop`-line commit `0dcc04f`; **nothing pushed or merged**).

| Commit | Content |
|---|---|
| `3e3b632` | Checkpoint of the previously uncommitted A1 / A2 / A2.1 work (the working tree held it; preserved unchanged) |
| `4f669d8` | A3 — OIDC login, sessions, CSRF, organization selection, dev-auth guard |
| `28e8c77` | A4 — clamd adapter, scan-before-store, upload hardening |
| `944612d` | Security-review fixes, route-auth tests, certifi bump, browser suites |

Status words: **IMPLEMENTED** (code exists) · **TESTED** (automated tests pass) · **VERIFIED END-TO-END** (real browser + real services) · **BLOCKED** · **NOT VERIFIED**.

## 1. Executive summary

| Area | Status |
|---|---|
| A2.1 navigation regression (no refetch on language change, settings never block, client-side routing) | IMPLEMENTED · TESTED (source guard, mutation-checked) · VERIFIED END-TO-END (8/8 browser checks) |
| A3 OIDC authentication (code + PKCE, sessions, CSRF, logout, org selection) | IMPLEMENTED · TESTED (65 tests) · VERIFIED END-TO-END against an **isolated test OIDC provider** (18/18 browser checks) |
| A3 against a **real** identity provider (Keycloak/Entra/Okta/…) | **NOT VERIFIED** — no provider/credentials available |
| A4 ClamAV adapter + upload hardening | IMPLEMENTED · TESTED (43 tests, protocol-compatible fake clamd) · **VERIFIED against a real ClamAV container** (EICAR detected, clean passes, fail-closed while stopped; browser 14/14) |
| Production scanner *configuration* (signature freshness, resources, network policy) | **NOT VERIFIED** — see §13 |
| Dependency audit | Python + npm checked via OSV: 1 fixed (certifi); 1 accepted (build-time postcss inside Next, §12) |

Prompt 2 is **functionally complete** in this repository. It is **not "production-ready"**: live-IdP login, production scanner configuration, rate limiting and a user/role admin path remain (§12–13).

## 2. Files changed (43 files since the checkpoint; highlights)

Backend: `core/config.py`, `core/errors.py`, `api/deps.py`, `api/auth.py` (new), `api/security_headers.py` (new), `api/app.py`, `models/auth.py` (new), `schemas/auth.py` (new), `services/auth/{oidc,sessions}.py` (new), `services/imports/{clamd,files,service}.py`, `migrations/versions/0005_auth_sessions.py` (new).
Frontend: `lib/user.tsx` (rewritten), `lib/api.ts`, `components/AppShell.tsx` (auth gate), `lib/messages*.ts`, `components/ui.tsx`, `next.config.ts`.
Tests/tooling: `tests/integration/{test_auth,test_upload_security,test_security_posture,test_clamd_real}.py`, `tests/support/{oidc_provider,fake_clamd,e2e_stack}.py`, `frontend/tests/refetch-guard.test.mjs`, `e2e/{lib,auth,workflow,navigation}.js`, `.env.example`, `README.md`, `uv.lock`/`pyproject.toml` (+`pyjwt[crypto]`).

## 3. Architectural decisions

- **Backend-for-frontend, no tokens in the browser.** The API runs the OIDC flow; the browser holds only an opaque cookie. Keeps the existing separate-origin layout (web :3000 / API :5000 are same-site on `localhost`; deploy web and API under one registrable domain).
- **PyJWT for JWT/JWKS** (maintained library); a thin in-house relying party for the code flow (≈200 lines), because a full OIDC framework was not needed.
- **Pre-provisioned users only** (no JIT creation) — safest default for B2B tenancy.
- **Dev auth and OIDC are mutually exclusive**; configuring an issuer turns dev auth off.
- **Scan before store.** The scanner runs on the temp file; rejected files are never persisted or parsed.
- **Only new migration: 0005** (two tables). Approved by the Prompt 2 brief.

## 4. Authentication architecture

1. `GET /api/v1/auth/login?return_to=` → creates a single-use login attempt (state hash, nonce, PKCE verifier; 10 min) → 303 to the provider (S256 challenge).
2. `GET /api/v1/auth/callback` → consumes the state atomically (DELETE…RETURNING); exchanges the code (verifier, client secret via Basic auth if configured); validates the id_token: algorithm allow-list (RS256/ES256 default; `none`/HS* impossible — config rejects symmetric algs), key by `kid` from JWKS (one throttled refetch on unknown `kid` = rotation), `iss`, `aud` (+`azp` if multi-audience), `exp`/`iat`/`sub` required, `nonce`, 60 s skew. Any failure → redirect to the web app with a generic `auth_error` (`failed` / `not_authorized`); the real reason is logged (no codes/tokens logged — tested).
3. User resolution: `(identity_provider, external_subject)` match, else claim an existing **unlinked** user by email **only if** `email_verified`; unknown/disabled/no-membership → refused.
4. Session row: SHA-256 of the cookie token, CSRF token, idle (30 min, sliding, write-throttled) + absolute (8 h) expiry, revocation, active organization. Cookie: HttpOnly, SameSite=Lax, Path=/, `Secure` + `__Host-` prefix in staging/production.
5. Every request: cookie → live session → active user → **live memberships/permissions**. An invalid cookie is a 401 and `X-Dev-User` is never consulted. Unsafe methods need `X-CSRF-Token` (constant-time) and, if present, an `Origin` in `CORS_ORIGINS`.
6. Logout: CSRF-protected; revokes the row, clears the cookie, returns the provider `end_session` URL when advertised. Audit rows: `auth.login`, `auth.logout`, `auth.organization.selected`.
7. Frontend: `AuthGate` renders nothing protected until the session is verified; anonymous → automatic redirect to sign-in (or a safe error card when `auth_error` is present); 401 mid-session → "session has ended" state; multi-org users get an organization picker, then a header selector (server-validated).

## 5. Role and permission behaviour

Existing role/permission tables are unchanged. Enforcement is server-side per route (`principal.require(...)`); a structural test fails if any non-public API route lacks the principal dependency. Verified: viewer is read-only (upload → 403, settings read-only), buyer cannot configure, manager can. There is **no API that grants roles/permissions**, so self-escalation is impossible by construction; `organization.configure` is granted only by the seed/operator (§12).

## 6. Organization and tenant isolation

Organization comes only from live membership (+ the user's validated selection); client-supplied IDs/headers are ignored (tested). Tests cover cross-tenant products/imports (read, preview, cancel, confirm), file storage separated per tenant directory plus a tenant-prefix check on stored paths, suspended organizations (denied), removed membership after login (denied), disabled user after login (denied).

## 7. Malware scanning

`ClamdScanner` speaks clamd INSTREAM over TCP or Unix socket with connect and scan timeouts. Outcomes: `clean`; `MALWARE_DETECTED` (422, generic message, sanitised signature only in log/audit); `MALWARE_SCAN_UNAVAILABLE` (503) for refused/timeout/ERROR/garbage/oversized reply — never treated as clean. `CLAMD_ADDRESS` is **required** in staging/production; if configured anywhere, failures reject uploads. Without it (local only) the preview honestly states "not configured". Rejections are audited (`import.upload_rejected`). Added file checks: encrypted ZIP entries, absolute/`..` entry names, compression ratio > 200:1 above 1 MiB, in addition to the existing size/extension/signature/entry-count/expansion limits and content-addressed private storage.

## 8. Migration details

`0005_auth_sessions` creates `auth_sessions` and `auth_login_attempts` (global, user-scoped; documented exception in the tenant-scope test). Reversible (`downgrade` drops both). No existing data touched. **The user's development database must run `make migrate`** (the dev server keeps working with dev auth until then; session endpoints need the tables only once a cookie exists).

## 9. Actual test results (this machine)

| Check | Result |
|---|---|
| `pytest` (real PostgreSQL) | **489 passed, 2 skipped** (the 2 skipped need a real clamd) |
| Real ClamAV tests (`CLAMD_TEST_ADDRESS=127.0.0.1:33100`) | **2 passed** |
| `ruff check .` / `ruff format --check .` | clean / clean |
| `mypy --strict` | clean (96 files) |
| `npm test` | 13 passed |
| `npm run lint` / `npm run typecheck` | clean / clean |
| Production `next build` | succeeded (isolated copy, inside the e2e stack) |
| Browser `e2e/auth.js` | 18/18 |
| Browser `e2e/workflow.js` | 14/14 |
| Browser `e2e/navigation.js` | 8/8 |

Baseline was verified before changes: 374 backend tests passed, ruff/mypy clean.

## 10. Browser verification evidence

Chromium (Playwright, outside the repo) against a disposable stack: temp Postgres DB, test OIDC provider, API, production-built frontend, **real ClamAV 1.x container**. Output saved in the scratchpad (`e2e-final.txt`). Mapped to the brief: login ✔, logout ✔ (old cookie rejected), protected routes ✔ (no data requested before auth), RBAC ✔, org settings ✔, English/LTR default ✔, Persian/RTL switch ✔ (personal and via Iran profile), CSV upload ✔, XLSX upload ✔, preview/validation ✔, duplicate detection ✔, confirm/cancel ✔, catalog search ✔, supplier non-creation ✔ (DB count unchanged), tenant isolation ✔, unauthorized operations ✔, upload rejection on infection ✔ and while scanner stopped ✔. Also: HttpOnly/SameSite cookie, nothing credential-like in web storage, expired session → re-auth.

## 11. Known defects and limitations

- No rate limiting/lockout on login or upload.
- No role/user administration: granting `organization.configure` to a real tenant role needs an operator DB/seed step.
- Email-claim linking trusts the provider's `email_verified`.
- Demo banner text and Persian translations for dashboard/discovery/history still English (pre-existing).
- CSP for the web app is limited to `frame-ancestors`; a nonce-based CSP is future work.
- Browser test scripts require a locally installed Playwright (not a repo dependency).
- The ClamAV container's signature database was the image's bundled one (freshclam was blocked by the CDN in this environment); EICAR detection was verified, freshness is not.

## 12. External configuration required

See `docs/prompt2-deployment-checklist.md`. Variables: `OIDC_ISSUER`, `OIDC_CLIENT_ID`, (`OIDC_CLIENT_SECRET`), `PUBLIC_API_URL`, `WEB_BASE_URL`, `CORS_ORIGINS`, `CLAMD_ADDRESS`, `APP_ENV`, `DATABASE_URL`, `NEXT_PUBLIC_API_URL` (build time).

## 13. Starting the app with the new authentication (local)

```bash
make db && make migrate && make seed            # applies 0005; dev DB only
# A) no identity provider: dev selector (default, DEV_AUTH_ENABLED=true)
make api & make web
# B) OIDC against the bundled TEST provider (never for real use)
.venv/bin/python -m tests.support.oidc_provider --port 5100 --issuer http://localhost:5100 \
  --user maria.keller@demo.example &
OIDC_ISSUER=http://localhost:5100 OIDC_CLIENT_ID=procurement-web OIDC_ALLOW_INSECURE_HTTP=true make api
make web
```
Browser suites: `python -m tests.support.e2e_stack --work /tmp/e2e [--clamd host:port]`, then `PLAYWRIGHT_MODULE=… CHROMIUM=… E2E_DB=<db from READY line> node e2e/auth.js`.

## 14. Dependency audit (OSV, 52 Python + 53 npm production packages)

- certifi 2026.10.18 (compromised emSign roots) → upgraded to 2026.10.23. **Fixed.**
- postcss 8.4.31 nested inside Next 15.5.28 (4 advisories: source-map file read / stringify XSS). Build-time CSS tool processing our own CSS, not attacker input; fix needs a Next upgrade. **Accepted, tracked.** `npm audit` itself could not reach the registry (offline for npm), so OSV was used instead.

## 15. Prompt 3 readiness

See `docs/prompt3-readiness.md`. Short answer: Prompt 3 can start on top of this code; four prerequisites should be scheduled first (live-IdP login test, production clamd configuration, rate limiting, minimal role administration).

## Reference product (Zip)

Live research was **unavailable** (zip.com returned HTTP 403 to automated fetch). Design used general knowledge of intake/approval/audit patterns only; nothing copied.

## Legacy RFQ importer

Still creates suppliers from text. Verified by a structural test that no API, service, seed or frontend code imports it; reachable only via `legacy/cli.py` (operator command). Residual risk: an operator can run it against any organization ID; it bypasses the new review rules by design.
