# Milestone report — Sales layer (M4): customer → request → quotation → document

Branch `feature/rfq-lifecycle` (continues the RFQ lifecycle, admin/comparison/approval work). **Nothing pushed or deployed.**
Status words: IMPLEMENTED · TESTED (automated, real PostgreSQL) · VERIFIED IN BROWSER (real Chromium, disposable stack) · NOT VERIFIED.

## 1. Implemented

| Area | Status |
|---|---|
| `Customer` records: name (unique per organization after normalization), contact, email, phone, ISO country, preferred currency, notes. Contact data only — no order, no email is sent | IMPLEMENTED · TESTED · VERIFIED IN BROWSER |
| `SalesRequest` (customer request / deal): reference, title, description, origin (`email`/`manual`/`internal`), currency, explicit lifecycle | IMPLEMENTED · TESTED · VERIFIED IN BROWSER |
| Explicit lifecycle `draft → open → sent → accepted/rejected → closed`, plus `cancelled`; transition table in code, optimistic lock on `version`, every transition audited | IMPLEMENTED · TESTED · VERIFIED IN BROWSER |
| `CustomerQuote` whose content lives in **immutable revisions** (currency, quoted on, valid until, lines, terms, notes, server-computed total); revision numbers per quote | IMPLEMENTED · TESTED (trigger-checked) · VERIFIED IN BROWSER |
| Quotation status `draft → ready → sent → accepted/rejected`, plus `expired`/`superseded`; READY is a separate human step and a precondition for sending | IMPLEMENTED · TESTED · VERIFIED IN BROWSER |
| Numbering: `SR-<year>-NNNN` minted under an organization row lock, only numeric suffixes count; a user may supply their own reference | IMPLEMENTED · TESTED |
| Documents: quotation rendered from the same revision payload as PDF (`reportlab`) and Word (`.docx`, `python-docx`), named after the reference | IMPLEMENTED · TESTED · VERIFIED IN BROWSER |
| Persian/RTL documents: bundled Vazirmatn (SIL OFL 1.1) embedded in the PDF, Arabic-script shaping + bidi; DOCX carries `w:bidi`/`w:rtl` on paragraphs and runs | IMPLEMENTED · TESTED · VERIFIED IN BROWSER |
| UI: Customers, Sales requests (list + detail/form), Quotation detail with revision history, READY/send/accept/close actions, download menu; English/LTR and Persian/RTL | IMPLEMENTED · VERIFIED IN BROWSER |
| Permissions: `customer.read/manage`, `customer_quote.read/manage`, `customer_quote.send` (separate approval permission); role catalogue and demo roles updated | IMPLEMENTED · TESTED · VERIFIED IN BROWSER |
| Demo data: three customers (one Persian-language), three requests (`SR-2026-0201..0203`) and three quotations (`CQ-2026-0301..0303`, one Persian sent quotation) | IMPLEMENTED · TESTED |

### Key design decisions
* **The request is the case, the quotation is the document.** A request can be answered by one quotation; the quotation's commercial content is append-only. Revision 1 stays byte-for-byte as recorded; a change appends revision 2 and makes revision 1 immutable at database level (trigger). Totals are computed on the server from the submitted lines — the client never supplies a total.
* **Sending is a human approval, not a side effect.** `customer_quote.manage` may prepare and mark READY; `customer_quote.send` is required to record the send. Both the request and the quotation move to `sent` in one transaction, and the request must be `open` with a `ready` quotation.
* **Nothing contacts the customer.** No email, no external call. "Sent" is a recorded human statement, exactly like the approval milestone: the platform records decisions, it does not make them.
* **Validity is enforced where it matters.** A new revision with `valid_until` in the past, or before `quoted_on`, is rejected by the schema; the service additionally refuses READY/send once the latest revision has expired.
* **Reference numbering is per organization and year**, serialized with `SELECT … FOR UPDATE` on the organization row, and tolerant of hand-entered references that merely start with the prefix (`int()` is only applied to numeric suffixes).
* **One template, two renderers.** `build_quote_document()` produces the canonical, schema-versioned payload (organization, customer, reference, currency, total, dates, lines, terms, notes); the PDF and DOCX renderers consume only that payload, so the two files can never disagree. Per-line values are strings from the stored payload; no currency conversion or mixing.

