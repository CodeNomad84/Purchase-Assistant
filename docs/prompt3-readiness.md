# Prompt 3 — Readiness Assessment

**Verdict: Prompt 3 may begin on this codebase; it should not be *deployed* until the items below marked "before go-live" are done.** No critical or high-severity defect is known in the Prompt 2 scope.

## What Prompt 3 can rely on
- Real session authentication with a server-resolved principal (user, organization, roles, permissions) on every request.
- Tenant-scoped repositories, append-only audit log, CSRF-protected writes.
- Upload pipeline with scan-before-store and fail-closed behaviour; content-addressed private storage.
- Organization settings, capability flags (`require_capability`) and bilingual (en/fa, LTR/RTL) UI foundations.
- Repeatable browser acceptance suites and an isolated stack launcher.

## Gaps (ordered)
1. **Before go-live:** one verified login against the chosen real IdP (claims, logout endpoint, MFA policy).
2. **Before go-live:** production ClamAV setup and monitoring (signature freshness, timeouts, capacity).
3. **Before go-live:** rate limiting for login/callback/upload.
4. **Soon:** minimal role/user administration with audit (today only operator seed can grant `organization.configure`).
5. **Soon:** shared client data cache only if measurements justify it (A2.1 found none needed in production builds).
6. **Later:** nonce-based CSP, Next.js upgrade (postcss advisory), Persian translations for remaining pages, CI job running `e2e/` (needs Playwright installed).

## Not started (by instruction)
Phase B Document Extraction Engine; no AI/LLM extraction code was added.
