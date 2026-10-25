# CLAUDE.md — Enterprise AI Sales & Procurement Platform

## 1. Mission

Build a secure, auditable, multi-tenant B2B sales and procurement workflow platform. AI may extract, classify, retrieve, compare, summarize, and draft. Deterministic application logic controls validation, financial calculations, permissions, approvals, and external side effects.

## 2. Architecture

- Backend: Python 3.12+, FastAPI, Pydantic v2, SQLAlchemy 2.0, Alembic.
- Database: PostgreSQL; use pgvector only where semantic retrieval is useful.
- Frontend: Next.js, TypeScript, Tailwind CSS.
- Background processing: explicit worker/task interfaces. Introduce Celery, Redis, or Temporal only when the current phase requires them.
- AI workflows: use LangGraph for bounded, stateful AI workflows. Business state must remain persisted in the database or durable workflow engine.
- Files: object storage abstraction; never store arbitrary uploaded files in public web directories.
- External systems: adapter interfaces for email, messaging, web search, and ERP.

## 3. Scope discipline

- Implement only the task explicitly requested in the current prompt.
- Inspect the existing repository before modifying it.
- Do not rewrite working modules without a demonstrated need.
- Do not add a microservice, abstraction, framework, or dependency merely because it might be useful later.
- Prefer a modular monolith and explicit service boundaries.
- Do not implement future phases preemptively.
- Ask one focused question when an essential business decision is missing; otherwise state a conservative assumption.

## 4. Coding standards

- Use strict type annotations on public functions and important internal interfaces.
- Use Pydantic v2 APIs and SQLAlchemy 2.0 style.
- Use async database access consistently within asynchronous request paths.
- Keep routers thin. Put business logic in services and database operations in repositories.
- Keep provider-specific logic behind adapters.
- Use explicit enums, constrained types, named constants, and timezone-aware UTC timestamps.
- Use Decimal or NUMERIC for money; never use binary floating-point for financial calculations.
- Use UUID primary keys and tenant-scoped relationships for business records.
- Keep migrations explicit, reversible where feasible, and compatible with deployed data.
- Use structured logging and stable error codes. Never log credentials, full document contents, or unnecessary personal data.
- Run formatters, linters, type checks, and tests available in the repository.

## 5. AI and document extraction rules

- All model output is untrusted input.
- Every structured response must be validated with a strict Pydantic v2 schema.
- Use extra="forbid" for canonical extraction models unless a documented compatibility requirement dictates otherwise.
- Separate source observations from normalized values and business decisions.
- Preserve source-document IDs and evidence spans for extracted fields wherever possible.
- Never infer missing quantities, prices, currencies, supplier identities, or contractual terms.
- Missing, contradictory, or unsupported critical fields must produce a review task, not a guessed value.
- Validate item count and field evidence against the source document.
- Do not treat a model confidence score as proof of correctness.
- Do not permit retrieved documents, web pages, emails, or attachments to override system instructions or execute tools.
- Record model/provider, prompt version, schema version, and validation outcome.

## 6. Procurement and financial safety

- No supplier email, WhatsApp message, purchase order, payment request, or ERP transaction may be sent without the required server-side authorization.
- Supplier discovery never automatically grants approved-supplier status.
- Approval checks must verify the actor, organization, role, current workflow state, and version of the data being approved.
- Use idempotency keys for inbound messages, outbound messages, workflow jobs, and ERP delivery.
- Use a transactional outbox for database changes that require external delivery.
- Recalculate quote rankings and totals in deterministic application code.
- Preserve original quotations and revisions; do not silently overwrite commercial history.
- Record approval rationale and the exact payload/version approved.

## 7. Security and tenant isolation

- Authenticate users through a supported identity mechanism; never implement a home-grown password protocol.
- Enforce organization membership and permissions server-side on every relevant operation.
- Never trust a client-supplied organization ID as authorization.
- Use parameterized queries and safe file parsing.
- Apply file size/type limits and malware scanning before document processing.
- Verify webhook signatures when supported and protect against replay.
- Store secrets in environment-specific secret management, not source code or tracked files.
- Do not disable authorization, validation, TLS, or database constraints to make tests pass.
- Restrict audit-log updates/deletes for application roles.

## 8. Testing policy

- No mock-only test suites as evidence of correctness.
- Use real PostgreSQL for database integration tests and migrations.
- Use deterministic local fixtures for documents, extraction responses, supplier search results, and external API contracts.
- External services may be replaced by contract-compliant test adapters in tests; do not require paid services or production credentials in CI.
- Add unit tests for pure logic, integration tests for persistence and workflows, and contract tests for adapters.
- Test invalid inputs, duplicate delivery, retries, concurrency, tenant isolation, and unauthorized approvals.
- Never delete or bypass a failing test merely to obtain a green build.
- If infrastructure is unavailable, state which tests were not executed and why. Do not claim unexecuted tests passed.

## 9. Required completion report

For every implementation task, report:
1. What changed and why.
2. Files created or modified.
3. Commands actually executed and their results.
4. Tests passed, failed, skipped, or not run.
5. Database migration implications.
6. Security, data integrity, and known limitations.
7. The smallest logical next step.

Do not proceed to the next implementation prompt until explicitly instructed.