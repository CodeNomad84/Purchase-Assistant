# Future Requirements and Architecture Impact (PLANNING ONLY)

Status: **recorded, not implemented, not approved for a milestone.** No migration, endpoint, UI page,
policy engine, agent, or SaaS-management feature exists for anything below. Each item needs an
explicit milestone authorization before work starts. Written against the repository state after
migration 0004 (organization settings).

Four inputs are recorded here:

- **R1** Approved and preferred suppliers
- **R2** Department business policies
- **R3** Optional AI assistants / extensible capabilities
- **R4** Commercial multi-tenant SaaS product decision

## 0. Cross-cutting principles (apply to R1-R4)

- One modular monolith, one codebase, one shared PostgreSQL schema. No per-customer forks, no
  microservices, no broker, no plugin runtime, no Kubernetes, no per-tenant databases for now.
- International English/USD is the primary profile; Persian/IRR stays supported through
  `organizations.settings` (no regional code branches).
- Deterministic code decides: eligibility, policy satisfaction, ranking, totals, approvals,
  entitlements. Models extract, classify, summarize and draft only. Model output, emails, documents
  and web pages are untrusted input.
- Four separate responsibilities, in this order: **supplier qualification** (R1) -> **policy
  evaluation** (R2) -> **offer comparison** -> **final allocation**. A preference score may only
  reorder candidates that already passed hard constraints.
- Fail safely: missing mandatory policy information yields a review task, never a pass.
- Every decision is explainable and audited (inputs, rule/version, outcome, actor).

## 1. R1 - Approved and preferred suppliers

### Requirement
Organization-specific supplier qualification and preference: approved / preferred / restricted /
suspended / blocked; eligibility scoped by product, brand, category, region and effective date;
preference priority; contractual relationship; qualification evidence and approval history;
expiry and revalidation; human override only where policy permits, with justification and audit.
A preferred supplier is not necessarily cheapest and never bypasses mandatory constraints.
Preference is separate from supplier identity and from historical quotations. Suppliers found by
extraction or external search are never auto-approved or auto-merged.

### Existing code likely affected
| Existing | Impact |
|---|---|
| `Supplier` (`models/catalog.py`), `SupplierStatus` | Stays the *identity* record. Its `status` today (`PENDING_REVIEW`...) mixes lifecycle with approval; decide whether it remains an identity/lifecycle flag only. Do not put preference columns on it. |
| `SupplierReviewCandidate`, `SourcingCandidate` | Discovery outputs; must remain unable to create qualification. Qualification is a separate human action. |
| `SupplierProduct`, `HistoricalQuote`, `Quote`/`QuoteRevision` | Commercial history; unchanged. Qualification is looked up, never copied into them. |
| `Approval` (immutable, payload-hashed) | Pattern to reuse for qualification decisions and overrides. |
| `services/search`, `services/catalog` | Search results can be *annotated* with qualification; never filtered silently. |
| `Permission`/`Role` seed data | New permissions (e.g. `supplier.qualify`, `supplier.override`). |
| `AuditLog`, `OutboxEvent` | Qualification changes audited. |

### Potential schema extensions (not implemented)
- `supplier_qualifications`: org, supplier, status (approved/preferred/restricted/suspended/blocked),
  scope, effective_from/to, revalidate_by, priority, contract_ref, version, decided_by, rationale.
  Append-only revisions (like quotes), not in-place updates.
- Scope tables or a typed scope document: product_id / brand / category_id / region (ISO 3166) with
  composite FKs `(organization_id, ...)`, matching existing tenant-FK style.
- `qualification_evidence`: document reference (via `SourceDocument`/file store), type, issuer,
  valid_from/to.
- `qualification_overrides`: subject, policy that permitted it, justification, actor, expiry;
  immutable with hash, modeled on `approvals`.
- Alembic migration, reversible; no change to `suppliers` identity columns.

### Roadmap position
Needs a deterministic "qualification resolver" service (supplier x product/brand/category/region x
date -> status + reason). Depends on: real authentication (R4), a permissions review, product
taxonomy fields (brand/category exist on `Product`? verify before design).

## 2. R2 - Department-specific business policies

### Requirement
Configurable, versioned, organization-specific policies owned by departments (Procurement, Finance,
Logistics, Customs/Import, Quality/Engineering, Legal/Compliance). Examples: approved-supplier
requirement, budget limits, payment terms, currency restrictions, required documents/certificates,
shipping restrictions, delivery deadlines, customs requirements, technical qualification, approval
thresholds, compliance restrictions. Each outcome is one of: **hard constraint** (blocks),
**soft preference** (affects ranking), **missing information** (human review). Each policy has
scope, owner department, effective dates, version, priority/conflict rules, enforcement stage,
evaluation evidence and audit history. No LLM decides compliance. An LLM may *propose* rules from
documents; a human activates them after structured validation.

