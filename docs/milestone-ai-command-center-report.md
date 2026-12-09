# Milestone report — AI command center (`/assistant`)

STORY-01 closes the intelligence phase: one page where a buyer can *ask* about the business and see
what needs attention, with every sentence traceable to a stored row. The answer layer is grounded by
construction — deterministic SQL/Decimal code builds the facts (counts, alert board, price spreads,
an attachment's own detection) and a model may only phrase them. With no provider configured the page
still works: it returns the same facts as a deterministic digest and says so.

## 1. Implemented

- `POST /api/v1/assistant/chat` (`src/procurement/api/assistant.py`) — one question, no attachment.
  Takes `within_days` (query, 1…60, default 7) so the answer uses the *same* window the alerts
  board shows.
- `POST /api/v1/assistant/chat/file` — the same question with one attached document. The upload goes
  through the existing detection pipeline (`ImportService.detect`), so `415`/`413`/`422` and the
  permission check behave exactly like every other upload, and **nothing is stored**: no
  `ImportJob`, no `Product`, no `SourceDocument`. The reading comes back as `attachment` in the
  reply, marked preview-only.
- `GET /api/v1/alerts` (`src/procurement/api/alerts.py`) — the deterministic board: `within_days`,
  `counts` per severity, and `items` with `kind`, `severity`, `href`, the stored `due_on`,
  `days_remaining` (due dates) or `age_days` (ageing), the stored `amount`, and a one-line
  `message`.
- Grounding lives in `src/procurement/services/assistant/`:
  `context.py` builds the bundle (dashboard counts, alerts, price spreads, attachment),
  `prompt.py` holds the versioned prompt + JSON schema, `service.py` meters the call, validates the
  model's JSON, discards an unusable reply and falls back to the digest. `trace`
  (`provider`/`model`/`prompt_version`/`schema_version`/`outcome`) is always present, so an answer
  can never be mistaken for data.
- Reply shape (`src/procurement/schemas/assistant.py`): `answer`, `mode` (`ai` | `deterministic`),
  `grounded`, `notice`, `sources[]` (`alert` | `count` | `price_spread` | `attachment`, each with the
  page that proves it), `attachment`, `trace`.

## 2. Why the window is shared

The board and the chat both read `within_days` (client constants
`ALERTS_DEFAULT_WITHIN_DAYS = 7`, `ALERTS_MAX_WITHIN_DAYS = 60` mirror the server bounds, so the UI
cannot send a rejected value). Choosing 30 days widens the board *and* the context the model is
allowed to describe, so a card and an answer can never disagree about the horizon.

## 3. The frontend

`frontend/src/app/assistant/page.tsx`:

- A conversation: the question, then the answer with a `mode` badge (AI / deterministic), a
  grounded/not-grounded badge, the trace line (provider + model, or "no model was called"), the
  notice when the model could not be used, the attachment card, and the sources as links.
- A composer with quick prompts, a textarea (`maxLength` = the server's 2000), a `+` button that
  opens one file at a time (a chip shows the name and can be removed), and a clear button.
  Submitting with only a file asks the default attachment question instead of failing.
- The alerts board underneath: a `within_days` input (clamped 1…60), the severity counts, an
  "ask about these" shortcut that turns the board into a question, and a card per alert with its
  severity tone, reference, kind, stored date, amount and a link to act on it.
- All copy is in `messages.ts` / `messages.fa.ts` (`assistant.*`, `nav.assistant`); numbers, dates
  and amounts are localized through `localizeDigits`/`formatDate`/`formatAmount` with the
  organization's `number_format`, `date_format` and `time_zone`.
- `/assistant` is a real destination: `AppShell` gained a nav entry (gated on `catalog.read` like the
  dashboard, hidden when the role lacks it), the route is listed in `src/lib/access.ts`, and the
  dashboard header links to it.

## 4. What an answer may and may not say

`context.py` builds a bounded bundle from stored rows only — dashboard counts, the alert board for
the chosen window, price spreads, and (when a file was attached) its detection. `prompt.py` asks the
model to *phrase* those facts and returns JSON validated by `schemas/assistant.py`. A reply that
fails validation is discarded (`trace.outcome="rejected"`, tokens still metered) and the
deterministic digest is returned instead, so the user always gets an answer built from data. A
refusal (`"unavailable"`) is shown as the answer rather than replaced, and with no key configured
the digest is labelled `not_configured`. Every reply is audited with `action="assistant.chat"`; the
audit row records the outcome, the model and the token counts — **never the question text**.

## 5. Alerts are deterministic, not predictions

`services/alerts/service.py` derives one `AlertItem` per stored row that has a date or an age worth
attention: `rfq_no_quotes`, `rfq_due_soon`, `supplier_quote_expiring`, `supplier_quote_expired`,
`approval_aging`, `request_needs_review`, `customer_quote_expiring`, `customer_quote_expired`.
Severity comes from `due_severity(remaining)` / the ageing thresholds, never from a model. Each item
carries the stored `due_on`, `days_remaining` or `age_days`, the stored `amount`/`currency` of the
quotation, and the `href` of the page where the user can act — so a card is an entry point, not a
notification to be trusted blindly. `GET /api/v1/alerts` is read-only and scoped to what the caller
may read.

## 6. Tests

- `tests/integration/test_assistant.py` (10 tests): no key → deterministic digest with the
  dashboard's own counts; a due row described with its stored date and cited as an alert source; the
  exchange audited without the question; an unusable model reply discarded while its tokens are
  logged; a grounded answer returned with the facts that produced it; a refusal shown verbatim;
  tenant + permission scoping (`403` for a role without `catalog.read`); attaching a file reads it
  and imports nothing (no `ImportJob`, no `SourceDocument`); the upload is validated like every
  other upload; and the window the board shows is the window the answer uses (a row due in 20 days is
  outside the default week, inside `within_days=30`, and `0`/`61` are refused with `422`).
- `tests/integration/test_alerts.py` (7 tests): one per alert family, the counts, the window, and the
  read scoping.
- `tests/unit/test_assistant_context.py` (9) and `tests/unit/test_alert_rules.py` (6): the bundle
  bounds/prompt budget and the severity/date arithmetic.
- Frontend: `tests/i18n.test.mjs` includes the `assistant` section in its key-parity walk, and
  `tests/access.test.mjs` asserts `/assistant` needs `catalog.read` and no special capability.

## 7. Verification (this working tree)

| check | command | result |
| --- | --- | --- |
| lint | `.venv/bin/ruff check --no-cache src tests` | All checks passed |
| types | `.venv/bin/mypy --cache-dir=/tmp/mypycache src` | Success: no issues found in 168 source files |
| unit + assistant/alerts integration | `.venv/bin/pytest tests/integration/test_assistant.py tests/integration/test_alerts.py tests/unit` | 497 passed in 93s |
| integration smoke (app wiring, dashboard, tenancy) | `.venv/bin/pytest tests/integration/test_seed_dashboard.py tests/integration/test_health.py tests/integration/test_tenant_isolation.py` | 31 passed in 57s |
| frontend types | `tsc --noEmit` | exit 0 |
| frontend lint | `eslint src tests` | exit 0 |
| frontend tests | `node --test "tests/*.test.mjs"` | 59 passed |
| deployed page | `GET https://<domain>/assistant` | 200, route present in the running image |
| deployed API | `GET /api/v1/alerts`, `POST /api/v1/assistant/chat` | 401 without a session (dev auth is off in production), i.e. both routes are mounted |

`ruff format --check src tests` reports 13 files it would reformat (`api/auth.py`,
`legacy/parsers/*`, `models/ai.py`, …) — all untouched by this story, so they were left alone;
`ruff check`, which is what CI gates on, is clean.

The whole `tests/integration` suite (~30 minutes here, one database per test) was not run to
completion in this pass; the four runs above cover the new contract, the unit layer and the app
wiring the feature depends on.

### 7.1 Environment notes

- Tests need PostgreSQL:
  `TEST_DATABASE_ADMIN_URL=postgresql+asyncpg://procurement:test@localhost:55432/postgres` against the
  `tf-test-pg` container (`docker start tf-test-pg`, `pg_isready` says when it is up; stop it again
  after the run). The suite creates and drops its own databases, so it takes ~1.5 minutes. Without it
  every integration test errors with `ConnectionRefusedError: ('127.0.0.1', 55432)` while the unit
  tests still pass — that is a missing database, not a broken build.
- The frontend image is built for the browser with `NEXT_PUBLIC_API_URL` baked in; changing the API
  origin means rebuilding the image, not just restarting it.
- On this host `node`/`npm` only exist inside containers, so the frontend checks were run in the
  pinned `node:22-alpine` image mounted over `frontend/`; that mount is read-only for the container
  user, so `tsc` needs `--incremental false` (otherwise it fails writing `tsconfig.tsbuildinfo`,
  `TS5033`).

## 8. Impact on a running development setup — action needed

- Rebuild the API image (new `within_days` query parameter, alerts/assistant wiring) and the
  frontend image (new `/assistant` route, nav entry, messages). Build them one at a time on a small
  host: the Next production build is the memory peak (~1.5 GB; it was the only step that needed
  headroom here).
- Both images were rebuilt and rolled out on this host, so the running `api` serves
  `within_days` and the running `frontend` ships `/assistant`; a fresh checkout still needs the two
  builds before the page appears.
- No migration and no new dependency: alerts and chat read existing tables and store nothing but the
  audit/usage rows the assistant already wrote.
- `docker compose --env-file .env.production -f docker-compose.prod.yml up -d api frontend` recreates
  `migrate` → `api` → `frontend` in order; no manual step is required.

## 9. Known limitations

- The answer is only as wide as the bundle: `MAX_PROMPT_CHARS` bounds the rows sent to the model, so
  a very busy tenant gets the top items of each family rather than all of them; the sources list
  names what was actually used.
- With no provider configured the page is fully usable but its prose is the deterministic digest, not
  a conversation: there is no multi-turn memory — each question is answered from fresh facts, and the
  on-screen conversation is a convenience that keeps prior answers visible.
- An attachment is *detected*, never imported, from the chat: the reply links to `/upload` and the
  user still confirms the mapping there.
- Alert severity thresholds are code constants (`due_severity`,
  `APPROVAL_*/REVIEW_*_AGE_DAYS`); they are not per-organization settings yet.
- `within_days` runs 1…60: a row due later than that cannot be surfaced by widening the window, only
  by opening it from its own page.


