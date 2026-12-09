# Staging / demo deployment (single Ubuntu VPS)

This is the reproducible path for a live demo host. It is deliberately isolated from local
development: `docker-compose.yml` (local Postgres only) and `.env` are untouched.

The stack runs, behind one Caddy instance with automatic Let's Encrypt TLS:

| Service | Purpose | Exposure |
| --- | --- | --- |
| `caddy` | TLS, HTTP Basic gate, reverse proxy | public `80`, `443` |
| `dex` | bundled OIDC provider with two demo passwords | only via `https://$STAGING_DOMAIN/dex/` |
| `api` | FastAPI (runs `alembic upgrade head` on start) | internal |
| `frontend` | Next.js standalone server | internal |
| `postgres` | `pgvector/pgvector:pg16` + named volume | internal |
| `clamav` | malware scanning (`clamd`), signature volume | internal |

Everything except `/dex/*` is protected by HTTP Basic auth. After that gate, the UI uses the normal
OIDC login against Dex. No mail, SMS or external identity provider is required.

## Quick start (fresh VPS)

```bash
git clone <repository-url> && cd "Purchasing Assistant"
cp .env.staging.example .env.staging && chmod 600 .env.staging
${EDITOR:-nano} .env.staging        # hostname, e-mail, database and demo passwords
./scripts/staging-up.sh && ./scripts/staging-seed.sh
```

Open `https://<STAGING_DOMAIN>/` and use the Basic auth credentials, then one of the two demo
accounts below. The detailed sections explain each step and the operational commands.

## 1. Host prerequisites

- Ubuntu 22.04/24.04 VPS with **at least 4 GB RAM and 20 GB disk** (ClamAV alone needs ~1 GB while
  scanning). 2 vCPU is sufficient for a demo.
- Docker Engine with the Compose v2 plugin (`docker compose version`).
- A DNS **A record** (and AAAA if you use IPv6) pointing the demo hostname at the VPS.
- Firewall/security group allowing inbound TCP `80` and `443` (and `443/udp` for HTTP/3). Do not
  publish Postgres, the API or Dex.

## 2. Configure

```bash
git clone <repository-url> && cd "Purchasing Assistant"
cp .env.staging.example .env.staging
chmod 600 .env.staging
${EDITOR:-nano} .env.staging
```

Replace at minimum:

- `STAGING_DOMAIN` — bare hostname, no scheme or trailing slash.
- `ACME_EMAIL` — address Let's Encrypt may contact.
- `POSTGRES_PASSWORD` — URL-safe characters only (it is embedded in `DATABASE_URL`).
- `OIDC_CLIENT_SECRET` — 16+ characters of `[A-Za-z0-9._~-]`.
- `BASIC_AUTH_HASH`, `DEX_ADMIN_HASH`, `DEX_SALES_HASH` — bcrypt hashes for your own passwords
  (the committed ones all use `DemoStaging2026`).

Keep bcrypt hashes **single-quoted** in `.env.staging` so Compose does not expand their `$`. Generate
replacements with Caddy's own tool:

```bash
docker run --rm caddy:2-alpine caddy hash-password --plaintext 'a-new-demo-password'
```

Dex accepts the same bcrypt output. If you change the Dex password hashes, log out of Dex or use a
private browser window (an existing Dex session survives a restart).

Optional feature switches in the same file:

- `SESSION_TTL_HOURS` (default `24`) and `SESSION_ABSOLUTE_HOURS` (default `168`) control the
  sliding idle session and its ceiling; the idle window may not exceed the ceiling.
- Passkeys work automatically on the HTTPS staging host. Set `WEBAUTHN_RP_ID` only when the
  relying-party ID must be a parent domain, and optionally `WEBAUTHN_RP_NAME`.
- `TAVILY_API_KEY` / `SERPER_API_KEY` enable external supplier search (`auto` prefers Tavily).
  Without either key staging shows a setup notice and never substitutes demo data.
- `AI_KEY_ENCRYPTION_KEY` (a Fernet key) enables organization BYOK keys; empty keeps BYOK writes
  disabled with `CAPABILITY_DISABLED`. Keep it stable once keys have been stored.

## 3. Start and seed

```bash
./scripts/staging-up.sh    # renders Dex config, builds images, starts the stack
./scripts/staging-seed.sh  # demo organization, roles, admin + sales users
```

Then open `https://<STAGING_DOMAIN>/`; the browser asks for the Basic auth credentials first.

Demo accounts (both use the plaintext password you hashed into `.env.staging`; the committed
example hashes use `DemoStaging2026`):

| Login | Role |
| --- | --- |
| `admin@demo.example` | Organization Admin (members, roles, settings, plus every operational permission; no approval decision and no customer-quotation send) |
| `sales@demo.example` | Sales Manager (customers and customer quotations, including send) |

Re-running the seed (`./scripts/staging-seed.sh`) is also how an existing environment picks up
changes to the predefined role templates: the seed re-syncs them and only ever *adds* permissions,
so no role loses access.

The existing local demo users (`maria.keller@`, `omar.haddad@`, `lena.novak@`) are seeded too, but
Dex only knows the two accounts above. Add more `staticPasswords` entries in
`deploy/staging/dex.yaml.tmpl` if the demo needs them.

## 4. Verify

```bash
docker compose --project-name procurement-staging --env-file .env.staging \
  -f docker-compose.staging.yml ps
docker compose --project-name procurement-staging --env-file .env.staging \
  -f docker-compose.staging.yml exec -T api alembic current
curl -fsS -u demo https://<STAGING_DOMAIN>/health   # prompts for the Basic password
```

