# Prompt 2 — Deployment Checklist

Nothing here has been deployed; this is the list to complete before a staging/production rollout.

## Required configuration (names only — keep values in a secret manager)
| Variable | Notes |
|---|---|
| `APP_ENV` | `staging` or `production` (enforces the rules below at startup) |
| `DATABASE_URL` | async PostgreSQL URL |
| `OIDC_ISSUER`, `OIDC_CLIENT_ID` | https issuer with discovery; register `<PUBLIC_API_URL>/api/v1/auth/callback` as redirect URI |
| `OIDC_CLIENT_SECRET` | only for confidential clients |
| `PUBLIC_API_URL`, `WEB_BASE_URL` | https; same registrable domain (cookie is SameSite=Lax) |
| `CORS_ORIGINS` | exact web origin(s), no wildcard |
| `CLAMD_ADDRESS` | mandatory; host:port or `unix:/path` |
| `NEXT_PUBLIC_API_URL` | build-time, the browser-visible API origin |
| `DEV_AUTH_ENABLED` | must be `false` (startup refuses otherwise) |

Startup fails fast if: OIDC missing/not https, dev auth on, `CLAMD_ADDRESS` missing, symmetric JWT algorithms, wildcard CORS.

## Steps
1. `alembic upgrade head` (adds migration 0005) on a backup-protected database.
2. Pre-provision users (email, `identity_provider` NULL — first login links the subject) and roles/memberships; grant `organization.configure` to the intended admin role (operator SQL/seed; no API exists).
3. Run ClamAV (`clamd` + `freshclam` with working signature updates); confirm `clamdscan` of an EICAR file is `FOUND` and set resource limits/`StreamMaxLength` ≥ `MAX_UPLOAD_BYTES`.
4. Put API and web behind TLS; ensure the proxy preserves `Host`/`Origin`; do not trust `X-Dev-User` anywhere.
5. Build the web app with `NEXT_PUBLIC_API_URL`; serve with `next start` (not `next dev`).
6. Smoke test with the browser scripts (`e2e/`) against staging with a test tenant.

## Manual actions required from you
- [ ] Provide/choose an identity provider and register the client; run one real login/logout (**not verified**).
- [ ] Run `make migrate` on your dev DB (then `make seed` is optional).
- [ ] Decide first-admin provisioning process (see step 2).
- [ ] Provision ClamAV in staging and verify signature updates.
- [ ] Decide rate-limiting layer (reverse proxy vs app).
- [ ] Review and merge/push the branch (nothing was pushed).
