# Frontend capability, permission and i18n audit

**Repository:** `Purchasing Assistant`  
**Commit audited:** `9e1b899` plus the uncommitted frontend/i18n work already present in the working tree  
**Date:** 2026-11-14  
**Scope:** frontend navigation, direct-URL guards, capability/`/me` resilience, blocked-state messaging and English/Persian text. No backend, schema, API contract or deployment changes.

## 1. Method

1. Mapped every backend route and service-level authorization check (`principal.require(...)` and `require_capability(...)`) to the frontend page/action that uses it.
2. Audited `AppShell.tsx`, `user.tsx`, the route pages, `i18n.tsx`, both message catalogues, existing unit tests and the existing Playwright suites.
3. Added a pure, testable client route policy (`frontend/src/lib/access.ts`), applied it in the shell, and made the smallest accompanying fixes.
4. Validated with dependency-free unit tests, TypeScript, ESLint, a production build and three real-browser suites against a disposable PostgreSQL/API/IdP/frontend stack.

Client-side checks are **UX guards only**. Every API request is authorized again by the FastAPI backend; none of these changes move an authorization boundary into the browser.

## 2. Capability model confirmed from the backend

The organization settings document has two switches:

* `sales_enabled`
* `procurement_enabled`

`require_capability` (`src/procurement/api/organization.py:50-64`) rejects a request with **403 `CAPABILITY_DISABLED`** when the selected capability is off. It is applied at router level to:

| Module | Router capability dependency |
|---|---|
| RFQs | `src/procurement/api/rfqs.py:16-20` |
| Quotations | `src/procurement/api/quotations.py:20-24` |
| Quotation file import | `src/procurement/api/quotation_imports.py:19-22` |
| Comparison | `src/procurement/api/comparison.py:21-25` |
| Review & approval | `src/procurement/api/approval.py:21-25` |
| Customers / sales requests / customer quotations | `src/procurement/api/sales.py:29-33` |

It is **not** applied to catalog, imports, search, dashboard, settings, organization administration or platform administration. Those endpoints are protected by authentication and, where applicable, a permission.

> Documentation debt noted: the `require_capability` docstring says “catalog, import, search and review keep working whatever the flags say” (`organization.py:51-53`), but the approval router now applies the procurement dependency. The code is authoritative; the stale sentence should be corrected separately.

## 3. Findings and fixes

| # | Finding | Evidence / expected behavior | Fix applied |
|---|---|---|---|
| 1 | Shared surfaces were over-gated by `procurement_enabled` | Catalog, imports and search have no capability dependency (`catalog.py:10-41`, `imports.py:18-29`, `search.py:13-55`), yet the old shell hid `/upload`, `/catalog` and `/discovery` whenever Procurement was off. | New policy marks them shared (`access.ts:32-36`); nav no longer checks the procurement flag for them (`AppShell.tsx:152-158`). |
| 2 | `/upload` had no `catalog.import` guard | All `/api/v1/imports` endpoints require `catalog.import` through the service dependency (`imports.py:19,22-29`). A viewer could reach the page and only receive a 403. | Nav hides Upload without the permission (`AppShell.tsx:152`); direct URL is blocked (`access.ts:33`). |
| 3 | `/catalog` had no `catalog.read` guard | Products endpoints require `catalog.read` (`catalog.py:11,14-41`). | Nav and direct URL now require `catalog.read` (`AppShell.tsx:153`, `access.ts:34`). |
| 4 | Direct-URL coverage was incomplete | Only `/`, `/discovery` and `/history` were centrally guarded. `/rfqs/new`, `/rfqs/[id]/edit`, `/quotations/new`, `/quotations/import`, customers, sales, customer quotations and admin members were page-local only. | Central exact/prefix policy added (`access.ts:38-84`), including manage routes and `sales_enabled` for `/customer-quotes`. |
| 5 | Blocked-state precedence was wrong | The shell checked `permissionBlocked` before `routeBlocked`, so a user lacking a permission inside a disabled module saw “no access” instead of “module unavailable”. | Capability is evaluated first (`access.ts:120-134`); render branches follow that order (`AppShell.tsx:361-381`). |
| 6 | A failed `/me` was treated as an empty permission set | `.catch(() => setPermissions([]))` made a transient failure look like a successful response with no permissions, potentially blocking allowed pages. | Added `permissionsFailed`; failed `/me` fails open in nav and route guards, while a **successful empty** response remains restrictive (`user.tsx:49-51,197-216`; `access.ts:131-132`). |
| 7 | Dashboard policy initially looked inconsistent | The dashboard endpoint does require `catalog.read` (`v1.py:12,51-54`). | Kept the dashboard’s `catalog.read` requirement and nav hide; no false relaxation was introduced. |
| 8 | Capability hint text omitted shared surfaces | It mentioned only dashboard, history and settings. | English and Persian hints now list dashboard, upload/import, catalog, discovery, history and settings (`messages.ts:1132`, `messages.fa.ts:1167`). |