`/health` sits behind the same Basic gate; the API's own container healthcheck calls it internally.

The first ClamAV boot downloads signatures; until `clamav` is healthy, uploads are rejected by design
(fail closed). Check progress with `docker compose ... logs -f clamav`.

## Operations

Use this wrapper for the commands below:

```bash
dc() { docker compose --project-name procurement-staging --env-file .env.staging \
  -f docker-compose.staging.yml "$@"; }
```

- Logs: `dc logs -f api`, `dc logs -f caddy`, `dc logs -f dex`, `dc logs -f clamav`
- Restart: `dc restart api`
- Deploy an update: `git pull && ./scripts/staging-up.sh`
- Re-render Dex after editing `.env.staging`: `./scripts/staging-up.sh` (no data loss)
- Shell: `dc exec api sh`
- Database dump:
  ```bash
  dc exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' > staging-backup.sql
  ```
- Restore: `dc exec -T postgres sh -c 'psql -U "$POSTGRES_USER" "$POSTGRES_DB"' < staging-backup.sql`
- Stop (keeps data and certificates): `dc down`
- **Rotating `POSTGRES_PASSWORD` in `.env.staging`**: the `pgdata` volume keeps the password the
  database was initialised with, so change it in the database too, then restart the API:
  ```bash
  dc exec -T postgres psql -U "$(grep '^POSTGRES_USER=' .env.staging | cut -d= -f2)" \
    -d "$(grep '^POSTGRES_DB=' .env.staging | cut -d= -f2)" \
    -c "ALTER USER <user> WITH PASSWORD '<new value>'"
  dc up -d api frontend
  ```
  Without the `ALTER USER` the recreated `api` fails its healthcheck with
  `password authentication failed`.
- Full teardown (**deletes database, uploads and ACME state**): `dc down -v`

## Reset the demo data

This drops the `public` schema of the staging database only and re-runs migrations plus the seed:

```bash
CONFIRM_RESET=wipe-staging ./scripts/staging-reset.sh
# also remove uploaded files:
CONFIRM_RESET=wipe-staging RESET_UPLOADS=yes ./scripts/staging-reset.sh
```

The script stops `api`, `frontend` and `caddy`, so the site is briefly unavailable. It never touches
the local development stack/volumes; the Compose project name is fixed to `procurement-staging`.

## How the pieces fit

- **TLS + gate**: Caddy obtains/renews certificates for `STAGING_DOMAIN` and applies one `basic_auth`
  matcher to every path except `/dex/*`. Caddy state lives in the `caddy_data` volume.
- **Identity**: Dex is configured with issuer `https://$STAGING_DOMAIN/dex`, memory storage and
  `staticPasswords`. The redirect URI is `https://$STAGING_DOMAIN/api/v1/auth/callback`.
  `deploy/staging/render-dex-config.py` validates the environment and writes
  `deploy/staging/dex.generated.yaml` (git-ignored, mode 0644 so the non-root Dex container can read
  the mounted file; `.env.staging` itself stays 0600).
- **API**: `APP_ENV=staging` forces Secure `__Host-` cookies, HTTPS URLs and OIDC-only auth. The image
  entrypoint runs `alembic upgrade head` before uvicorn, so a fresh database is usable after
  `docker compose up`. Uploads are stored in the `api_uploads` volume, not in the image.
- **Frontend**: built with `NEXT_STANDALONE=1` and `NEXT_PUBLIC_API_URL=https://$STAGING_DOMAIN`;
  `NEXT_PUBLIC_*` is compiled into the bundle, so changing the domain requires a rebuild.
- **Scanner**: `CLAMD_ADDRESS=clamav:3310`; the API starts without waiting for signatures, but uploads
  fail closed until `clamd` answers.


## Troubleshooting

| Symptom | Check |
| --- | --- |
| No certificate / HTTPS fails | DNS resolves to the VPS; ports 80+443 open; `dc logs caddy` |
| Immediate `401` from Basic auth | `.env.staging` hash must be single-quoted and a **bcrypt** hash; `dc config` shows the resolved value |
| `auth_error=unavailable` after login | API logs; API must reach `dex:5556`; Dex config must be rendered for the same domain |
| Dex says "invalid redirect URI" | `STAGING_DOMAIN` changed without re-running `./scripts/staging-up.sh`, or a proxy is rewriting the path |
| `email_not_verified` / account not found | run `./scripts/staging-seed.sh`; the Dex `staticPasswords` email must match the provisioned user and `emailVerified: true` |
| Uploads return scanner errors | wait for `clamav` to become healthy; `dc logs clamav`; keep the signature volume |
| Out of memory | increase VPS RAM or lower `WEB_CONCURRENCY` (default 2) |

## Known limitations (by design, for a demo)

- Dex with `staticPasswords` is a demo identity provider: no MFA, no self-service passwords, state is
  in memory, and the accounts are defined in a repository file. Replace it with the customer's IdP
  before any real pilot; the API itself is provider-independent.
- The shared HTTP Basic password is a coarse gate, not per-user authorization. Remove the
  `basic_auth` block from `deploy/staging/Caddyfile` if OIDC-only access is preferred.
- Single VPS: no HA, no automated backups, no log aggregation, no rate limiting on login/upload.
- ClamAV signature downloads require egress access to the ClamAV mirrors.
- `scripts/staging-up.sh` refuses to start while `STAGING_DOMAIN` is still `staging.example.com` or
  any `change-me` placeholder remains.

