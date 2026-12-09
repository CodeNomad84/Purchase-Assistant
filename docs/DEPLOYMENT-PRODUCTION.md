# Production deployment (TradeFlow)

This is the production counterpart of [DEPLOYMENT-STAGING.md](DEPLOYMENT-STAGING.md). It runs a
single-host Docker Compose stack with automatic TLS and a bundled OpenID Connect provider (Dex).
Unlike staging there is **no shared demo password and no static demo account**: every sign-in is an
OIDC login, and tenant/platform administrators receive local Dex passwords through the platform UI
or the operator CLI.

| Service | Purpose | Exposure |
| --- | --- | --- |
| `caddy` | TLS, HTTP/3, reverse proxy, security headers | public `80`, `443`, `443/udp` |
| `dex` | bundled OIDC provider (built-in local password database, Postgres storage) | only via `https://$PRODUCTION_DOMAIN/dex/` |
| `dex-db` | Dex's own Postgres database (`password` table + OIDC state) | internal |
| `migrate` | one-shot `alembic upgrade head`; the API waits for it | internal |
| `api` | FastAPI, `pg_dump` backups, uploads | internal |
| `frontend` | Next.js standalone server | internal |
| `postgres` | `pgvector/pgvector:pg16` + named volume | internal |
| `clamav` | malware scanning (`clamd`), signature volume | internal |

Only ports 80/443 are published. Never expose Postgres, Dex, the API or the frontend directly.

## 1. Prerequisites

- Ubuntu 22.04/24.04 (or equivalent) VPS, **4 GB RAM / 20 GB disk minimum**; ClamAV needs ~1 GB
  while scanning. 2 vCPU is sufficient for a small tenant load.
- Docker Engine with the Compose v2 plugin (`docker compose version`).
- Python 3 on the host: `production-up.sh` uses it to render `dex.generated.yaml` before Compose starts.
- DNS **A/AAAA** record for `PRODUCTION_DOMAIN` pointing at the host.
- Firewall allowing inbound TCP `80`, `443` and UDP `443` only.
- A secret manager or password manager for the generated values. `.env.production` contains every
  secret for the stack and must never be committed.

## 2. Configure

```bash
git clone <repository-url> && cd "Purchasing Assistant"
cp .env.production.example .env.production
chmod 600 .env.production
${EDITOR:-nano} .env.production
```

Replace every `change-me` value. Rules the startup checks enforce:

- `PRODUCTION_DOMAIN` is a bare hostname (no scheme, port or trailing slash).
- `POSTGRES_PASSWORD`, `DEX_DB_PASSWORD` and `OIDC_CLIENT_SECRET` use URL-safe characters only
  (`A-Z a-z 0-9 . _ ~ -`), because they are embedded in `DATABASE_URL` /
  `DEX_PASSWORD_DB_URL` / the rendered Dex config. Generate them, for example:
  ```bash
  openssl rand -base64 32 | tr '+/' '-_' | tr -d '='
  ```
- `OIDC_CLIENT_SECRET` and `DEX_DB_PASSWORD` are at least 16 characters.
- `PASSWORD_RESET_TTL_MINUTES` is between 5 and 1440; `BACKUP_RETENTION` between 1 and 365.

The API additionally refuses to start in `APP_ENV=production` unless OIDC is configured over HTTPS,
`DEV_AUTH_ENABLED=false`, and `CLAMD_ADDRESS` is set. Those are already wired by
`docker-compose.prod.yml`.

`MALWARE_SCAN_ENABLED` (default `true`) is the malware-scan kill switch. Leaving it at `true` means
uploads **fail closed** whenever clamd cannot be reached. `false` accepts uploads without a malware
verdict and logs every skipped scan as `malware_scan_skipped`; the file policy (extension, size,
signature/content match, archive checks) is never waived. Use it only as a break-glass measure
while the scanner is unavailable — see §9.