## 4. Route and action matrix

“Frontend policy” is the UX guard in `frontend/src/lib/access.ts`; the API remains authoritative. `any` means any one of the listed permissions is sufficient.

### 4.1 Shared surfaces

| Frontend route | Backend endpoint / action | Capability | Required permission | Backend evidence | Frontend policy |
|---|---|---|---|---|---|
| `/` | `GET /api/v1/dashboard` | none | `catalog.read` | `src/procurement/api/v1.py:12,51-54` | `catalog.read` (`access.ts:32`) |
| `/upload` | `GET/POST /api/v1/imports*` | none | `catalog.import` | `src/procurement/api/imports.py:19,22-29` | `catalog.import` (`access.ts:33`) |
| `/catalog`, `/catalog/[id]` | `GET /api/v1/products*` | none | `catalog.read` | `src/procurement/api/catalog.py:11,14-41` | `catalog.read` (`access.ts:34`) |
| `/discovery` | `POST /api/v1/searches`, `POST /searches/{id}/refresh`; stored result reads | none | `search.run` for run/refresh, `catalog.read` for stored results | `src/procurement/api/search.py:14-15,24-55` | `catalog.read` to open/list (`access.ts:35`); run buttons rely on the API’s `search.run` check |
| `/history` | `GET /api/v1/searches`, `GET /searches/{id}` | none | `catalog.read` | `src/procurement/api/search.py:15,32-48` | `catalog.read` (`access.ts:36`) |
| `/settings` | `GET /organization/settings`, `GET /settings/presets` | none | any authenticated member | `src/procurement/api/organization.py:31-34,45-47` | open to members (no central rule) |
| `/settings` (save) | `PUT /organization/settings` | none | `organization.configure` | `src/procurement/api/organization.py:37-42`; `services/organization_settings.py:21,56` | page checks `organization.configure` for edit controls |
| `/admin/platform` | `/api/v1/platform/*` | none | platform administrator | `src/procurement/api/platform.py:8,20-24` | page/nav use session `is_platform_admin`; central permission rule intentionally not used |

### 4.2 Procurement module

