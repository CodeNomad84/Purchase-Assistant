// The quotation form previews line totals with exact decimal arithmetic (no floats). The server
// recomputes and is authoritative; this only guards the preview against float drift.
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import ts from "typescript";

const source = readFileSync(fileURLToPath(new URL("../src/lib/decimal.ts", import.meta.url)), "utf8");
const out = mkdtempSync(join(tmpdir(), "decimal-test-"));
writeFileSync(
  join(out, "decimal.mjs"),
  ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } })
    .outputText,
);
const { lineTotal, sumAmounts, isDecimal } = await import(pathToFileURL(join(out, "decimal.mjs")).href);

test("line totals are exact decimals with 4 places", () => {
  assert.equal(lineTotal("3", "0.1"), "0.3000"); // 3 * 0.1 is 0.30000000000000004 in floats
  assert.equal(lineTotal("100", "0.1234"), "12.3400");
  assert.equal(lineTotal("50", "1.5"), "75.0000");
  assert.equal(lineTotal("0.333333", "10"), "3.3333");
});

test("rounding is half-even, like the server", () => {
  assert.equal(lineTotal("0.5", "0.0001"), "0.0000"); // 0.00005 -> even neighbour
  assert.equal(lineTotal("1.5", "0.0001"), "0.0002"); // 0.00015 -> 0.0002
  assert.equal(lineTotal("2.5", "0.0001"), "0.0002"); // 0.00025 -> 0.0002
});

test("sums stay exact and invalid input yields null", () => {
  assert.equal(sumAmounts(["12.3400", "75.0000"]), "87.3400");
  assert.equal(sumAmounts(["0.1000", "0.2000"]), "0.3000");
  assert.equal(lineTotal("abc", "1"), null);
  assert.equal(lineTotal("-1", "1"), null);
  assert.equal(isDecimal("1,5"), false);
  assert.equal(lineTotal("1000000", "999999.9999"), "999999999900.0000");
});
