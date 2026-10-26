# Milestone report — Organization Administration, Comparison & Review/Approval

Branch `feature/admin-comparison-approval` (from `feature/prompt2-completion`). **Nothing pushed or deployed.**
Status words: IMPLEMENTED · TESTED (automated, real PostgreSQL) · VERIFIED IN BROWSER (real Chromium, disposable stack) · NOT VERIFIED.

## 1. Implemented

| Area | Status |
|---|---|
| Membership separated from role assignment (`organization_memberships`; FK-enforced; deactivating a membership keeps roles and the global user) | IMPLEMENTED · TESTED · VERIFIED IN BROWSER |
| Platform administrators (`platform_admins`, operator CLI only, append-only `platform_audit_events`) | IMPLEMENTED · TESTED · VERIFIED IN BROWSER |
| Platform API: provision org with explicit first admin, suspend/activate, recover an admin. Metadata only, no tenant commercial data | IMPLEMENTED · TESTED · VERIFIED IN BROWSER |
| Organization administration: list members, invite (pre-register), edit title/department, deactivate/reactivate, assign/revoke roles, role + permission summary | IMPLEMENTED · TESTED · VERIFIED IN BROWSER |
| 11 predefined roles from a code catalogue, materialized per organization; a user may hold several | IMPLEMENTED · TESTED |
| Escalation controls: no self role/membership change, administrative-permission roles grantable only by holders, last-admin protection, per-organization lock | IMPLEMENTED · TESTED (mutation-checked) |
| Comparison: pinned immutable quote revisions, per-currency groups, weighted criteria (price, lead time), incomplete/expired/blocked handling, recommendation with rationale | IMPLEMENTED · TESTED · VERIFIED IN BROWSER |
| Review & approval: configurable route (stages sequential, steps parallel, quorum, role + department), submit, approve/reject/request changes, immutable decisions, supersession, history | IMPLEMENTED · TESTED (mutation-checked) · VERIFIED IN BROWSER |
| UI: Members & roles, Platform administration, Comparison, Review & approval; English/LTR and Persian/RTL | IMPLEMENTED · VERIFIED IN BROWSER |

### Key design decisions
* **Membership vs role**: a user is a member of an organization (status active/deactivated, job title, department — descriptive only); permissions come only from role assignments; approval duties come only from the approval route (role + optional department). A member with no role has no permissions.
* **Platform admin ≠ tenant role.** `get_platform_admin` is a separate dependency; a platform admin has no route to catalog/imports/comparisons (verified: 403). Created only with `python -m procurement.platform_cli grant <email>` (audited). No API and no IdP claim can grant it.
* **First administrator** is named explicitly at provisioning; whoever signs in first gets nothing (tested over real OIDC with the test provider).
* **Comparison is deterministic Decimal code** (`services/comparison/engine.py`). Currencies are never mixed or converted; min-max normalization inside one currency; if a weighted criterion is missing the quotation is *incomplete* — unscored, unranked, not recommendable — and weights are **not** redistributed. Expired or blocked-supplier quotations cannot be recommended. Per-line prices are shown only when the quote payload validates strictly against the RFQ lines; otherwise "no validated per-line prices".
* **Recommendation ≠ approval.** `is_approved_decision` is always false; an approved request creates no purchase order (asserted in tests and in the browser).
* **Approval integrity.** A request freezes the exact payload shown (SHA-256) and the route steps; every decision runs under row locks and re-checks live permission, role, department, step/request state, comparison version, payload hash, self-approval policy and duplicate decisions. Decisions are append-only (trigger). Editing a comparison or re-recommending bumps its version, clears a stale recommendation and **supersedes** pending requests; recorded decisions and history stay untouched.

## 2. Migrations (all additive, reversible)
* **0006** `organization_memberships` (backfilled one active row per existing (organization, user) with a role assignment), composite FK `user_role_assignments → organization_memberships`, `roles.template_key`, `platform_admins`, `platform_audit_events` (append-only triggers). Round-trip test with legacy data: backfill, downgrade (assignments survive), re-upgrade.
* **0007** `comparisons`, `comparison_entries`, `approval_policies`, `approval_requests`, `approval_steps`, `approval_step_decisions` (append-only triggers). No existing table altered.
* Applied only to disposable test databases. **Your development database is still at revision 0005 and was not modified** (see §5).