| Frontend route / action | Backend endpoint | Capability | Required permission | Backend evidence | Frontend policy |
|---|---|---|---|---|---|
| `/rfqs` list, `/rfqs/[id]` read | `GET /rfqs`, `GET /rfqs/{id}` | `procurement_enabled` | `inquiry.read` | `src/procurement/api/rfqs.py:16-20`; `services/rfq/service.py:75,134` | `inquiry.read` (`access.ts:46`) |
| `/rfqs/new` | `POST /rfqs` | `procurement_enabled` | `inquiry.manage` | `services/rfq/service.py:138-139` | exact rule `inquiry.manage` (`access.ts:39`) |
| `/rfqs/[id]/edit` | `PUT /rfqs/{id}` | `procurement_enabled` | `inquiry.manage` + requester/staff rule | `services/rfq/service.py:174-175,245-250` | pattern rule `inquiry.manage` (`access.ts:40-45`) |
| RFQ submit / cancel / close | `POST /rfqs/{id}/{action}` | `procurement_enabled` | `inquiry.manage` + requester/staff + state | `services/rfq/service.py:220-246` | same `/rfqs` policy; action visibility is permission/state driven |
| `/quotations`, `/quotations/[id]` | `GET /quotations`, `GET /quotations/{id}`, `GET /quotations/options` | `procurement_enabled` | `quote.read` | `src/procurement/api/quotations.py:20-24`; `services/quotation/service.py:83-84,138-139,196-197` | `quote.read` (`access.ts:59`) |
| `/quotations/new` | `POST /quotations` | `procurement_enabled` | `quote.manage` | `services/quotation/service.py:201-202` | exact rule `quote.manage` (`access.ts:47-52`) |
| `/quotations/import` | `/api/v1/quotation-imports*` | `procurement_enabled` | `quote.manage` | `src/procurement/api/quotation_imports.py:19-22`; `services/imports/quotation_service.py:138,169,177,252,264,278` | exact rule `quote.manage` (`access.ts:53-58`) |
| Quote revision | `POST /quotations/{id}/revisions` | `procurement_enabled` | `quote.manage` | `services/quotation/service.py:207-208` | same `/quotations` page policy |
| `/comparison`, `/comparison/[id]` | `GET /comparisons*` | `procurement_enabled` | `comparison.read` | `src/procurement/api/comparison.py:21-25`; `services/comparison/service.py:64,92,130` | `comparison.read` (`access.ts:60`) |
| Comparison create/update/recommend | `POST /comparisons`, `PUT /comparisons/{id}`, `POST .../recommendation` | `procurement_enabled` | `comparison.manage` | `services/comparison/service.py:136,187,226` | same page policy; controls use the permission |
| `/review`, `/review/[id]` | `GET/POST /approvals*`, `GET/PUT /approvals/policy`, `POST .../decision` | `procurement_enabled` | `approval.submit`, `approval.review`, `approval.read_all` (scoped; policy write uses `organization.configure`) | `src/procurement/api/approval.py:21-25`; `services/approval/service.py:81-86,148,283,457-466` | `any(approval.submit, approval.review, approval.read_all)` (`access.ts:61-66`) |


### 4.3 Sales module

| Frontend route / action | Backend endpoint | Capability | Required permission | Backend evidence | Frontend policy |
|---|---|---|---|---|---|
| `/customers` list/read | `GET /customers`, `GET /customers/{id}` | `sales_enabled` | `customer.read` | `src/procurement/api/sales.py:29-33`; `services/sales/service.py:132-133,163-164` | `any(customer.read, customer.manage)` (`access.ts:69-74`) |
| Customer create/update | `POST /customers`, `PUT /customers/{id}` | `sales_enabled` | `customer.manage` | `services/sales/service.py:105-106,167-168` | same page policy |
| `/sales/requests`, `/sales/requests/[id]` read | `GET /sales-requests*` | `sales_enabled` | `customer_quote.read` | `services/sales/service.py:254-257,308-309` | `any(customer_quote.read, customer_quote.manage)` (`access.ts:75`) |
| Sales request create/edit | `POST /sales-requests`, `PUT /sales-requests/{id}` | `sales_enabled` | `customer_quote.manage` | `services/sales/service.py:227-228,317-318` | same page policy |
| Sales request action | `POST /sales-requests/{id}/{action}` | `sales_enabled` | `customer_quote.manage`; `send` additionally `customer_quote.send` | `services/sales/service.py:62-66,341-355` | same page policy; controls reflect permissions/state |
| `/customer-quotes/[id]` read | `GET /customer-quotes/{id}`, `GET .../document` | `sales_enabled` | `customer_quote.read` | `src/procurement/api/sales.py:29-33`; `services/sales/service.py:583-584,661-669` | `any(customer_quote.read, customer_quote.manage)` (`access.ts:76-82`) |
| Customer quote create/revision/ready | `POST /customer-quotes`, `POST .../revisions`, `POST .../ready` | `sales_enabled` | `customer_quote.manage` | `services/sales/service.py:540-541,587-590,622-623` | same page policy; controls use the permission |

