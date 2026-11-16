// The browser checks the shared password policy before submitting; the API re-validates it.
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import ts from "typescript";

const lib = fileURLToPath(new URL("../src/lib/", import.meta.url));
const out = mkdtempSync(join(tmpdir(), "password-test-"));
const source = readFileSync(join(lib, "password.ts"), "utf8");
const js = ts
  .transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
  })
  .outputText;
writeFileSync(join(out, "password.mjs"), js);
const { passwordIssues } = await import(pathToFileURL(join(out, "password.mjs")).href);

test("accepts a strong password", () => {
  assert.deepEqual(passwordIssues("Correct-Horse-9"), []);
});

test("reports every failed rule in the backend order", () => {
  assert.deepEqual(passwordIssues("abc"), [
    "min_length",
    "uppercase",
    "digit",
    "special",
  ]);
  assert.deepEqual(passwordIssues("ABC1!"), ["min_length", "lowercase"]);
  assert.deepEqual(passwordIssues("with space1A!"), ["whitespace"]);
});

test("rejects bcrypt's 72-byte ceiling instead of truncating", () => {
  assert.deepEqual(passwordIssues(`A1!a${"x".repeat(69)}`), ["max_bytes"]);
  assert.deepEqual(passwordIssues(`A1!a${"é".repeat(35)}`), ["max_bytes"]);
});