## 2. Migration & data model
* `migrations/versions/0010_sales.py`: `customers`, `sales_requests`, `customer_quotes`, `customer_quote_revisions` (unique `(customer_quote_id, revision_number)`, unique `(organization_id, reference)`), plus the immutability trigger on revisions. Round-trip checked in `tests/integration/test_migrations.py`.
* Tenant isolation is on every query (`organization_id` from the principal's active organization); foreign keys are organization-scoped, so a customer or request from another tenant cannot be attached.
* Demo rows are marked `is_demo` and seeded from fixed ids (`sid(...)`), so re-seeding is idempotent. The seed guard checks the **demo customer id**, not "any customer exists", so a pilot database that already has real customers still receives the demo sales rows once (`_top_up_sales`).

## 3. API surface (`src/procurement/api/sales.py`)
`GET/POST /api/v1/customers`, `GET/PUT /api/v1/customers/{id}`,
`GET/POST /api/v1/sales-requests`, `GET/PUT /api/v1/sales-requests/{id}`, `POST /api/v1/sales-requests/{id}/{action}` (`submit|send|accept|reject|cancel|close`),
`POST /api/v1/customer-quotes`, `GET /api/v1/customer-quotes/{id}`, `POST /api/v1/customer-quotes/{id}/revisions`, `POST /api/v1/customer-quotes/{id}/ready`,
`GET /api/v1/customer-quotes/{id}/document?format=pdf|docx` (PDF inline, Word as attachment).
`allowed_actions` on request and quotation responses drive the UI, so the browser never offers an action the API would refuse.

## 4. Documents
* **PDF**: A4, organization/customer block, reference, dates, line table, total, terms and notes; bundled Vazirmatn embedded so Persian text renders identically on a machine without the font installed. Helvetica fallback if the assets cannot be read — the export never fails because of a font problem.
* **DOCX**: same template data; RTL paragraphs get `w:bidi`, runs get `w:rtl` (raw OOXML, since python-docx has no API for these), and the font is set to the bundled family name for Arabic-script runs.
* Filenames derive from the reference (`CQ-2026-0303.pdf`, `.docx`), which the browser acceptance asserts.

## 5. Tests

| Suite | Result |
|---|---|
| `pytest tests/integration/test_sales.py` (real PostgreSQL, two tenants) | 2 passed |
| `pytest tests/unit/test_sales_domain.py test_sales_documents.py test_sales_schemas.py` | 14 passed |
| `pytest` (whole backend suite) | 721 passed, 2 skipped (10:53) |
| `npm test` (frontend, 39 tests incl. i18n parity + sales download) | 39 passed |
| `npm run lint`, `npm run typecheck` | clean |
| `ruff check .`, `mypy` | clean |
| `e2e/sales.js` on a disposable stack (real Chromium) | **18/18 checks passed** |

### Browser acceptance list (M4)
Run `e2e/sales.js`; each line is one assertion group in the script.

| # | Acceptance | Result |
|---|---|---|
| 1 | An authorized user sees Sales/Customers navigation and the seeded sales data (`SR-2026-0201`, `Pump overhaul kits`, Northgate, status `open`) | PASS |
| 2 | A customer is created once and stored as a contact record only (count in DB = 1) | PASS |
| 3 | A draft request gets its own `SR-` reference, the chosen customer, and no quotation | PASS |
| 4 | Submitting opens the request and is audited (`sales.status_changed` in `audit_logs`), nothing is sent to the customer | PASS |
| 5 | The quotation stores a first revision and the **server** owns the totals (`46.0000`) | PASS |
| 6 | A validity date in the past is refused and no revision is written | PASS |
| 7 | A revision is appended; revision 1 and its total stay untouched (`46.0000,60.0000`) | PASS |
| 8 | A viewer reads the quotation and downloads it, but gets no READY/revise controls | PASS |
| 9 | A buyer marks the quotation READY; the buyer may prepare but not send (no send action, request stays `open`) | PASS |
| 10 | Sending needs `customer_quote.send`; it marks quotation **and** request `sent` | PASS |
| 11 | Acceptance marks the sent quotation accepted, then the request can be closed | PASS |
| 12 | The Persian seeded quotation shows its RTL text in the browser; its PDF embeds the Arabic-script font and its DOCX marks paragraphs/runs RTL | PASS |
| 13 | An unauthenticated visitor is sent to sign in and never shown the quotation | PASS |

Checks 8, 9 and 10 each contain a second assertion group (viewer download, permission boundary, PDF/Word content), and check 12 asserts the Persian document three ways; the script therefore prints 18 PASS lines for the 13-item list.

## 6. Running the browser acceptance yourself

```bash
# terminal 1 — disposable stack: throw-away DB, test IdP, API and a production-built frontend
.venv/bin/python -m tests.support.e2e_stack --work /tmp/e2e
# prints: READY db=e2e_xxxxxxxx idp=… api=… web=…

# terminal 2 — Node 20 + Playwright (not a project dependency; install once)
#   npm install --prefix /tmp/pw playwright
#   /tmp/pw/node_modules/.bin/playwright install chromium
PLAYWRIGHT_MODULE=/tmp/pw/node_modules/playwright \
E2E_DB=<db name printed above> \
node e2e/sales.js
```

`e2e/lib.js` signs in through the test provider and reads server-side truth from PostgreSQL with `docker exec <container> psql -U <user> -d $E2E_DB`; override `E2E_DB_CONTAINER` / `E2E_DB_USER` when your compose project uses different names. `E2E_SHOTS=<dir>` saves screenshots, `E2E_WORK=<dir>` keeps the downloaded documents. **Never point `E2E_DB` at a real database**: the script creates customers and requests and reads counts. The stack builds the frontend from a copy, so the running `make web`/`npm run dev` is not disturbed (ports 5200/5201/3201).

Node is **not** a project dependency; the frontend's own `npm run build` (used by the disposable stack) needs it, and so does the browser suite. The backend and the document renderers do not.

## 7. Verification notes
* The full backend suite (unit + integration, real PostgreSQL, plugin autoload disabled, exactly what `make test` runs) was green after these changes: **721 passed, 2 skipped in 10:53**. `ruff check .` and `mypy` (138 files) are clean; the frontend lints, type-checks and passes its 39 tests.
* Mutation-style checks during development: removing the READY precondition, weakening the `customer_quote.send` check, or dropping the numeric-suffix filter in `_next_reference` each made the matching test or browser check fail.
* The disposable stack is destroyed with `Ctrl-C`; it never touches the development database.

## 8. Impact on your running development setup — action needed
* The API now registers the `sales` tables, so the development database must be migrated: `make migrate && make seed`.
* The seed is idempotent and also tops up organizations seeded before M4 (`_top_up_sales`), adding the demo customers/requests/quotations once. Real, hand-entered customers do not suppress the demo data (the guard checks the demo ids), and re-running the seed does not duplicate it.
* Role bundles changed: `category_manager` and `procurement_manager` gained `customer_quote.send`; `buyer` gained `customer.read/manage` + `customer_quote.read/manage` (no send); `viewer` gained `customer.read` + `customer_quote.read`; the department-requester, finance, quality and supplier-manager templates gained read access to customers/quotations. Existing organizations pick the permissions up via `_top_up_permissions`.
* No new environment variables are required. `reportlab`, `python-docx`, `arabic-reshaper` and `python-bidi` are runtime dependencies in `pyproject.toml`; the font assets ship inside the package (`src/procurement/assets/fonts`, OFL licence included).

## 9. Known limitations
* "Sending" records a human action; there is no email transport yet. That is M5 and requires the employer's answer on Microsoft 365 vs Gmail (F5).
* No quotation template editor: one fixed template per organization (organization name comes from the organization record; logo, bank details and Incoterms are not configurable yet, and Incoterms are an open question, E6). No organization address/tax identifiers exist in the model.
* Per-line discounts, taxes and freight are not separate fields; a total is the sum of quantity × unit price. Currency conversion is deliberately absent (currencies are never mixed).
* One quotation per request is exposed in the UI (the model allows more). Expired quotations are detected (`expired`) but no background job sweeps them.
* No notification on READY, no customer portal, no e-signature, and the customer's original email/photo/Word/PDF is not ingested yet — that belongs to the email channel/OCR work.
* No rate limiting on the sales endpoints (pre-existing gap, shared with the rest of the API).
* The Persian translations are my own and should be reviewed by a native speaker.
* The browser suite needs a local Node + Playwright + Chromium download (see §6). Live login against a real identity provider is **NOT VERIFIED** — only the isolated test provider is used.

## 10. Readiness for the next milestone
M4 is complete and pilot-ready for the loop "receive request → prepare quotation → human approval → send → record the customer's answer", with Word/PDF output including Persian RTL. M5 (email channel + AI email assistant) can start once the employer answers F5 (Microsoft 365 vs Gmail) and F7/G4 (customer-data handling and LLM/DPA approval). Phase B (Document Extraction Engine) has **not** been started and still awaits explicit approval.