### Existing code likely affected
| Existing | Impact |
|---|---|
| `organizations.settings` (JSONB, versioned) | Precedent for strict Pydantic documents, but policies are too numerous/versioned for that column; use their own tables. |
| `Role`/`Permission` | Department ownership vs. role: need a department concept or reuse roles. |
| `Quote`/`QuoteRevision`, `PurchaseOrder*`, `Approval` | Enforcement stages hook here (quote acceptance, PO creation, approval). Approvals must record the policy-evaluation snapshot. |
| `Supplier`, R1 qualification | "Approved supplier required" is a policy that *consumes* R1. |
| `LineItem`, currency checks (`CURRENCY_FORMAT`) | Currency restrictions; no assumed currency, no conversion (existing rule) stays. |
| `ExtractionRun` + strict schemas | Pattern for LLM-proposed rules: proposal -> validation -> human activation. |
| `ImportJob` / review tasks | "Missing information" outcome reuses the review-task mechanism. |

### Potential schema extensions (not implemented)
- `policies` (identity: org, key, owner_department, scope kind) and `policy_versions`
  (immutable: typed rule payload validated by a Pydantic discriminated union, effect =
  hard|soft|require_info, stage, priority, effective_from/to, status draft/active/retired, activated_by).
- `policy_evaluations` + `policy_evaluation_results`: subject (type, id, revision), policy_version ids,
  outcome per rule, evidence (inputs read), evaluated_at, engine version.
- `departments` (org-scoped) if roles are insufficient.
- `policy_proposals` for LLM-extracted candidates (never active; links to source document + span).

### Design constraints
- Small typed rule set (comparison, set membership, date window, required-document presence) in
  plain Python; **no general rules engine**.
- Conflict resolution must be deterministic and documented: hard beats soft; the stricter hard rule
  wins; same-rank conflicts become a review task, not a silent pick.
- Evaluation is pure: `evaluate(subject_snapshot, active_policy_versions) -> result`, unit-testable
  without a database.

## 3. R3 - Future AI assistants and extensible capabilities

### Requirement
Optional, per-organization AI assistants (email read/classify/RFQ detection, drafting, voice,
document analysis, supplier research, workflow assistants, custom agents). Future, not part of the
current milestone. Assistants never bypass policies, impersonate a user, or get unrestricted DB
access. Email *analysis*, *draft creation* and *sending* are three separate capabilities and
permissions. No automatic sending, approving, ordering or financial changes. No general agent
framework, broker or plugin runtime for hypothetical needs.

### Existing extension points
- Application services + Pydantic schemas = typed tool contracts (assistants call services, not SQL).
- `Principal` + `require(permission)` = server-side authorization; an assistant would act under a
  distinct, limited **service principal** with the initiating user recorded, never as the user.
- `require_capability(Capability.X)` and `organizations.settings.business_capabilities`.
- Search provider adapters (`services/search`) = pattern for LLM/OCR/speech/email adapters.
- `ExtractionRun` (model/provider, prompt/schema version, validation outcome) = AI traceability.
- `OutboxEvent`, `AuditLog`, `ImportJob` = background jobs and events.
- Existing rule: search results/documents are untrusted text, stored and never executed.

### Minimal changes to consider *now* (small; confirm before doing any)
1. Keep business logic in services, never in routers or frontend (already the convention).
2. Keep new external providers behind adapter interfaces (already the convention).
3. Ensure `AuditLog` can record an actor of type user / service / system (check current columns).
4. Keep `Capability` as an extensible enum; avoid hard-coding "sales or procurement" elsewhere.
5. Do not add tables or abstractions for assistants yet.

### Risks that would make assistants hard to add (to be re-checked at the checkpoint)
- Auth is dev-only (`X-Dev-User`); no service principals or scoped tokens.
- Principal resolves exactly one organization per user (check `get_principal`), which is fine for
  now but matters for R4 legal entities.
- Any business logic currently placed in routers or the UI would have to be extracted.
- Approvals cover quote/PO revisions only; assistant-proposed actions need a generic
  "proposed action awaiting approval" concept later.

## 4. R4 - Commercial multi-tenant SaaS decision

### Requirement
Shared multi-tenant SaaS, possibly dedicated deployments of the *same* codebase for enterprise
customers. Strengthen isolation across PostgreSQL, APIs, auth, files, jobs, search caches, vector
retrieval, audit logs and assistants. Distinguish **SaaS tenant** from legal entity, subsidiary,
branch and business unit. Onboarding with operating profile, language, currency, time zone and
enabled modules. Optional modules: Sales, Procurement, Supplier Qualification, Business Policy
Management, Document Intelligence, AI Assistants. Plan subscriptions, entitlements, metering,
quotas, billing. Entitlements and authorization enforced server-side. Data and config portable to a
dedicated deployment. Plan provisioning, deactivation, backup, restore, export and deletion with
audit and retention. No Kubernetes, microservices, tenant DBs or billing integration yet.