### 4.4 Administration

| Frontend route / action | Backend endpoint | Capability | Required permission | Backend evidence | Frontend policy |
|---|---|---|---|---|---|
| `/admin/members` read | `GET /organization/members`, `GET /organization/roles` | none | `organization.members.read` | `src/procurement/api/administration.py:28-30,65-67`; `services/administration/members.py:57-58,61-62` | `organization.members.read` (`access.ts:84`) |
| Invite / edit / deactivate / reactivate | `POST/PUT /organization/members*` | none | `organization.members.manage` | `services/administration/members.py:128,178,193,210` | page controls use member permissions |
| Assign / revoke role | `POST .../roles`, `POST .../roles/{id}/revoke` | none | `organization.roles.assign` | `services/administration/members.py:221-222,252-253` | page controls use the permission; no self-escalation |


### 4.5 Rules the frontend does not duplicate

The browser only decides whether to offer a route. The backend additionally enforces:

* tenant scoping on every query (a foreign id is `NOT_FOUND`);
* RFQ draft ownership: writes require the requester or procurement staff (`services/rfq/service.py:245-250`);
* lifecycle state and optimistic version checks (RFQ, quotation, comparison, sales, approval);
* approval visibility/self-approval rules (`services/approval/service.py:457-466,607-627`);
* `customer_quote.send` for sending a sales request (`services/sales/service.py:350-352`);
* role-escalation and last-admin protections (`services/administration/members.py:192-223`).

These remain server-side and are intentionally not reimplemented in `access.ts`.

## 5. Changed files

| File | Change |
|---|---|
| `frontend/src/lib/access.ts` (new) | Pure route policy: shared vs capability routes, exact/prefix matching, all/any permission semantics, capability-first block reason, fail-open on pending/failed `/me`. |
| `frontend/src/components/AppShell.tsx` | Uses the policy for nav and direct URLs; capability-first blocked message; Upload requires `catalog.import`; Catalog requires `catalog.read`; shared routes no longer depend on `procurement_enabled`; failed `/me` shows nav entries rather than hiding them. |
| `frontend/src/lib/user.tsx` | Adds `permissionsFailed` and distinguishes a failed `/me` from a successful empty permission response. |
| `frontend/src/lib/messages.ts` | Capability hint now names all shared surfaces. |
| `frontend/src/lib/messages.fa.ts` | Same hint in Persian. |
| `frontend/tests/access.test.mjs` (new) | 10 dependency-free policy tests (shared routes, capability routes, boundaries, exact manage routes, any-permission, precedence, fail-open, empty-response behavior). |
| `frontend/tests/i18n.test.mjs` | Asserts both blocked-state messages and all shared-surface names exist in English and Persian. |
| `e2e/access.js` (new) | 17-check browser suite for viewer RBAC, capability toggles, shared surfaces, Persian RTL, `/me` delay/failure and organization switching. |
| `E2E_AUDIT_REPORT.md` (new) | This report. |

No backend, migration, API, schema, deployment or dependency files were changed. The other modified files in `git status` were already modified before this audit.


## 6. Messaging and i18n result

* Capability-off and permission-denied messages already existed in both catalogues (`messages.ts:15-19`, `messages.fa.ts:19-23`) and are now asserted by tests.
* When a module is disabled, the **capability** message wins even if the user also lacks a permission; permission messaging is reserved for enabled modules.
* The capability hint was updated in both languages to describe the shared surfaces accurately.
* Persian renders right-to-left; the browser suite verified the Persian module-unavailable text with `document.documentElement.dir === "rtl"`.
* No user-facing English strings were added.

## 7. Test evidence

