# Milestone: upload → search (one grounded search per imported product)

The gap this closes: a reviewer confirmed an import, opened the comparison screen, and found the new
products sitting next to nothing. The web search that would have filled it in existed, but it lived
on `/discovery`, where every product name had to be typed again by hand. This milestone makes the
confirmation itself the trigger: one click on `/upload` searches the web for each product the file
created, and the offers come back on the same page.

## 1. Implemented

- **Endpoint** — `POST /api/v1/searches/from-import/{job_id}`, requiring `search.run` (the permission
  that may spend a provider call), scoped to the caller's organization.
  Body (`FromImportRequest`, `extra="forbid"`):
  - `mode: "free" | "paid" | null` — `null` means "the deployment default", the same rule a single
    search follows; an explicit value forces that engine.
  - `max_products: int = 5` (1…10) — the fan-out is one provider call per product, so it is bounded
    by design and the reviewer waits for a predictable few.
  - `external: bool = true` — turn the paid/keyless web lookup off and keep the search internal.

  Response (`FromImportOut`): the requested `mode`, `requested_external`, `searched`/`failed` counts,
  and one `FromImportItem` per product with that product's `search_id`, its own `search_mode`,
  `provider`, `mode` (`demo`/`live`), `notice`, `candidates` count, the best candidate
  (`top_supplier`, `top_price`, `top_currency`, `top_url`) and, if it failed, `error`.

- **Service** — `services/search/from_import.py::FromImportSearch`. It loads the import (must exist
  in the organization, must be `CONFIRMED`, otherwise `404`/`SEARCH_INVALID`), selects exactly the
  products whose `provenance["import_job_id"]` is that job (ordered by name, bounded by
  `max_products`), and calls the existing `SearchService.search(SearchInput(...))` once per product.
  No new search code path: caching, grounding, audit lines, history rows and the free/paid evidence
  rules are the ones a manual search already gets.

- **Frontend** — `/upload` gains a "Search the web for these products" card, shown once a job is
  confirmed and it created products: an engine selector (Automatic / Free / Paid) with the automatic
  default spelled out, a summary line ("Searched 3 of 3 products"), and one row per product with a
  `FREE ENGINE`/`PAID ENGINE` badge, the offer count, the best supplier and price, the source URL, a
  link to `/discovery?id=<search_id>` for the full result, and a per-product error line. Results are
  kept per job and dropped when a different file is opened, so a stale list can never be mistaken for
  the current import. New strings exist in both `messages.ts` and `messages.fa.ts`.

## 2. Why one search per product

A single merged query ("bolts, nuts, washers") returns offers for whatever the engine finds most
relevant to the concatenation, and every product then inherits the same candidates — worse evidence
than no evidence, because it looks specific. One search per product keeps what a manual search would
have produced: the candidate list belongs to that product, the cache entry is keyed on the product's
own query, and a reopened search on `/discovery` shows exactly what this automation showed.

The cost is proportional to the product count, which is why the fan-out is bounded (`max_products`,
1…10) instead of "all products in the file".


## 3. The free|paid rule

The endpoint does not invent its own engine choice: it passes `mode` through to
`SearchService.search`, which applies the deployment rule — an explicit `mode` wins, otherwise the
paid provider when a key is configured, otherwise the keyless free engine. `api/search.py` now builds
that pair once (`_providers`) for both the single-search and the from-import route, from
`app.state.search_provider` and the optional `app.state.free_search_provider`.

What each engine may claim is unchanged and matters more here, because the badge is now on screen:
a free run stores `search_mode="free"`, and the UI shows `FREE ENGINE` next to it, so a reviewer can
tell a keyless listing from a paid-provider result without opening the search. The response also
echoes `requested_external`, so a run with the web lookup switched off cannot look like "the web
found nothing".

## 4. A failed product never hides the others

Each product's search is its own unit of work: an `AppError` (quota exhausted, provider down, an
unusable query) is caught, the session is rolled back, and that product becomes a row with `error`
set — the remaining products are still searched. The summary counts `searched`/`failed` so the page
can say "Searched 2 of 3 products" instead of implying a clean run. The rollback is what keeps one
provider failure from poisoning the next product's inserts.

