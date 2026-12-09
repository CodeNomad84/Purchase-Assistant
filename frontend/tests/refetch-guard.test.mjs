// Regression guard for the A2.1 fix: data-loading effects must not depend on the translation
// object (it changes with the effective language, which would refetch catalog/import data).
// Behavioural coverage (request counts across a language switch) lives in ../e2e/.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

const pages = [
  "discovery/page.tsx",
  "history/page.tsx",
  "settings/page.tsx",
  "catalog/page.tsx",
  "catalog/[id]/page.tsx",
  "upload/page.tsx",
  "admin/members/page.tsx",
  "admin/platform/page.tsx",
  "comparison/page.tsx",
  "comparison/[id]/page.tsx",
  "review/page.tsx",
  "review/[id]/page.tsx",
  "rfqs/page.tsx",
  "rfqs/[id]/page.tsx",
  "rfqs/[id]/edit/page.tsx",
  "quotations/page.tsx",
  "quotations/new/page.tsx",
  "quotations/[id]/page.tsx",
  "quotations/import/page.tsx",
  "customers/page.tsx",
  "sales/requests/page.tsx",
  "sales/requests/[id]/page.tsx",
  "customer-quotes/[id]/page.tsx",
];
const read = (p) => readFileSync(fileURLToPath(new URL(`../src/app/${p}`, import.meta.url)), "utf8");
// The landing page is a thin wrapper around this component; the loader (and its effects) moved
// there, so the guard follows the code that actually fetches.
const readComponent = (p) =>
  readFileSync(fileURLToPath(new URL(`../src/components/${p}`, import.meta.url)), "utf8");

// Two spellings of the same thing: an inline effect body, and a named loader. Both must keep
// translations out of the dependency list.
const DEP_LISTS = [
  /\},\s*\[([^\]]*)\]\s*\)/g,
  /useEffect\(\s*[A-Za-z_$][\w$]*\s*,\s*\[([^\]]*)\]\s*\)/g,
];
const depLists = (source) => DEP_LISTS.flatMap((re) => [...source.matchAll(re)].map((m) => m[1]));

const subjects = [
  ...pages.map((p) => [p, () => read(p)]),
  ["components/CommandCenter.tsx", () => readComponent("CommandCenter.tsx")],
];

for (const [page, load] of subjects) {
  test(`${page}: effect dependency arrays exclude translations`, () => {
    const source = load();
    const deps = depLists(source);
    assert.ok(deps.length > 0);
    for (const list of deps) {
      assert.doesNotMatch(list, /(^|[\s,])(m|t)([\s,]|$)/, `dependency list [${list}] has translations`);
    }
    assert.match(source, /useMessagesRef\(\)/);
  });
}