### 7.1 Static checks

| Command | Result |
|---|---|
| `npm --prefix frontend test` | **54/54 pass** (including 10 new route-policy tests and the extended i18n test) |
| `npm --prefix frontend run typecheck` | pass (`tsc --noEmit`, no output) |
| `npm --prefix frontend run lint` | pass (`eslint`, no warnings/errors) |
| `npm --prefix frontend run build` | **exit 0**; Next.js production build completed (21 routes) |
| `node --check e2e/access.js` | pass |
| `git diff --check` | no whitespace errors |

### 7.2 Real-browser checks

Playwright was **not** added to the project. It was installed offline into `/tmp/pw` and run with the cached Chromium binary:

```bash
npm install --prefix /tmp/pw --offline playwright@1.57.0 --no-audit --no-fund
export PLAYWRIGHT_MODULE=/tmp/pw/node_modules/playwright
export CHROMIUM=$HOME/.cache/ms-playwright/chromium-1248/chrome-linux64/chrome
```

The disposable stack was started with:

```bash
.venv/bin/python -m tests.support.e2e_stack --work /tmp/e2e_access
# READY db=e2e_a2710cb499 idp=http://localhost:5200 \
#       api=http://localhost:5201 web=http://localhost:3201
```

and the suites were run with `E2E_DB=e2e_a2710cb499 E2E_DB_CONTAINER=purchasingassistant-db-1`.

| Suite | Result | Coverage |
|---|---|---|
| `node e2e/access.js` | **17/17 pass** | Viewer nav/direct URL; upload read refused with no content/write; manage-route guards; shared catalog/history; live Procurement switch; `CAPABILITY_DISABLED` with catalog/import/search still 200; catalog/upload remain usable; Persian RTL message; Sales switch; `/customer-quotes` blocked; `/me` delayed and failed; organization switch permission refresh. |
| `node e2e/navigation.js` | **8/8 pass** | Client-side navigation, no language refetch, slow settings response does not block content. |
| `node e2e/auth.js` | **18/18 pass** | Anonymous gate, login/logout, cookies, RBAC, CSRF, multi-tenancy. |

The stack was stopped afterwards; it drops the disposable database and uploads directory.


## 8. Residual risks / limitations

1. **Client guards are not authorization.** Disabling a nav item or showing a block message does not replace API enforcement. A crafted request still reaches the API and is refused there.
2. **Fail-open while `/me` is pending.** On a full-page load the guard renders pages before permissions settle, by design, so a slow `/me` never blocks an allowed page. A direct URL can therefore mount briefly and issue one read; the API refuses it. The browser suite observed one `GET /api/v1/imports` → **403** on viewer `/upload`, with no content rendered and no unsafe method attempted. If “zero request” is a hard requirement, permission-gated pages must wait for `/me` (at the cost of blocking on a slow lookup) or use a cached permission snapshot.
3. **Fail-open on a failed `/me`.** Nav and route guards deliberately assume unknown permissions are allowed after a lookup failure. The API still refuses; the UX trade-off is that unusable links may be shown until retry/reload.
4. **Capabilities load asynchronously.** Until organization settings arrive the policy treats capabilities as enabled. A module page can issue one API call that returns 403 `CAPABILITY_DISABLED`; no data is returned. The direct-URL block appears once settings settle.
5. **No server-side redirect.** The app renders a client-side blocked state rather than issuing an HTTP redirect. This preserves SPA behavior and avoids redirect loops; it is not a substitute for API authorization.
6. **Platform administration** remains page/session-flag guarded rather than represented in the permission route table, because it is not an organization permission.
7. **Review route policy is conservative**: any of `approval.submit`, `approval.review`, `approval.read_all` opens the route. The backend list is additionally scoped by ownership/visibility and `scope=all` still requires `approval.read_all`.
8. **Pre-existing working-tree changes** (fonts, layout, dashboard/discovery/history pages and earlier i18n work) were not reviewed as part of this audit and were not reverted.

