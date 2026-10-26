# Milestone report — RFQ / Inquiry Creation & Lifecycle

Branch `feature/rfq-lifecycle` (from `feature/quotation-management`). Not pushed or deployed. The development database was not touched.

## Architecture findings
* `Inquiry`/`LineItem` already existed and are the RFQ; no new table. `Inquiry.version`, `created_by_user_id` and the `inquiry.read` permission were reused.
* Only `draft` was ever written to `Inquiry.status`. `review_status` / `InquiryApproval` is a separate legacy demo track that nothing writes; the new Comparison and Approval services never touched `Inquiry`. They now drive the lifecycle through one helper (`services/rfq/lifecycle.py`).
* Names: `open` already existed and is used as "submitted / collecting quotations", so there is no redundant `submitted`. New states: `evaluation`, `approval_pending`, `approved`, `rejected`.
* History needs no new table: lifecycle events are `rfq.*` rows in the append-only `audit_logs`.

## Migration 0009 (additive, reversible)
* `inquiries.description` and `line_items.specification` (nullable); the status CHECK is widened.
* Backfill: draft requests that already hold quotations become `open`; requests with a comparison become `evaluation`; with a pending/approved/rejected approval request become `approval_pending`/`approved`/`rejected`. Comparison and approval rows are not modified; every changed request gets an `rfq.status_backfilled` audit row. `closed`/`cancelled` are never rewritten.
* Downgrade maps the new states to `open` and drops the two columns (their content is lost; rollback path only).
* **Needed on the dev database:** `make migrate`, then the operator step that grants new permissions to existing roles (`sync_role_templates`; migrations do not grant permissions, matching earlier milestones). Until then the hot-reloading dev API errors on the new columns and role holders lack `quote.*` / `inquiry.manage`. I did neither.

## Lifecycle
```
              submit                comparison created           approval submitted
   draft ────────────────▶ open ───────────────────────▶ evaluation ─────────────────▶ approval_pending
     │                       │  (imported behaves         ▲   │                         │   │   │
     │ cancel                │   like open)               │   │ cancel / close          │   │   └─ rejected  ──▶ closed
     ▼                       ▼ cancel / close             │   ▼                         │   └───── approved  ──▶ closed
  cancelled              cancelled / closed               │ cancelled / closed          │
                                                          └──── changes requested / approval superseded ◀──┘
```
* Manual (user) transitions: submit, cancel (reason required), close. System transitions (everything touching `evaluation`, `approval_pending`, `approved`, `rejected`) happen only as a consequence of comparison/approval records; there is no endpoint that sets them.
* Draft: editable by the requester or procurement staff, optimistic-locked on `version`; after submission the lines are frozen (quotations answer them). Quotations and comparisons are accepted in `open`/`imported`/`evaluation` only. While `approval_pending` a request cannot be cancelled, closed or receive quotations; a decision or supersession moves it on. Approval cannot start unless the request is under evaluation.
* Transitions lock the inquiry row; quotation writes take a shared lock on it, so a request cannot move to approval while a quotation is being validated.
* Not covered (limitation): a rejected request cannot be reopened; it can only be closed.

## Permission matrix
| Action | Permission | Extra rule |
|---|---|---|
| List / view requests, history | `inquiry.read` | whole organization |
| Create a request | `inquiry.manage` | requester = caller |
| Edit draft, submit, cancel, close | `inquiry.manage` | the requester, or a holder of `comparison.manage` |
| Enter/import/revise quotations | `quote.manage` | request must accept quotations |
| Start comparison, recommend | `comparison.manage` | request open/imported/evaluation |
| Submit for approval / decide | `approval.submit` / `approval.review` | unchanged; request must be under evaluation |

`inquiry.manage` is held by Department Requester, Buyer, Procurement Manager (and the demo buyer / category manager). Viewer, auditor, approvers and Organization Admin only read or have nothing. Cross-tenant ids behave as "not found"; the organization is never taken from the client.

## Tests
| Suite | Result |
|---|---|
| Backend (real PostgreSQL) | 705 passed, 2 skipped (was 660 + 2) |
| ruff, ruff format, mypy | clean |
| Frontend unit, tsc, eslint | 29 passed (was 26), clean |
| Browser `e2e/lifecycle.js` (new) | 37/37 |
| Browser `e2e/quotations.js` | 30/30 |
| Browser approval / admin / navigation / auth | 22/22, 26/26, 8/8, 18/18 |
| Browser `e2e/workflow.js` (Upload & Catalog, real ClamAV) | 14/14 |

New backend tests (`test_rfqs.py`, `test_rfq_lifecycle.py`, migration backfill): creation, generated and explicit references, concurrent creation/edit/submit, invalid payloads, optimistic versions, ownership, RBAC, tenant isolation, forbidden system states, full path to approved with history order, rejection, changes requested, supersession, approval blocked outside evaluation, quotations blocked in draft/approval/closed, currency separation and missing data across the lifecycle, search wildcard escaping, pagination, no purchase order/supplier side effects.

## Browser verification (disposable PostgreSQL, real Chromium, synthetic data)
Requester logs in, creates an RFQ with two items, validation refuses bad quantities, edits the draft, a concurrent editor is refused with a clear message, a draft is cancelled with a reason, the RFQ is submitted and freezes; buyer enters two quotations (EUR, USD), imports a file (valid, partial and unknown-supplier rows previewed; confirm creates no supplier), starts a comparison from the RFQ page, currencies stay separate, the partial quotation is flagged and not selectable, a recommendation is recorded and submitted, the reviewer approves, the RFQ shows Approved with six ordered, attributed events, no purchase order exists, the audit rows match and cannot be updated. Viewer, admin and other-organization users are refused (UI and direct API). Persian/RTL and 390 px checked.

## Remaining limitations
* Reject / changes-requested paths are verified by backend integration tests, not in the browser.
* Rejected requests cannot be reopened; no "revise and resubmit" flow beyond changes-requested returning to evaluation.
* Legacy `review_status` (demo reviews) remains a separate, unlinked field.
* Draft lines are edited as a whole list (no per-line history); product catalog linkage and target prices are not captured on RFQ lines.
* No RFQ attachments, no distribution of an RFQ to suppliers (nothing is sent to anyone), no purchase order.

## Recommended next milestone
Supplier-specific import mapping profiles, or RFQ distribution to suppliers through the outbox with explicit authorization (still no automatic sending), depending on priority.
