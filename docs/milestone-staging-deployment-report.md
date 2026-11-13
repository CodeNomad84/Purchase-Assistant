# Milestone report — staging / demo deployment on one VPS

Branch `feature/rfq-lifecycle`. **Nothing pushed or deployed.** No real hostname, DNS record,
certificate or browser session was used.
Status words: IMPLEMENTED · TESTED (automated, real PostgreSQL) · CONFIG-VALIDATED (Compose, Caddy,
Dex renderer, both images) · **NOT VERIFIED** (live DNS/ACME, browser OIDC login, full stack boot).

## 1. What changed and why

Before this milestone the repository could only be run locally: `docker-compose.yml` starts
PostgreSQL, and the API/UI run on the host with `DEV_AUTH_ENABLED`. That is not something a demo
audience can open. This milestone adds a self-contained staging deployment that a single Ubuntu VPS
can run, without touching the local development workflow:

* **One Compose file per environment.** `docker-compose.staging.yml` uses project name
  `procurement-staging`, its own named volumes and its own env file. The local `docker-compose.yml`,
  `.env`, database and uploads are untouched.
* **One public entry point.** Caddy terminates TLS (Let's Encrypt), enforces a shared HTTP Basic
  gate on everything except `/dex/*`, and proxies `/api/*`, `/health*`, `/dex/*` and the UI to the
  internal services. Postgres, the API, Dex and ClamAV publish no host ports.
* **A login that works without an external IdP contract.** A bundled Dex instance issues OIDC codes
  for two `staticPasswords` demo accounts, using the application's existing OIDC client flow. The
  API stays provider-independent.
* **Reproducible images.** A multi-stage backend image installs from the committed `uv.lock`,
  ships migrations, runs as a non-root user and applies `alembic upgrade head` in its entrypoint.
  The frontend image builds the Next.js app in `standalone` mode (opt-in via `NEXT_STANDALONE=1`, so
  local builds are unchanged) and bakes `NEXT_PUBLIC_API_URL` into the bundle.
* **A safe demo seed addition.** The ordinary demo seed has no user allowed to send customer
  quotations. `python -m procurement.seed.staging` adds exactly one Sales Manager, its membership,
  its role and exactly the seven permissions the sales demo needs — idempotently and only on the
  staging host.
* **Operator scripts** for start, seed and guarded reset, plus a rendered-before-start Dex config
  because Docker bind mounts cannot read a 0600 host file as a non-root container user.

### Key design decisions

* **Dex is not the application's authorization model.** It authenticates `admin@demo.example` and
  `sales@demo.example`; the API still resolves the local user, organization membership and role on
  every request. Deleting the Dex account does not grant anything, and adding one does not either
  until the local seed creates the matching user.
* **The Dex config is rendered, validated and git-ignored.** `render-dex-config.py` refuses a
  hostname with a scheme/port/trailing slash, a client secret outside `[A-Za-z0-9._~-]{16,}`, a
  non-bcrypt password hash, or missing values; it writes mode `0644` because the Dex container runs
  unprivileged, while `.env.staging` stays `0600`. The generated file contains the client secret and
  is excluded from Git.
* **The Basic gate is deliberately coarse.** It protects a public demo from casual visitors before
  OIDC runs; it is one shared password, not per-user authorization, and `/dex/*` must stay open for
  the redirect flow. `docs/DEPLOYMENT-STAGING.md` says to remove it when a real IdP is used.
* **Fail closed on uploads.** The API may start before ClamAV has signatures, but uploads return an
  error until `clamd` answers; `CLAMD_ADDRESS` is mandatory in staging.
* **Secrets never enter images.** `.dockerignore` excludes `.env*` (except example files), Git,
  tests, the frontend and local state; the backend context only ships `src`, migrations and the
  lockfile.
* **The reset path is hard to trigger by accident.** `staging-reset.sh` requires
  `CONFIRM_RESET=wipe-staging`, drops only the `public` schema of the staging database, and stops
  the public services before doing so.

## 2. Files created or modified

Created:

| Path | Purpose |
| --- | --- |
| `Dockerfile` | Multi-stage backend image (uv from `uv.lock`, non-root, migrations included) |
| `docker/entrypoint.sh` | `alembic upgrade head` then `exec` the supplied command |
| `.dockerignore` | Keeps secrets, tests, frontend and local state out of the backend context |
| `docker-compose.staging.yml` | Six-service staging stack, project name `procurement-staging` |
| `deploy/staging/Caddyfile` | TLS, HSTS, Basic gate (`/dex/*` exempt), reverse proxies |
| `deploy/staging/dex.yaml.tmpl` | Dex config with four placeholders |
| `deploy/staging/render-dex-config.py` | Validates `.env.staging` and renders the Dex config |
| `frontend/Dockerfile` | Next.js `standalone` production image, non-root, healthcheck |
| `frontend/.dockerignore` | Keeps `node_modules`, `.next` and env files out of the frontend context |
| `.env.staging.example` | Documented template with `change-me` values and demo hashes |
| `scripts/_staging.sh` | Shared Compose/env helpers, guard against placeholders, API wait |
| `scripts/staging-up.sh` | Render Dex config, `compose up -d --build`, print URLs |
| `scripts/staging-seed.sh` | Wait for API, migrate, run the staging seed |
| `scripts/staging-reset.sh` | Guarded schema wipe + reseed, optional upload wipe |
| `src/procurement/seed/staging.py` | Idempotent Sales Manager user/role/membership/assignment |
| `docs/DEPLOYMENT-STAGING.md` | Operator guide: prerequisites, quick start, backup, reset, troubleshooting |
| `tests/unit/test_staging_deploy.py` | Renderer validation and output checks |
| `tests/integration/test_staging_seed.py` | Provisioning, idempotency and repair checks |
| `docs/milestone-staging-deployment-report.md` | This report |

Modified:

| Path | Change |
| --- | --- |
| `.gitignore` | Allow `.env.staging.example`; ignore `deploy/staging/dex.generated.yaml` |
| `README.md` | Link the staging deployment guide from the run instructions |
| `frontend/next.config.ts` | Opt-in `output: "standalone"` when `NEXT_STANDALONE=1` |

No application request/response behaviour changed; no migration was added.

## 3. Commands executed and results

All commands ran on the development machine (Linux, Docker Engine with Compose v2), not on a VPS.

| Command | Result |
| --- | --- |
| `make db` | Local PostgreSQL started and healthy (`purchasingassistant-db-1`) |
| `pytest -q -p asyncio tests/unit/test_staging_deploy.py` | **7 passed** |
| `pytest -q -p asyncio tests/integration/test_staging_seed.py` | **2 passed** (real PostgreSQL) |
| `docker compose --env-file .env.staging -f docker-compose.staging.yml config` (temp dir) | Exit 0; `CORS_ORIGINS`, `OIDC_ISSUER`, `PUBLIC_API_URL`, `WEB_BASE_URL` resolved to the demo hostname; `DEV_AUTH_ENABLED=false` |
| `docker run … caddy:2-alpine caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile` | `Valid configuration` |
| Throwaway Compose service with `env_file: .env` and `printenv BASIC_AUTH_HASH` | Compose strips the single quotes; the container receives `$2b$12$l.T…` (not `'$2b$12$…'`), so the Basic gate gets a valid hash |
| `crypt.crypt("DemoStaging2026", hash) == hash` for the Basic and both Dex hashes | `[True, True, True]` (the documented demo password matches every committed hash) |
| `require_env_file` against `.env.staging.example` | Exit 1 with “still contains change-me placeholders” — the example cannot be deployed by accident |
| `docker compose … config --services` | `api caddy clamav dex frontend postgres` |
| `staging-reset.sh` without `CONFIRM_RESET` | Exit 1 with the destructive-action warning before any Compose call |
| `render-dex-config.py --env-file .env.staging.example --template … --output /tmp/…` | Exit 0; issuer, redirect URIs and both hashes rendered, no placeholders, mode `644` |
| `docker build -t procurement-staging-api:check .` | Success — 401 MB image |
| `docker build -t procurement-staging-frontend:check --build-arg NEXT_PUBLIC_API_URL=https://staging.example.com ./frontend` | Success — 354 MB image, 21/21 static pages generated |
| `ruff check .` | `All checks passed!` |
| `mypy` | `Success: no issues found in 139 source files` |
| `npm run lint` (frontend) | Clean |
| `npm run typecheck` (frontend) | Clean |
| `npm test` (frontend) | 39 passed, 0 failed |
| Staging seed CLI twice against a disposable migrated database | First run seeded; second printed “Demo data already present; staging identities ensured.”; counts `users=1, memberships=1, roles=1, permissions=7, assignments=1`; database dropped afterwards |

## 4. Tests passed, failed, skipped, not run

| Suite | Result |
| --- | --- |
| `tests/unit/test_staging_deploy.py` (new) | **7 passed** — happy path, committed example, quote/comment stripping, scheme in domain, short secret, non-bcrypt hash, missing value |
| `tests/integration/test_staging_seed.py` (new) | **2 passed** — exactly one user/membership/role/assignment and exactly seven permissions after two runs; a deleted assignment and `customer_quote.send` grant are restored |
| Whole backend suite (`pytest -q -p asyncio`, real PostgreSQL) | **730 passed, 2 skipped** in 16:01 (the 2 skips pre-date this milestone) |
| Frontend (`npm test`) | 39 passed, 0 failed |
| Static analysis | `ruff check .`, `mypy`, `npm run lint`, `npm run typecheck` all clean |

* **Failed:** none.
* **Skipped:** the 2 existing backend skips (unchanged from the Sales layer milestone).
* **Not run (cannot be proven on this machine):**
  * `./scripts/staging-up.sh` and a full six-container boot — needs a real hostname and would create
    the staging volumes/certificates.
  * DNS resolution, Let's Encrypt issuance/renewal, HTTP→HTTPS redirect, HSTS in a real browser.
  * Dex login/logout in a browser, the OIDC callback through Caddy, and the two demo accounts
    end-to-end.
  * ClamAV signature download and an actual infected/clean upload.
  * The destructive branch of `staging-reset.sh` (the confirmation guard was exercised; the wipe was
    not) and the backup/restore commands in the guide.

## 5. Database migration implications

* **No new migration.** The staging stack runs the existing migrations through
  `docker/entrypoint.sh` (`alembic upgrade head`) before uvicorn; `staging-seed.sh` also runs
  `alembic upgrade head` explicitly because `docker compose exec` bypasses the entrypoint.
* The staging seed only inserts/repairs rows in existing tables (`users`, `organizations`,
  `organization_memberships`, `roles`, `role_permissions`, `user_role_assignments`) and calls the
  existing `ensure_permissions` catalogue sync. It performs no DDL.
* The reset script drops and recreates the `public` schema, then migrations and seed rebuild it.
  This is destructive by design and scoped to the `procurement-staging` database.
* Local development data is unaffected: separate Compose project, volume and database.

## 6. Security, data integrity and known limitations

**Controls implemented**

* Only ports 80/443 (TCP and UDP for HTTP/3) are published; database, API, Dex and ClamAV are
  internal. Caddy sets HSTS and applies the Basic gate everywhere except `/dex/*`; the frontend
  keeps its existing framing/sniffing protections.
* Staging mode uses the application's existing production posture: `APP_ENV=staging` implies Secure
  `__Host-` cookies, HTTPS URLs, OIDC-only auth and no dev login (`DEV_AUTH_ENABLED=false`).
* Dex runs with memory storage and two fixed demo accounts; the OIDC client secret is generated into
  a git-ignored file with mode `0644` (readable by the unprivileged container), while the source
  `.env.staging` is documented as `0600`.
* The API/UI images run as non-root users (uid 10001 / 1001) with healthchecks; uploads and ClamAV
  signatures live in named volumes, not in images.
* Uploads fail closed until ClamAV answers; `CLAMD_ADDRESS` is required in staging.
* The seed is idempotent and self-repairing: re-running it cannot create a second Sales Manager,
  membership, role or assignment, and it re-adds a deleted permission/assignment.

**Limitations (by design, for a demo; not production-ready)**

* The Basic password is shared by every visitor and is not per-user authorization; it is a coarse
  gate in front of OIDC, not a replacement for it.
* Dex `staticPasswords` is a demo IdP: no MFA, no self-service password reset, no account lifecycle,
  state in memory (sessions are lost on restart), and the accounts are defined in a repository file.
* **NOT VERIFIED:** live DNS, Let's Encrypt issuance/renewal, HTTP→HTTPS behaviour, a real browser
  OIDC login/logout through Caddy, and a full `staging-up.sh` stack boot. No VPS or hostname was
  used here.
* **NOT VERIFIED:** ClamAV signature download and a real infected/clean upload through the proxy.
* Single VPS: no HA, no automated backups, no log aggregation, no rate limiting on login or upload.
* `NEXT_PUBLIC_API_URL` is compiled into the frontend bundle; changing the domain requires a
  frontend rebuild.
* ClamAV requires egress to signature mirrors; the first boot is slow and uploads fail until it is
  ready.

## 7. Smallest logical next step

Point a real DNS A/AAAA record at a 4 GB Ubuntu VPS, create `.env.staging` from the example with
fresh passwords and hashes, run `./scripts/staging-up.sh && ./scripts/staging-seed.sh`, and complete
one browser pass as both demo accounts (Basic gate → Dex login → create a customer → prepare, mark
READY and send a quotation → download PDF/DOCX). Record the outcome in
`docs/DEPLOYMENT-STAGING.md`; only then mark live TLS/OIDC as verified. The first follow-up code
change should be replacing Dex with the customer's IdP and removing the Basic gate, not extending
the demo stack.
