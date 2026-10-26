# Milestone report — Quotation Management & Intake

Branch `feature/quotation-management` (from `feature/admin-comparison-approval`). Not pushed or deployed.

## Architecture findings
* `Quote` (one per inquiry+supplier) and immutable `QuoteRevision` (DB trigger) already held currency, total, lead time, validity, source document and a JSONB payload. Comparison already pinned exact revisions, grouped by currency and flagged expired/blocked/incomplete. These were reused; no new table.
* `HistoricalQuote` (product price history) is untouched and unrelated.
* Missing: a quotation reference, the quotation date, any quotation API/permission/UI, and a quotation-shaped import (the existing import is product-centric). No Inquiry/RFQ creation feature exists (see limitations).

## Migration 0008 (additive, reversible)
* `quotes.quotation_reference` (nullable, non-blank CHECK), unique per (organization, supplier, lower(reference)) via partial index.
* `quote_revisions.quoted_on` (nullable) + CHECK `valid_until >= quoted_on`.
* Legacy rows keep NULLs. Round-trip tested (legacy quotes survive upgrade and downgrade; schema matches models). **The user's dev database is NOT migrated**: run `make migrate` before using the new API against it. Until then the hot-reloading dev API will error on the new columns.
* New permissions `quote.read`, `quote.manage` are in the catalogue; role templates (Buyer, Procurement Manager read+manage; every read role gets `quote.read`) and the demo seed use them. `sync_role_templates` extends existing orgs when run.

## Validation rules (`services/quotation/domain.py`, shared by manual entry and import)
Decimal only; line total = quantity x price rounded half-even to 4 places; quotation total = exact sum of lines; a supplied total or line total that differs is rejected, never corrected; extra precision is rejected, not rounded; explicit ISO currency required (no default, no conversion); lines must exist on the RFQ and be unique; quote date not in the future; validity not before quote date; blocked supplier / closed request refused; one quotation per supplier+request; reference unique per supplier, immutable. Quantity/unit differences from the request, partial line coverage, unapproved supplier, missing lead time/terms are shown as warnings, never hidden or filled in.

## Workflows
* **Manual**: `POST /api/v1/quotations`, `POST /{id}/revisions` (requires `expected_revision` and a reason; row-locked; identical content refused), `GET` list/detail/options. Status stays `received`; no approval, no PO.
* **Import**: `/api/v1/quotation-imports` (template, upload, preview with mapping, confirm, cancel). Reuses upload limits, signature check, malware scan, private storage, source-document dedup and job lifecycle; product import endpoints now ignore quotation jobs. Quotation grouped by request+supplier+reference; any invalid row rejects its whole quotation; suppliers never created/merged; same reference + changed terms = new revision (needs acknowledgement); identical content = skipped; confirm is bound to a plan fingerprint (stale preview refused), serialized by an advisory lock, all-or-nothing, idempotent. Original rows and file link kept in the revision payload/`source_document_id`. Template: `docs/quotation-import.md`.
* **Comparison**: shows quotation reference/date; revisions stay pinned (explicit refresh only); new flags `partial_line_coverage` (incomplete: not scored, not recommendable), quantity/unit differs. Currencies stay separate.

## Tests
| Suite | Result |
|---|---|
| Backend (real PostgreSQL) | 660 passed, 2 skipped (previously 563 + 2 skipped) |
| ruff, ruff format, mypy | clean |
| Frontend unit (`npm test`) | 26 passed (was 19), tsc and eslint clean |
| Browser `e2e/quotations.js` (new) | 30/30 |
| Browser approval / admin / navigation / auth regression | 22/22, 26/26, 8/8, 18/18 |
| Browser `e2e/workflow.js` | NOT RUN: needs a ClamAV daemon whose signature download needs network, unavailable here |

New backend tests cover tenant isolation, role permissions, supplier eligibility, immutability (including raw SQL UPDATE/DELETE), duplicate files, content-level duplicates, concurrent creation/revision/confirmation, monetary precision, currency separation, audit events, stale previews and Comparison regressions.

## Known limitations
* No RFQ/Inquiry creation UI or API; browser step 1 uses a seeded RFQ.
* Only `blocked` makes a supplier ineligible; other non-approved statuses are accepted and flagged.
* A quotation cannot change supplier, request or reference; accepted/rejected quotations cannot be revised. There is no quotation accept/reject action yet.
* Import: PDF refused; one canonical template plus alias recognition, no stored supplier-specific mapping profiles; Jalali dates and Toman labels are rejected, not converted; preview lists are capped at 200 entries (problems first).
* Comparison scores totals; it does not yet compare per-line prices across suppliers.

## Recommended next milestone
RFQ/Inquiry creation and lifecycle (the missing front of this workflow), followed by supplier-specific mapping profiles for the import.