### Terminology decision (proposed)
`organizations` currently *is* the SaaS tenant (every business table carries `organization_id`).
Keep that as the tenant key. Legal entity / subsidiary / branch / business unit become **child
records inside a tenant** (`organization_units`, self-referencing tree with a `kind`), not new
tenants. This should be confirmed before any naming is fixed.

### Existing code likely affected
| Existing | Impact |
|---|---|
| All tables with `organization_id` + composite FKs | Strong foundation for isolation and export; verify every table (search caches, audit logs, outbox) carries it. |
| `organizations.settings` + `Capability` | Seed of module configuration; entitlement (what the customer *bought*) must be separate from capability (what the admin *turned on*). |
| `get_principal`, `User` (global identity) | Dev auth only; need OIDC, multi-membership decision, tenant status check (`OrganizationStatus`). |
| File storage (`services/imports/files.py`) | Tenant-prefixed keys, per-tenant quotas, export/delete support. |
| `search_caches`, future pgvector | Tenant in every key/query; vector tables need `organization_id` filter enforced in the repository. |
| `AuditLog` | Application-role update/delete restrictions; retention vs. tenant deletion. |
| Repositories (`repositories/base.py`) | Central place to enforce tenant scoping; consider a test that fails if a query omits it. |

### Potential schema extensions (not implemented)
- `organization_units` (legal entity/branch/business unit tree).
- `plans`, `subscriptions`, `entitlements` (org, module key, limits, valid range), `usage_events`
  (append-only metering), `tenant_lifecycle_events` (provisioned, suspended, exported, deleted).
- Possibly Postgres row-level security as defence in depth (needs a decision; see questions).

### SaaS readiness assessment (to be performed after Prompt 2; scope)
Existing isolation guarantees; missing authn/authz; provisioning; tenant configuration; data
portability; file and AI data isolation; subscription/entitlement design; operational risks and
required tests. Output: findings plus proposed milestones. Not yet performed.

## 5. Proposed roadmap and dependencies (all unapproved)

```
Current milestone (approved scope only)
  -> [Checkpoint] architecture/SaaS-readiness assessment (report only)
S1  Real authentication (OIDC), tenant status enforcement, service principals   <- prerequisite for all below
S2  Tenant provisioning + organization units + module entitlements (server-side gates)
Q1  Supplier qualification (R1)            needs S1; independent of S2 except module gate
P1  Policy model + deterministic evaluator (R2)   needs Q1 for "approved supplier" rule
P2  Offer comparison + allocation consuming Q1 + P1 results; approvals snapshot evaluations
P3  LLM-proposed policy rules with human activation (needs document intelligence)
T1  Tenant export / deletion / restore, retention rules      needs S2
M1  Usage metering + quotas (billing integration later)       needs S2
A1  First AI assistant (read-only email analysis), then drafting, then sending (separate perms)
                                              needs S1 service principals, P1, audit extensions
```
Ordering rationale: authentication and entitlements gate every later module; qualification precedes
policy evaluation; evaluation precedes allocation; assistants come last because they consume all of it.

## 6. Decisions needing employer clarification

1. **Tenant model:** is "organization" the licensed customer, with legal entities/branches below it?
   Can one user belong to several tenants (consultants, auditors)?
2. **Qualification scope:** is one supplier approvable differently per legal entity/branch, or only
   per tenant? Is "preferred" per category only, or also per product/brand/region?
3. **Overrides:** who may override a blocked/restricted supplier (if anyone), and which policies are
   non-overridable? Is two-person approval required?
4. **Revalidation:** default validity periods, grace behaviour on expiry (block, warn, or review?).
5. **Policy authorship:** may departments edit their own policies, or must a central admin approve
   activation? Who resolves cross-department conflicts?
6. **Policy stages:** at which points must hard constraints block (RFQ send, quote accept, PO
   creation, approval, payment request)?
7. **Currency/IRR:** do hard currency or budget policies need conversion rules, or stay "no
   conversion, review on mismatch" as today?
8. **Entitlements:** plan/module catalogue, trial rules, behaviour on lapse (read-only vs. locked).
9. **Data residency / dedicated deployments:** regions required, expected timing, and whether
   customer-managed keys are expected.
10. **Retention and deletion:** statutory retention periods, whether audit logs survive tenant
    deletion, backup retention.
11. **AI data handling:** may tenant data go to third-party LLM providers; per-tenant opt-out;
    retention of prompts/outputs; email provider scope (Google/Microsoft/IMAP).
12. **Voice:** any regulatory constraints on recording/transcription.
