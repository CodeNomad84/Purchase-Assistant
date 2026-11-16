// Regression guard for the A2.1 fix: data-loading effects must not depend on the translation
// object (it changes with the effective language, which would refetch catalog/import data).
// Behavioural coverage (request counts across a language switch) lives in ../e2e/.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

const pages = [
  "page.tsx",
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

for (const page of pages) {
  test(`${page}: effect dependency arrays exclude translations`, () => {
    const source = read(page);
    const deps = [...source.matchAll(/\}, \[([^\]]*)\]\);/g)].map((m) => m[1]);
    assert.ok(deps.length > 0);
    for (const list of deps) {
      assert.doesNotMatch(list, /(^|[\s,])(m|t)([\s,]|$)/, `dependency list [${list}] has translations`);
    }
    assert.match(source, /useMessagesRef\(\)/);
  });
}