Import-level refusals stay loud, because there is nothing to report per product:
- the job is in another organization or does not exist → `404` (no probing other tenants' ids);
- the job is not `CONFIRMED` → `422 SEARCH_INVALID` ("only a confirmed import can be searched");
- a confirmed import that created no products → `404` with "this import created no products".

## 5. The AI "configured but unusable" notice

`/upload` showed the wrong reason when the AI was *configured* but could not be used. The detection
response only reported why the model was skipped when a runtime object existed, so a stored BYOK key
that fails to decrypt, or an exhausted allowance, produced a bare "read by rules" with no explanation
— an earlier `test_imports.py` assertion that a reason is reported failed on exactly this path.

`AiResolution` (services/ai/metering.py) now carries `configured: bool`, set on every resolution
path: a usable stored key (configured, no reason), a stored key that cannot be used (configured, with
the reason), and `platform_runtime()` for a deployment with no AI at all (not configured, no reason).
`services/imports/detect.py` now reports the reason when `resolution.configured` is true, instead of
when a runtime object happens to exist. A tenant with no AI configured still gets no reason — there is
no configuration to explain, and inventing an excuse would be noise.

## 6. Tests

- `tests/integration/test_search_from_import.py` (3 tests) — a contract-compliant fake provider pair
  (`fakelive` paid, `fakefree` keyless) is mounted on the app, so nothing reaches the network:
  - *one search per imported product*: a confirmed two-product catalog import fans out into two runs,
    each with its own `search_id`, `search_mode="paid"`, provider `fakelive`, one candidate, the
    supplier name, and a source URL on the fake's domain; `searched`/`failed` are `2`/`0`.
  - *bounded + explicit engine honoured*: `max_products=1` returns exactly the first product by name;
    `mode="free"` and `mode="paid"` each report the engine that actually answered; reopening a run by
    its `search_id` returns that run's own engine (`paid` stays `paid`, `free` stays `free`), i.e. the
    free run never borrows paid evidence; `external=false` reports `requested_external: false`, zero
    candidates and no `search_id`.
  - *refusals*: a viewer (no `search.run`) gets `403`; an unknown job `404 NOT_FOUND`; a genuine
    preview (unconfirmed) job from a *different* file `422 SEARCH_INVALID`.
- `frontend/tests/refetch-guard.test.mjs` — the landing page became a thin wrapper around
  `components/CommandCenter.tsx`, so the guard follows the component that fetches; it now checks both
  dependency-array spellings (inline effect body and named loader) and still requires
  `useMessagesRef()`. This is what stops the new `/upload` results panel from re-running searches on a
  language switch.
- Existing coverage that the automation leans on stays green unchanged: `test_search.py` (single

## 7. Verification (this working tree)

Numbers below are the snapshot taken at the end of that round; §10.7 has the current ones.

| check | command | result |
| --- | --- | --- |
| lint | `.venv/bin/ruff check --no-cache src tests` | All checks passed |
| types | `.venv/bin/mypy --cache-dir=/tmp/mypycache src` | Success: no issues found in 170 source files |
| unit suite | `.venv/bin/pytest tests/unit -q` | 500 passed in 31s |
| new integration | `.venv/bin/pytest tests/integration/test_search_from_import.py -q` | 3 passed in 35s |
| AI configuration paths | `.venv/bin/pytest tests/integration/test_ai_settings.py tests/integration/test_assistant.py -q` | 18 passed in 104s |
| **whole integration suite** | `.venv/bin/pytest tests/integration -q` | **454 passed, 2 skipped in 28m18s** |
| frontend types | `tsc --noEmit --incremental false` (node:22-alpine, `frontend/` mounted) | exit 0 |
| frontend tests | `node --test "tests/*.test.mjs"` | 59 passed |
| frontend production build | `next build` (in the image build) | compiled successfully; lint + type check clean; 25/25 static pages |
| deployed page | `GET https://tradeflow.meysamai.ir/upload` | 200, and the new button label is in the shipped chunk |
| deployed API | `POST /api/v1/searches/from-import/<uuid>` | 401 without a session (route mounted), present in `/openapi.json` |
| staging stack | rebuilt + rolled out; `GET https://staging.tradeflow.meysamai.ir/upload`, same `POST` | 401/401 behind the Basic gate; route present in the staging `/openapi.json`, new label in the staging bundle, data intact |

`ruff format --check src tests` still reports the same pre-existing files it would reformat
(`api/auth.py`, `legacy/parsers/*`, `models/ai.py`, …), none of them touched here; `ruff check`, which
is what CI gates on, is clean.

### 7.1 Environment notes

- The integration suite needs PostgreSQL and creates/drops a database per test module:
  `TEST_DATABASE_ADMIN_URL=postgresql+asyncpg://…@172.18.0.4:5432/postgres`, pointed at the staging
  Postgres container on this host (`docker start procurement-staging-postgres-1` first). Without it
  every integration test errors with `ConnectionRefusedError` while the unit tests still pass — that
  is a missing database, not a broken build.
- On this host `node`/`npm` exist only inside containers, so the frontend checks ran in the pinned
  `node:22-alpine` image with `frontend/` mounted; that mount is read-only for the container user, so
  `tsc` needs `--incremental false` (otherwise it fails writing `tsconfig.tsbuildinfo`, `TS5033`).
- The host has ~3.9 GB of RAM with swap, so the two images were built **one at a time**: the Next
  production build is the memory peak (~1.5 GB).
- The first `api` image build failed with
  `error sending request for url (https://pypi.org/simple/hatchling/) … client error (Connect)` while
  `uv` fetched its build backend. Egress from both the host and a bridge-network container was fine
  immediately after, and the identical rebuild succeeded — a transient registry/network blip, not a
  lock or Dockerfile problem.

## 8. Impact on a running deployment — action needed

- **Rebuild both images.** The API image ships the new route and service; the frontend image ships
  the `/upload` card, the engine selector and the new messages (the Persian strings are in the same
  bundle, so a language switch needs no separate step).
- **No migration and no new dependency.** The feature reads `products.provenance`, `searches` and
  `search_candidates` — all existing tables — and writes only the same search/audit rows a manual
  search writes. `alembic current` is unchanged.
- **Permissions:** no new permission. The endpoint requires `search.run`, which the roles that could
  already trigger a search hold; a viewer gets `403` by design.
- **Free engine:** `app.state.free_search_provider` is optional. Where the deployment configured a
  keyless provider, "Automatic" can fall back to it and the row is badged `FREE ENGINE`; where it is
  absent, an `Automatic` run with no paid key fails per product with the existing provider-unavailable
  message rather than pretending to have searched.
- Both stacks on this host were rebuilt and rolled out (`procurement-production` and
  `procurement-staging`): `docker compose … up -d api frontend` recreates `migrate` → `api` →
  `frontend` in order and waits for the API healthcheck. Nothing else needs restarting.

### 8.1 One staging wrinkle worth remembering

Rolling out staging recreated its `postgres` container and the API then failed its healthcheck with
`password authentication failed for user "procurement_stg"`. The volume was fine (5 users, 14 products
intact) — the cause was *rotation drift*: `POSTGRES_PASSWORD` in `.env.staging` had been changed after
the `pgdata` volume was initialised, so the container's environment carried the new password while
the stored role password was still the old one. Compose re-reading the env file on recreate is what
surfaced it; nothing in this milestone caused it.

The fix is one statement inside the container (local connections are trusted, so no password is
needed):

```bash
docker exec procurement-staging-postgres-1 \
  psql -U procurement_stg -d procurement_staging \
  -c "ALTER USER procurement_stg WITH PASSWORD '<value from .env.staging>'"
```

After that, `up -d api frontend` reached `migrate` → `api healthy` → `frontend healthy`. Rotating that
password again means repeating the `ALTER USER` (or resetting the stack), because an existing volume
keeps its original role password.

## 9. Known limitations

- **On demand, not automatic.** The search runs when the reviewer clicks the card; it is deliberately
  not fired from the import confirmation itself, because a confirmation would then spend provider
  calls (and money) without the person who confirmed the file asking for it. Wiring it into the
  confirmation job is a follow-up, and it would need a per-organization switch.
  (Superseded by §10: the confirmation now schedules discovery itself, bounded and behind its own
  switch.)
- **Bounded fan-out.** `max_products` is capped at 10: a 200-line import cannot search every product
  in one call. The rest are one click away on `/discovery`, and the page does not pretend otherwise.
- **Top candidate only.** Each row shows the best candidate (name, price, currency, URL). Judging the
  whole candidate list, comparing offers across products, and turning an offer into a quotation still
  happen on the search/comparison screens — this page is a landing strip, not a matrix.
- **Best candidate is the stored first candidate**, i.e. the provider's own ordering, not a scored
  pick: there is no ranking beyond what the provider returned.
- **A slow provider slows the whole page.** The per-product searches run sequentially in one request;
  with `max_products=10` and a slow engine the request can take tens of seconds. It is bounded, not
  parallel, which keeps provider rate limits and the audit trail simple.
- **The comparison matrix itself is unchanged.** Supplier/Quotation/Candidate enrichment (payment
  terms, Incoterms, lead time columns) is not part of this milestone; the upload page links into the
  existing screens instead. (Superseded by §10, which adds the supplier record and Incoterms columns.)

## 10. Follow-up round: automatic discovery, AI free search, supplier terms

This round closed three things the first cut left open: discovery now starts by itself after a
confirmation, the keyless free engine is the AI one (DuckDuckGo's endpoint blocks datacentre traffic),
and the comparison matrix shows who the supplier is, not only what they quoted.

### 10.1 The bug that made the free path look dead

`build_free_provider` (`services/search/providers/factory.py`) only tried the AI provider when
`SEARCH_FREE_ENGINE` was exactly `"ai"`, or when the environment was non-strict. The default is
`"auto"`, so in staging and production — the two strict environments — `"auto"` fell through to
`DuckDuckGoProvider`, which strict mode then refuses to build (a datacentre IP is answered with an
anomaly page). Net result: **no free provider at all**, even with a perfectly good `AI_API_KEY`, and
every run reporting "no free engine configured" while the configuration looked correct.

The fix is small and deliberate: `"auto"` and `"ai"` both try `ai_web_provider` in *every*
environment; DuckDuckGo remains only as a non-strict fallback; strict plus no AI key returns `None`,
which the UI already renders as a setup notice rather than as a doomed scrape.

The regression test is at the factory level, not the settings level, on purpose: every environment
assertion already passed while production was broken.
`tests/unit/test_search_ai_provider.py::test_staging_and_production_use_ai_discovery_for_the_default_free_engine`
parametrises `auto` × `ai` over staging × production and requires an `AiWebProvider` that reports
`configured is True` and `is_demo is False`.

### 10.2 Proof from the deployed containers

The provider resolution was read from the running containers, with no test doubles involved:

```text
env production engine auto free AiWebProvider configured True demo False paid unconfigured
env staging    engine auto free None           (no AI_API_KEY in .env.staging: correct, see 10.3)
```

A live query against the production AI key (`ProviderQuery("stainless steel hex bolt M10 supplier")`)
returned three suggestions, and this is the important part — what the model is allowed to return:

```text
engine: ai-web configured: True demo: False   count: 3
{"supplier_name": "Fastenal",      "source_url": "https://www.fastenal.com",   "price": null,
 "raw_keys": ["confidence", "rank", "reason", "verification"]}
{"supplier_name": "McMaster-Carr", "source_url": "https://www.mcmaster.com",   "price": null,
 "raw_keys": ["confidence", "rank", "reason", "verification"]}
{"supplier_name": "Grainger",      "source_url": "https://www.grainger.com",   "price": null,
 "raw_keys": ["confidence", "rank", "reason", "verification"]}
```

No price, no MOQ, no stock: the listing contract (`extra="forbid"`) turns a model that volunteers a
price into `PROVIDER_BAD_RESPONSE` instead of a candidate. The four `raw` keys are the whole schema,
and the UI is built on `verification == "ai_suggested"` plus `confidence`.

### 10.3 A staging env var that never existed

`.env.staging` set `PRODUCTION_DOMAIN`, but both `docker-compose.staging.yml` and the staging Caddyfile
read `STAGING_DOMAIN`. The missing value interpolated as the empty string, so the "staging" stack was
rendering `PUBLIC_API_URL=https://` and `CORS_ORIGINS=["https://"]` — a URL with no host. It never
showed up as a crash, which is why it survived: the Basic-auth gate answered first. `STAGING_DOMAIN`
is now set explicitly, with a comment saying where it is read. The rebuilt staging API now reports
`PUBLIC_API_URL=https://staging.tradeflow.meysamai.ir` and
`CORS_ORIGINS=["https://staging.tradeflow.meysamai.ir"]`.

### 10.4 Discovery starts itself after a confirmation

`POST /api/v1/imports/{id}/confirm` and `/detect/commit` now schedule
`services/search/auto.py::discover_after_import` as a `BackgroundTasks` job *after* the commit, so

- the confirmation response never waits for the web, and a provider failure cannot fail an import
  (both `AppError` and a bare exception are logged, never re-raised);
- the job re-checks `search.run` instead of trusting the request that scheduled it — it outlives that
  request, and a run can spend provider money;
- it is bounded by `SEARCH_AUTO_DISCOVER_MAX_PRODUCTS` (clamped to 1…10) and switched off entirely by
  `SEARCH_AUTO_DISCOVER_ON_IMPORT=false`;
- it goes through `FromImportSearch`, i.e. the same service, cache rows, audit lines and engine rules a
  member gets by clicking, so an automatic run and a manual one are indistinguishable downstream.

### 10.5 Supplier standing and delivery terms in the matrix

`suppliers` gained `credit_rating`, `payment_terms` and `incoterms` (migration
`0014_supplier_terms.py`, with a CHECK limiting the rule to EXW/FOB/CIF/DPU). The comparison engine
copies them into `EntryResult.supplier_terms` purely for display — `SupplierTerms` has no scoring
input, and `test_supplier_standing_is_shown_but_never_scored` pins that: a trusted supplier with an
A+ rating and Net 30 terms still ranks *behind* the cheaper, unknown one.

Quotation Incoterms are separate and shown verbatim: `SourceValues.incoterms` is canonicalised from
the quote itself (`"FOB Shanghai"` → `FOB`), never borrowed from the supplier record, and an
unsupported rule (`DDP`) stays blank with an `INCOTERMS_NOT_PROVIDED` flag rather than being guessed.
On the frontend, `components/ResultGroups.tsx` gained a terms sub-line for the quote rule and a
`colRecord` column (trust badge, credit rating, payment terms, on-file Incoterms) with a footer
explaining that the record is context and not a criterion.

The same record reaches discovery: `KnownSupplierOut` now carries `payment_terms` and `incoterms`
alongside `is_trusted`/`credit_rating`, so a listing that matches a supplier on file shows standing,
credit rating and the terms on file under the row. It is still only shown for an exact normalized
name match — a near miss gets no record at all, which
`test_known_supplier_name_is_recognised_but_status_is_the_catalogs` asserts both ways.

### 10.6 An AI suggestion never looks like a search result

`CandidateOut.verification` (`provider_listing` | `ai_suggested`) and `confidence`
(`high` | `medium` | `low` | null) are derived in `services/search/service.py` by two small pure
helpers, `candidate_verification` and `candidate_confidence`, and tested in
`tests/unit/test_search_logic.py`:

- exactly the label `ai_suggested` flips the badge; a near miss (`AI_SUGGESTED`) or a stray value
  elsewhere in `raw` cannot invent a third category;
- confidence is one of three words or `None` — `0.9` and `"certain"` both become `None` rather than
  being shown as a claim the provider never made.

`/discovery` renders the badge with `data-verification` (amber for `ai_suggested`), shows the
confidence next to it and an amber hint above the group: a suggestion is a lead to open, not evidence.

### 10.7 Verification (this round)

| check | command | result |
| --- | --- | --- |
| lint | `.venv/bin/ruff check --no-cache src tests` | All checks passed |
| format (touched files) | `RUFF_CACHE_DIR=/tmp/ruffcache ruff format --diff <4 files>` | 4 files already formatted |
| types | `.venv/bin/mypy --cache-dir=/tmp/mypy_cache` (`strict`, `files = src, scripts`) | Success: no issues found in 173 source files |
| unit suite | `.venv/bin/python -m pytest tests/unit -q` | 532 passed in 43s |
| integration suite | `.venv/bin/pytest tests/integration/{test_comparison,test_search,test_search_from_import,test_imports}.py -q` (real Postgres) | 80 passed in 5m57s |
| new factory test | `test_staging_and_production_use_ai_discovery_for_the_default_free_engine` | passed as part of the unit suite |
| deployed resolution | `docker exec … build_providers(Settings())` on both API containers | production `free=AiWebProvider configured=True`; staging `free=None` (no key) |
| deployed schema | `/openapi.json` inside the production container | `CandidateOut` has `verification`/`confidence`/`known_supplier`; `EntryResult` has `supplier_terms`; `SupplierTerms` = `is_trusted`/`credit_rating`/`payment_terms`/`incoterms` |
| live AI query | `/tmp/ai_smoke.py` in the production container | 3 suggestions, `price: null`, `raw` keys exactly `confidence`/`rank`/`reason`/`verification` |
| containers | `docker ps` | production and staging `api`/`frontend` rebuilt and `healthy`; `GET https://tradeflow.meysamai.ir/health` → 200 |
| frontend types | `tsc --noEmit --incremental false` (node:22-alpine, `frontend/` mounted) | exit 0 |
| frontend lint | `eslint .` (same image) | exit 0, no output |
| frontend tests | `node --test "tests/*.test.mjs"` | 59 passed |
| discovery record (re-check) | `pytest tests/integration/test_search.py -q` after `KnownSupplierOut` gained `payment_terms`/`incoterms` | 25 passed in 2m55s |
| discovery record deployed | `KnownSupplierOut.model_fields` inside each API container | `credit_rating id incoterms is_trusted name payment_terms status` on both stacks; staging `/health` 200 inside the container (the edge answers 401 by design, behind the staging basic-auth gate) |

Both databases are on `0014 (head)` (`alembic current` in each API container), so the supplier columns
are live on both stacks.

### 10.8 What a deployment has to do

- **Rebuild both images** — the API for the factory fix and the new columns, the frontend for the
  record column, the Incoterms sub-line and the verification badges.
- **Run the migration** (`alembic upgrade head`, which the `migrate` service already does): it only
  adds three nullable columns to `suppliers` plus a CHECK; existing rows are untouched.
- **`AI_API_KEY` (plus `AI_MODEL`) is what turns the free engine on.** With no key, `build_providers`
  returns `free=None` and the UI shows the setup notice — this is the case on staging today, where no
  AI key is configured, so staging demonstrates the notice rather than a live AI search. Production
  has the key and resolves to `AiWebProvider`.
- `SEARCH_FREE_ENGINE` can stay unset (`auto`): the default now means "AI, and only AI, in a strict
  environment". `SEARCH_AUTO_DISCOVER_ON_IMPORT` / `SEARCH_AUTO_DISCOVER_MAX_PRODUCTS` control the
  post-import run and need no change to be enabled (defaults: on, bounded).

### 10.9 What this round still does not do

- **No supplier edit surface.** `SupplierCreate` accepts `credit_rating`, `payment_terms` and
  `incoterms`, but there is no supplier create/update endpoint or screen in this codebase yet, so a
  live tenant fills those columns through onboarding/seed or not at all. The matrix shows whatever is
  on the record and prints "not provided" otherwise; it never infers a rating from a quote.
- **An AI row is a lead, not an offer.** The suggestions carry a name and a URL and nothing else. A
  buyer still has to open the site, get a quotation and record it — that is why the badge and the
  amber hint exist.
- **Discovery is per product and sequential.** The automatic run after a confirmation is bounded to 10
  products and one provider call each, so a large import is still partly manual.
