<<<<<<< HEAD
# AI Procurement Demo Platform

Demonstration of an AI-assisted B2B procurement workflow: import product/quote files, search
internal and external supplier data, compare offers deterministically, and route a request through
category-manager approval. **All seeded data is fictional and labeled "DEMO".**

Status: **Milestone 4** — sales layer: customers, customer requests, quotations with immutable
revisions, human READY/send, and Word/PDF output (Persian RTL included). Earlier milestones:
dashboard, upload & import, product catalog, supplier discovery, comparison and review/approval.
See `docs/milestone-sales-layer-report.md`.

## Prerequisites
- Docker (PostgreSQL 16 + pgvector via `docker-compose.yml`)
- Python 3.12+ and [uv](https://docs.astral.sh/uv/)
- Node.js 20+ (`nvm install 20`)

## First run
```bash
cp .env.example .env            # then edit the CHANGE_ME passwords (and keep URL/port consistent)
uv sync                         # backend dependencies -> .venv
make db                         # start PostgreSQL
make migrate                    # create the schema
make seed                       # load fictional demo data (safe to re-run)
make api                        # API: http://localhost:5000  (interactive docs: /docs)
```
In a second terminal:
```bash
cd frontend && npm install && cd ..
make web                        # UI: http://localhost:3000
```
Pick a demo user in the header (Category Manager / Buyer / Viewer).

## Checks
```bash
make check                      # ruff + mypy --strict + pytest (real PostgreSQL)
cd frontend && npm run lint && npm run typecheck && npm run build
```

## Architecture (modular monolith)
- `src/procurement/models` SQLAlchemy 2.0 models; `migrations/` Alembic.
- `src/procurement/services` business logic; routers in `api/` stay thin.
- `src/procurement/seed` deterministic demo data (`python -m procurement.seed`).
- `src/procurement/legacy` existing file-parsing/validation pipeline (reused in Milestone 2).
- `frontend/` Next.js (App Router) + TypeScript + Tailwind; UI strings live in `src/lib/messages.ts`.

Data model principle: a stable relational schema; uploaded spreadsheets are *mapped* into canonical
entities, never turned into tables. Product identity, supplier offers/quotes, and availability
observations are separate tables.

## Dashboard definitions
- **Awaiting review**: requests in `pending_review` or `clarification_requested`.
- **Pending approvals**: requests in `pending_review` (a decision is required now).
- **Supplier candidates**: suppliers with status `candidate` (discovered, never auto-approved).
- **Price differences**: for products with latest quotes from >= 2 suppliers *in the same
  currency*: (highest - lowest) / lowest. Currencies are never converted or mixed.

## Upload & import (Milestone 2)
1. Upload a CSV, XLSX or text-based PDF on **Upload & import**. The file is stored privately under
   `STORAGE_DIR` (named by its SHA-256, never web-served) and parsed deterministically.
2. Review the **preview**: column mapping (editable), per-row result, validation errors, duplicates,
   possible duplicates, new suppliers. **Nothing is written to the catalog yet.**
3. **Confirm** (one database transaction; bound to the exact preview you saw) or **Cancel**.

Rules: one row = one product, optionally with a supplier quotation (supplier + price + currency).
Nothing is guessed: a missing product name, a price without a currency or supplier, ambiguous
numbers/dates/currency symbols reject the row. Existing products are never overwritten - a safe
match (same manufacturer + code, or same name with no codes) adds only an alias, supplier link or
quotation; an uncertain match creates a new product flagged *needs review*. **Imports never create or merge suppliers**: a supplier name links only if it exactly matches
(normalized) one existing supplier of your organization. Otherwise the row is flagged *needs review*, the
quote is not imported (the product still is, if valid) and the preview says so. Re-uploading the same file is detected by hash.

Not performed in this demo (and the UI says so): OCR (scanned PDFs are reported as unreadable),
LLM extraction, malware scanning (hook exists; default reports "not configured").
RFQ / purchase-request import into inquiries remains the existing `legacy` CLI for now.

### International defaults, currencies and demo files
The UI defaults to **English / LTR**; Persian/RTL remains available from the header language switch
(all screens built with `useI18n`, which now includes the sales/customer/quotation pages; the
dashboard is still English-only).
- Demo files (all fictional; regenerate with `.venv/bin/python -m tests.fixtures.intl_demo demo_data`
  or `...persian_demo`): `demo_data/intl_demo_catalog.csv|xlsx` (USD/EUR/GBP, duplicates, rejected rows,
  an unknown supplier, a Toman row) and `demo_data/fa_demo_catalog.csv|xlsx` (Persian headers).
  Suppliers named in the files must already exist (the seeded demo suppliers do), except the
  deliberately unknown "Meridian Components LLC".
- **Currency rules:** every price needs an explicit currency in the file; an organization default is
  never assumed. Nothing is converted between currencies. Amounts explicitly labelled **Toman**
  (`Toman`, `تومان`, `IRT`) are stored as **IRR x 10** (exact); the original text stays in the stored
  raw row and the preview shows a `TOMAN_CONVERTED` note. `Rial`/`riyal` in Latin script is rejected
  as ambiguous (IRR, OMR, QAR, YER...); use `IRR` or `ریال`. `IRT` is never stored.
- Rejected rather than guessed: ambiguous numbers (`1,250`), Jalali dates, `$`/`¥` symbols, prices
  without currency or supplier. Scanned-PDF OCR is **not** implemented.

## Organization settings (Phase A2)
`GET/PUT /api/v1/organization/settings` (+ `GET .../settings/presets`); UI at `/settings`.
After pulling this change run `make migrate` (revision 0004) and `make seed` (grants the new
`organization.configure` permission to the demo Category Manager).
- One strict, versioned document per organization (`organizations.settings`, `settings_version`):
  `operating_profile` (international | iran | custom), `language` (en | fa), `region` (ISO 3166 alpha-2
  shape), `time_zone` (IANA), `default_currency` (ISO 4217), `date_format`, `number_format`,
  `business_capabilities` (`sales_enabled`, `procurement_enabled`; at least one).
- Defaults - **International**: en, US, UTC, USD, locale/locale, both capabilities.
  **Iran**: fa, IR, Asia/Tehran, IRR, persian/persian, both capabilities. **Custom**: International values.
  Profiles are starting points: they never restrict the organization and never rewrite a stored currency.
- `default_currency` is a display/prefill hint only: it is never assumed to be the currency of an imported
  price or quotation, never converts anything, and existing quotes are untouched.
- Direction is derived from the language (not stored). Reading needs membership; updating needs
  `organization.configure`, an `expected_version` (409 `SETTINGS_CONFLICT` if stale) and is audited
  (`organization.settings.updated`, field-level diff).
- Effective UI language = personal choice (header switch, saved per browser) > organization language >
  English. "Organization default" in the header clears the personal choice.
- Capabilities: use the `require_capability(Capability.X)` FastAPI dependency (backend) or
  `useCapabilities()` (frontend). The sales API now requires `sales_enabled`; procurement routes are
  not gated yet.

## Supplier discovery & search cache (Milestone 3)
`POST /api/v1/searches` searches the internal catalog and historical quotations, then (unless
`external=false`) asks the configured provider for external supplier candidates.

| Rule | Default |
|---|---|
| Supplier-discovery results are reused until | 24 h (`DISCOVERY_TTL_SECONDS`) |
| Availability evidence is valid for | 15 min (`AVAILABILITY_TTL_SECONDS`), cached separately |
| A failed provider call is not retried for | 60 s (`SEARCH_FAILURE_COOLDOWN_SECONDS`) |
| Manual refresh | bypasses cache and cooldown (10 s double-click guard) |

These are demo defaults, not freshness guarantees: a short TTL does not prove live stock.
Every execution is kept as history. Viewing/reopening a search never calls a provider; opening a
page never triggers a live request. Cache keys include code, manufacturer, model, specification,
region, currency and provider, so different products (or demo vs live) never share an entry.

**Providers** (`SEARCH_PROVIDER=auto|demo|tavily|serper`): with no key, `auto` uses the demo
provider, whose FICTIONAL results are labeled "DEMO DATA" everywhere. Set `TAVILY_API_KEY` or
`SERPER_API_KEY` in `.env` for live web search. A configured live provider that fails shows its
error; it is never silently replaced by demo data. Live web-search results carry no structured
price, stock or supplier identity, so the app shows "price not reported" and
"Listing found; stock not verified" instead of guessing. The Tavily/Serper adapters are covered by
contract tests against recorded-shape fixtures only; they have not been run against the live APIs.

**Availability states**: *Available*/*Unavailable* only with an explicit evidence statement, its
source URL and a timestamp inside the validity window; older evidence becomes *Stale*; anything
else is *Unknown*. Listings, snippets and historical quotes are never treated as proof of stock.
Search results are untrusted text: stored and shown as text, never executed or followed, and links
to private/internal addresses are dropped.

## Sales layer (Milestone 4)
Customers → customer requests → quotations → documents, on the sales side of the same platform.
After pulling this change run `make migrate` (revision 0010) and `make seed` (adds the demo
customers/requests/quotations; idempotent).
- **Customer** records are contact data only: name (unique per organization after normalization),
  contact, email, phone, ISO country, preferred currency, notes. No order is created and nothing is
  sent to the customer by the platform.
- **Request lifecycle** is explicit and audited: `draft → open → sent → accepted/rejected → closed`,
  plus `cancelled`; each transition is a manual action and the version is the optimistic lock.
  References are `SR-<year>-NNNN` (minted under a per-organization lock; a custom reference is allowed).
- **Quotation content is immutable**: every change appends a revision (currency, dates, lines,
  terms, notes, server-computed total); revision 1 is never rewritten (database trigger). The quote
  moves `draft → ready → sent → accepted/rejected` (+ `expired`/`superseded`).
- **Permissions**: `customer.read/manage`, `customer_quote.read/manage`, and a separate
  `customer_quote.send` for the human approval that records the send. READY is a precondition for
  sending; "sent" is a recorded human statement, not an email.
- **Documents**: `GET /api/v1/customer-quotes/{id}/document?format=pdf|docx` renders the current
  revision from one canonical payload, named after the reference. The bundled Vazirmatn font (SIL
  OFL) is embedded in the PDF; the Word file carries `w:bidi`/`w:rtl` for Persian paragraphs/runs.
- Validity is enforced: a revision with `valid_until` in the past (or before `quoted_on`) is
  rejected, and READY/send are refused once the latest revision has expired.
- Browser acceptance: `e2e/sales.js` (needs Node + Playwright and a disposable stack — see the
  milestone report). 18/18 checks passed, including the Persian RTL PDF/DOCX.

## Authentication, sessions and upload scanning (Prompt 2 / A3-A4)
- **Real login**: OpenID Connect authorization code + PKCE against any standards-compliant provider
  (discovery + JWKS, asymmetric algorithms only, issuer/audience/expiry/nonce/state checked, JWKS
  rotation handled). The API is a backend-for-frontend: the browser only gets an opaque HttpOnly,
  SameSite=Lax cookie (`__Host-` prefixed and Secure in staging/production); identity-provider tokens
  are validated and discarded. State-changing calls need the session's `X-CSRF-Token` and a trusted
  `Origin`. Users must be **pre-provisioned** (no auto-creation); an email only claims an existing,
  unlinked account when the provider says it is verified. Details: `docs/prompt2-final-report.md`.
- **Local development without an identity provider**: leave `OIDC_ISSUER` unset; `DEV_AUTH_ENABLED=true`
  keeps the labelled `X-Dev-User` selector (loopback clients only). It is refused in staging/production
  and cannot be combined with OIDC.
- **Malware scanning**: ClamAV `clamd` adapter (`CLAMD_ADDRESS`). Files are scanned *before* they are
  stored or parsed; an infected file, a scanner error, timeout or malformed reply all reject the upload
  (fail closed). `CLAMD_ADDRESS` is mandatory in staging/production.
- Browser acceptance scripts: `e2e/` (see `docs/prompt2-deployment-checklist.md`).

## Staging / demo deployment

A single-VPS Docker Compose stack (Caddy TLS + HTTP Basic gate, bundled Dex OIDC provider, Postgres,
ClamAV, API and web UI) is documented in [docs/DEPLOYMENT-STAGING.md](docs/DEPLOYMENT-STAGING.md).
Local development keeps using `docker-compose.yml`; the staging stack is
`docker-compose.staging.yml` with its own project name and volumes. What was verified on the build
machine (and what still needs a real hostname) is in
[docs/milestone-staging-deployment-report.md](docs/milestone-staging-deployment-report.md).

## Production deployment

`docker-compose.prod.yml` is the hardening of the same topology: no demo password or static accounts,
Dex in its own Postgres database with its built-in local password database, a one-shot `migrate`
service the
API waits for, ClamAV, a dedicated `backups` volume, and `pg_dump` 16 in the API image. The full
runbook (secrets, DNS, first platform administrator, tenant/reset flows, backup/restore, upgrades,
troubleshooting) is [docs/DEPLOYMENT-PRODUCTION.md](docs/DEPLOYMENT-PRODUCTION.md).

## NOT production-ready (replace before real deployment)
- Local Dex sign-in is verified end-to-end, but connecting an **external/corporate** identity provider
  still needs a deployment-specific connector and a login test. See
  `docs/prompt2-final-report.md` for the open items.
- No rate limiting on login/upload, no organization-level user/role administration UI, and no WAF.
  TLS is terminated by Caddy in the production stack.
- Secrets come from `.env.production` only; use a secret manager in deployment.
- No real supplier communication, purchase orders or payments exist in this demo.

## Future requirements (planning only)
Supplier qualification, department policies, optional AI assistants and the multi-tenant SaaS
decision are recorded in [docs/architecture/future-requirements.md](docs/architecture/future-requirements.md).
None of it is implemented; each item needs explicit milestone approval.


## Platform administrators (operator CLI)

Platform administrators are independent of any organization and can only manage organization
lifecycle (provision, suspend, activate, recover an organization administrator). They are created
only here, never through the API or an identity-provider claim; every change is audited.

```bash
.venv/bin/python -m procurement.platform_cli grant ops@example.com --display-name "Ops"
.venv/bin/python -m procurement.platform_cli set-password ops@example.com --generate
.venv/bin/python -m procurement.platform_cli revoke ops@example.com
.venv/bin/python -m procurement.platform_cli list
```

`set-password` is the bootstrap path for a fresh deployment: it writes the bcrypt hash into the
bundled Dex password table (`DEX_PASSWORD_DB_URL`) and prints a generated password once. Without
that setting it refuses to run, and the API reports `CAPABILITY_DISABLED` for password operations.
=======
# Purchase-Assistant
>>>>>>> 26033c3d2a01d8003b7f3292162010ca3352f032