The optional AI document extractor is configured by `AI_ENABLED`, `AI_API_BASE`, `AI_API_KEY`,
`AI_MODEL`, `AI_VISION_MODEL`, `AI_TIMEOUT_SECONDS` and `AI_MAX_SAMPLE_CHARS` (any OpenAI-compatible
`/chat/completions` endpoint; `AI_API_BASE` excludes the trailing path). Without `AI_API_KEY` only
the deterministic parsers run and the upload preview reports `method="rules"` — it never claims an
AI reading that did not happen. For a file with a text layer, line items always come from the
deterministic parser and the model only classifies the document and fills metadata gaps. A file with
no text layer (a scanned PDF or a photo) has nothing to parse, so with `AI_VISION_MODEL` set its first
five pages are rendered and transcribed by that model; without it the upload reports
`IMAGE_REQUIRES_VISION`/`OCR_REQUIRED` and the rows can still be typed in on the review screen. Either
way the reviewer sees an editable grid, the server recomputes every line total with `Decimal`, and
`POST /api/v1/imports/detect/commit` imports exactly the rows that were approved.
`AI_API_KEY` is a secret: keep it in `.env.production` (mode `600`) or the secret manager. After
changing any of these, recreate the API:
`docker compose -f docker-compose.prod.yml --env-file .env.production up -d --no-deps api`.

Per-organization "bring your own key" (BYOK) is separate from `AI_API_KEY`: members with
`organization.configure` may store an OpenAI-compatible key for their own organization in
**Settings → AI usage**. Set `AI_KEY_ENCRYPTION_KEY` (a Fernet key; see `.env.production.example`)
so those keys are encrypted at rest. If it is empty the API refuses BYOK writes with
`CAPABILITY_DISABLED` instead of storing plaintext; the platform `AI_API_KEY` keeps working. Never
rotate this key casually — existing BYOK keys become unreadable and must be re-entered.

External supplier search is configured by `SEARCH_PROVIDER` (`auto|tavily|serper`) and
`TAVILY_API_KEY` / `SERPER_API_KEY`. `auto` prefers Tavily and falls back to Serper. In production
with neither key, discovery returns a setup notice and audits `search.unconfigured`; it never
substitutes demo data, and selecting `demo` outside local/test is refused.

Sessions use a sliding idle window: `SESSION_TTL_HOURS` (default `24`) of inactivity, capped by
`SESSION_ABSOLUTE_HOURS` (default `168`, at most `720`). `SESSION_TTL_HOURS` must not exceed
`SESSION_ABSOLUTE_HOURS`. Passkeys are enabled automatically when `WEB_BASE_URL` is HTTPS. Set
`WEBAUTHN_RP_ID` only when the relying-party ID must be a parent domain (for example
`example.com` while the app is served from `app.example.com`), and optionally `WEBAUTHN_RP_NAME`.

## 3. Start

```bash
./scripts/production-up.sh
```

The script renders `deploy/production/dex.generated.yaml` (contains the OIDC client secret and Dex
database password), builds the images, runs the one-shot `migrate` service, and waits for the API
health check. First boot also downloads ClamAV signatures; **uploads fail closed until clamd is
ready** (several minutes).

Check status and logs:

```bash
docker compose -p procurement-production --env-file .env.production -f docker-compose.prod.yml ps
./scripts/production-up.sh          # safe to re-run after pulling new code
```

## 4. Create the first platform administrator

There is no public signup and no API that grants platform-admin rights. Bootstrap the first
operator from the host (the password is printed exactly once):

```bash
./scripts/production-bootstrap-admin.sh admin@example.com "Platform Admin"
```

The script runs two CLI commands inside the API container:

```bash
python -m procurement.platform_cli grant admin@example.com --display-name "Platform Admin"
python -m procurement.platform_cli set-password admin@example.com --generate
```

`set-password` writes a bcrypt hash into Dex's `password` table. It refuses to run when
`DEX_PASSWORD_DB_URL` is unset, because that deployment has no local credential store. Other modes:

```bash
# Interactive prompt (TTY required)
python -m procurement.platform_cli set-password admin@example.com
# Read one line from stdin (no secret in shell history / process list)
printf '%s\n' "$NEW_PASSWORD" | python -m procurement.platform_cli set-password admin@example.com --password-stdin
```

Additional operators: repeat `grant` and `set-password`, or use
**Platform → Admins → Add administrator** in the UI. Every grant, revoke and password set is
written to `platform_audit_events`.

Then sign in at `https://<PRODUCTION_DOMAIN>/`. Platform-only accounts land on the platform console;
tenant accounts land on their organization.

## 5. Tenant lifecycle and password resets

The platform console (`/admin/platform`) provisions organizations and their first administrator.
For a new tenant you can either:

- supply `first_admin_password` (policy: 8+ chars, upper/lower/digit/special, no whitespace, ≤72
  bytes), shown once in the UI; or
- provision without a password and send a **single-use reset link** from **Admins**. The link is
  valid for `PASSWORD_RESET_TTL_MINUTES` (default 30), is stored only as a SHA-256 hash, and works
  once. Redeeming it invalidates every existing browser session for that account.
