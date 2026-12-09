// Dependency-free tests for the pure client route policy. The policy is a UX guard only; the
// backend authorizes every request again.
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import ts from "typescript";

const lib = fileURLToPath(new URL("../src/lib/", import.meta.url));
const out = mkdtempSync(join(tmpdir(), "access-test-"));
for (const name of ["settings", "access"]) {
  const source = readFileSync(join(lib, `${name}.ts`), "utf8");
  const js = ts
    .transpileModule(source, {
      compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
    })
    .outputText.replace(/from "\.\/([\w.]+)"/g, 'from "./$1.mjs"');
  writeFileSync(join(out, `${name}.mjs`), js);
}
const { accessBlockReason, accessForPath, permissionsSatisfied } = await import(
  pathToFileURL(join(out, "access.mjs")).href
);

const ON = { sales_enabled: true, procurement_enabled: true };
const SALES_ONLY = { sales_enabled: true, procurement_enabled: false };
const PROCUREMENT_ONLY = { sales_enabled: false, procurement_enabled: true };

test("shared surfaces are not tied to either business capability", () => {
  for (const path of [
    "/",
    "/assistant",
    "/dashboard",
    "/upload",
    "/catalog",
    "/catalog/product-1",
    "/discovery",
    "/history",
    "/settings",
    "/admin/members",
  ]) {
    assert.equal(accessForPath(path)?.capability, undefined, path);
  }
  assert.deepEqual(accessForPath("/assistant")?.permissions, ["catalog.read"]);
  assert.deepEqual(accessForPath("/dashboard")?.permissions, ["catalog.read"]);
  assert.deepEqual(accessForPath("/upload")?.permissions, ["catalog.import"]);
  assert.deepEqual(accessForPath("/catalog/product-1")?.permissions, ["catalog.read"]);
  assert.deepEqual(accessForPath("/admin/members")?.permissions, [
    "organization.members.read",
  ]);
});

test("procurement module routes require procurement_enabled", () => {
  for (const path of [
    "/rfqs",
    "/rfqs/inquiry-1",
    "/rfqs/new",
    "/rfqs/inquiry-1/edit",
    "/quotations",
    "/quotations/new",
    "/quotations/import",
    "/comparison",
    "/comparison/compare-1",
    "/review",
    "/review/approval-1",
  ]) {
    assert.equal(accessForPath(path)?.capability, "procurement_enabled", path);
  }
});

test("sales module routes require sales_enabled, including customer quotations", () => {
  for (const path of [
    "/customers",
    "/sales/requests",
    "/sales/requests/request-1",
    "/customer-quotes/quote-1",
  ]) {
    assert.equal(accessForPath(path)?.capability, "sales_enabled", path);
  }
});

test("route matching is boundary-aware and exact manage routes win", () => {
  assert.equal(accessForPath("/rfqsx"), null);
  assert.equal(accessForPath("/catalog-extra"), null);
  assert.equal(accessForPath("/customers-archive"), null);

  assert.deepEqual(accessForPath("/rfqs")?.permissions, ["inquiry.read"]);
  assert.deepEqual(accessForPath("/rfqs/new")?.permissions, ["inquiry.manage"]);
  assert.deepEqual(accessForPath("/rfqs/inquiry-1/edit")?.permissions, ["inquiry.manage"]);
  assert.deepEqual(accessForPath("/rfqs/inquiry-1/edit/")?.permissions, ["inquiry.manage"]);
  assert.deepEqual(accessForPath("/quotations")?.permissions, ["quote.read"]);
  assert.deepEqual(accessForPath("/quotations/new")?.permissions, ["quote.manage"]);
  assert.deepEqual(accessForPath("/quotations/import")?.permissions, ["quote.manage"]);
  assert.deepEqual(accessForPath("/comparison")?.permissions, ["comparison.read"]);
});

test("any-permission routes accept each backend permission individually", () => {
  assert.equal(permissionsSatisfied(accessForPath("/review"), ["approval.submit"]), true);
  assert.equal(permissionsSatisfied(accessForPath("/review"), ["approval.review"]), true);
  assert.equal(permissionsSatisfied(accessForPath("/review"), ["approval.read_all"]), true);
  assert.equal(permissionsSatisfied(accessForPath("/review"), ["quote.read"]), false);

  assert.equal(permissionsSatisfied(accessForPath("/customers"), ["customer.manage"]), true);
  assert.equal(
    permissionsSatisfied(accessForPath("/sales/requests"), ["customer_quote.manage"]),
    true,
  );
  assert.equal(
    permissionsSatisfied(accessForPath("/sales/requests"), ["customer_quote.read"]),
    true,
  );
});

test("capability wins over permission so a disabled module gets the right message", () => {
  assert.equal(accessBlockReason("/rfqs", SALES_ONLY, [], true, false), "capability");
  assert.equal(accessBlockReason("/rfqs", SALES_ONLY, ["inquiry.read"], true, false), "capability");
  assert.equal(
    accessBlockReason("/review", SALES_ONLY, ["approval.review"], true, false),
    "capability",
  );
  assert.equal(accessBlockReason("/customers", PROCUREMENT_ONLY, [], true, false), "capability");
  assert.equal(
    accessBlockReason("/customer-quotes/q1", PROCUREMENT_ONLY, ["customer_quote.read"], true, false),
    "capability",
  );
});

test("shared surfaces stay open when either or both module switches are off", () => {
  for (const capabilities of [
    SALES_ONLY,
    PROCUREMENT_ONLY,
    { sales_enabled: false, procurement_enabled: false },
  ]) {
    assert.equal(accessBlockReason("/upload", capabilities, ["catalog.import"], true, false), null);
    assert.equal(accessBlockReason("/catalog", capabilities, ["catalog.read"], true, false), null);
    assert.equal(accessBlockReason("/discovery", capabilities, ["catalog.read"], true, false), null);
    assert.equal(accessBlockReason("/history", capabilities, ["catalog.read"], true, false), null);
    assert.equal(accessBlockReason("/settings", capabilities, [], true, false), null);
  }
});

test("a successful, empty permission response blocks routes with a required permission", () => {
  assert.equal(accessBlockReason("/", ON, [], true, false), "permission");
  assert.equal(accessBlockReason("/upload", ON, [], true, false), "permission");
  assert.equal(accessBlockReason("/catalog", ON, ["catalog.import"], true, false), "permission");
  assert.equal(accessBlockReason("/rfqs", ON, ["quote.read"], true, false), "permission");
  assert.equal(
    accessBlockReason("/admin/members", ON, ["organization.configure"], true, false),
    "permission",
  );
});

test("loading permissions or a failed /me lookup fails open", () => {
  assert.equal(accessBlockReason("/rfqs", ON, [], false, false), null);
  assert.equal(accessBlockReason("/rfqs", ON, [], true, true), null);
  assert.equal(accessBlockReason("/upload", ON, [], true, true), null);
  assert.equal(accessBlockReason("/admin/members", ON, [], true, true), null);
});

test("settings and platform administration are not permission routes centrally", () => {
  assert.equal(accessBlockReason("/settings", ON, [], true, false), null);
  assert.equal(accessBlockReason("/admin/platform", ON, [], true, false), null);
});