## 3. Test results (this machine, real PostgreSQL 16)
| Check | Result |
|---|---|
| `pytest` (full) | **563 passed, 2 skipped** (baseline before this work: 489 passed, 2 skipped) |
| Real-ClamAV tests (`CLAMD_TEST_ADDRESS`, ClamAV container) | 2 passed |
| `ruff check` / `ruff format --check` / `mypy --strict` | clean / clean / clean (114 source files) |
| Frontend `npm run lint` / `typecheck` / `npm test` | clean / clean / 19 passed |
| Browser `e2e/admin.js` | 26/26 |
| Browser `e2e/approval.js` | 22/22 |
| Browser `e2e/auth.js` (regression) | 18/18 |
| Browser `e2e/navigation.js` (regression) | 8/8 |
| Browser `e2e/workflow.js` (Upload & Catalog regression, with real ClamAV) | 13/13 |

New tests: `test_administration.py` (21), `test_comparison.py` (12), `test_approval.py` (23), `test_comparison_engine.py` (16), migration backfill round-trip, membership semantics in `test_auth.py`. Mutation checks (weakened last-admin rule, removed row locks, removed self-approval block, removed step-state check) each made the matching test fail.

Covered: tenant isolation, role assign/revoke, unauthorized administration and approvals, first-admin bootstrap, OIDC test-provider login/logout, currency separation, missing/incomplete/expired data, approval transitions, concurrent decisions/submissions (real parallel sessions), audit events, cross-tenant access, immutable decisions (DB trigger), Persian/RTL and 390 px layout.

## 4. External configuration required (live login)
Unchanged from `docs/prompt2-deployment-checklist.md`: `OIDC_ISSUER`, `OIDC_CLIENT_ID` (+ `OIDC_CLIENT_SECRET` for confidential clients), `PUBLIC_API_URL`, `WEB_BASE_URL`, `CORS_ORIGINS`, `CLAMD_ADDRESS`, `APP_ENV`, `DATABASE_URL`, build-time `NEXT_PUBLIC_API_URL`; redirect URI `<PUBLIC_API_URL>/api/v1/auth/callback`; the IdP must release `sub`, `email`, `email_verified=true`. New operator steps:
1. `make migrate` (0006, 0007).
2. Grant the first platform administrator: `.venv/bin/python -m procurement.platform_cli grant ops@yourcompany.com --display-name "Ops"`.
3. Platform admin signs in and provisions each customer organization with its named first administrator.
**Live login against a real identity provider is NOT VERIFIED** (only the isolated test provider was used).

## 5. Impact on your running development setup — action needed
* Your dev API (`make api`, port 5000) runs with `--reload`, so it picked up the new code. **Until the development database is migrated it returns `INTERNAL_ERROR`** (the code now reads `organization_memberships`). I did not touch that database. To resume: `make migrate && make seed` (the seed adds the demo Organization Admin `admin@demo.example` and the new role bundles; idempotent).
* The existing demo roles keep their names; `category_manager` gains the comparison/approval permissions, `buyer` gains comparison.read/manage + approval.submit, `viewer` gains comparison.read. The administration permissions are only on the new "Organization Admin" role.

## 6. Known limitations
* Quote-total comparison only. The quotation importer still writes `HistoricalQuote`, not `Quote`/`QuoteRevision`; there is **no UI to enter or import a quotation**, so comparisons need quotes created by code/seed. Per-line comparison appears only if a revision payload carries strictly valid `lines` (not produced by any importer today). Not expanded, as instructed.
* Criteria are limited to total price and lead time (the data the model holds). Payment terms are displayed, not scored.
* Approval route editor is one route per organization; no amount thresholds or conditional routing. Role/permission *editing* per organization is not exposed (roles come from the catalogue; custom roles need an operator).
* Invitations only pre-register a person; no email is sent (no external side effects by design). Linking happens on first verified-email login.
* No rate limiting on login/administration endpoints (pre-existing gap). No "supplier approval" workflow: supplier status is displayed as-is.
* Entitlements/subscriptions: the existing model has none, so platform admin manages organization status only.
* The Persian translations are my own and should be reviewed by a native speaker.
* Browser suites need a local Playwright; `workflow.js` needs a ClamAV (or compatible) scanner.

## 7. Readiness for the next milestone
Ready, provided the dev DB is migrated and a decision is made on the quotation entry path (import/UI), which is the main functional gap before Comparison can be used with real data. Phase B Document Extraction Engine has **not** been started and awaits your explicit approval.