- generate a **temporary password** in the Admins dialog. It is displayed once and never retrievable.

Reset links are public by design (`/reset-password?token=…`): possession of the token is the
credential. They are invalidated by expiry, use, replacement, or an account disable. If Dex is not
the identity provider, unset `DEX_PASSWORD_DB_URL`; the API then returns `CAPABILITY_DISABLED`
(HTTP 403) for password operations instead of pretending to have changed a credential.

## 6. Backups

Backups are **on demand from the platform UI** (**Platform → Backups → Create backup**) and never
streamed over HTTP. The API runs `pg_dump --format=custom` into `/app/var/backups`, which is the
named volume `backups`; only the newest `BACKUP_RETENTION` archives are kept. The API image ships
`pg_dump` 16 to match the Postgres 16 server, and the process runs as the unprivileged `app` user.

Copy an archive off the host and verify it:

```bash
docker compose -p procurement-production --env-file .env.production -f docker-compose.prod.yml \
  exec -T api sh -c 'ls -l /app/var/backups'
docker cp "$(docker compose -p procurement-production --env-file .env.production \
  -f docker-compose.prod.yml ps -q api)":/app/var/backups/<file>.dump ./<file>.dump
pg_restore --list ./<file>.dump | head
```

Back up the Dex database as well, or a restore will bring back applications but not local passwords:

```bash
docker compose -p procurement-production --env-file .env.production -f docker-compose.prod.yml \
  exec -T dex-db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' \
  > dex-$(date -u +%Y%m%dT%H%M%SZ).dump
```

Restore into a **new, empty** stack (never over live data):

```bash
docker compose ... exec -T postgres sh -c \
  'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists --no-owner' < backup.dump
```

Test a restore quarterly on a separate host or Compose project.

## 7. Upgrades and rollback

```bash
git pull
./scripts/production-up.sh
```

The `migrate` service runs before the API; if it fails, the API does not start and the previous
containers keep serving (Compose leaves the old API container running until the new one is healthy).
Take a backup before upgrades that include migrations. Rollback is code plus database:

1. `git checkout <previous-tag>`
2. `./scripts/production-up.sh`
3. If the new migration is not backward compatible, restore the pre-upgrade dump. Alembic
   `downgrade` is not supported as an operational rollback path; use the backup.

## 8. Operational checks

```bash
# Health
curl -fsS https://<PRODUCTION_DOMAIN>/health
curl -fsS https://<PRODUCTION_DOMAIN>/health/db

# Recent errors
docker compose ... logs --since=1h api frontend caddy dex

# Platform administrators
docker compose ... exec -T api python -m procurement.platform_cli list
```

Monitor: container health, disk space for `pgdata`, `backups`, `clamav_db`, TLS expiry, and the
`platform_audit_events` / `audit_log` tables. Rotate secrets by editing `.env.production`, re-running
`./scripts/production-up.sh`, and rotating the affected credentials in Dex/postgres.

## 9. Troubleshooting

| Symptom | Cause / fix |
| --- | --- |
| `OIDC must be configured…` at API start | `.env.production` missing `OIDC_ISSUER`/`OIDC_CLIENT_ID`; use Compose, not a bare `uvicorn`. |
| Login loop or `invalid_client` | Rendered Dex config is stale or `OIDC_CLIENT_SECRET` changed; re-run `production-up.sh`, then restart `dex`. |
| `Dex password table not found` | Dex has not created its schema yet. Start the stack and wait for `dex` to be healthy/running, then retry. |
| Password operations return `CAPABILITY_DISABLED` | `DEX_PASSWORD_DB_URL` is unset or points at the wrong database. |
| Backups return `CAPABILITY_DISABLED` | `pg_dump` missing in the API image; rebuild it (`./scripts/production-up.sh`). |
| Uploads rejected | clamd is still downloading signatures, or `CLAMD_ADDRESS` is unreachable (fail closed). |
| Uploads must keep working while clamd is down | Break-glass switch: set `MALWARE_SCAN_ENABLED=false` in `.env.production` and `docker compose --project-name procurement-production --env-file .env.production -f docker-compose.prod.yml up -d api`. Uploads are then accepted without a verdict, each one logging `malware_scan_skipped` (JSON event with `scanner` and `size_bytes`); extension, size, content and archive checks still apply. Set it back to `true` and recreate `api` as soon as clamd answers again. |
| TLS certificate not issued | DNS not pointing at the host, or ports 80/443 blocked. Check `docker compose ... logs caddy`. |

