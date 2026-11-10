// The customer-quotation download menu builds the API path and the saved filename on the client,
// because a cross-origin browser may not see the server's Content-Disposition header. These tests
// pin both rules: the documented endpoint and a filename that can never escape or mislead.
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import ts from "typescript";

const source = readFileSync(fileURLToPath(new URL("../src/lib/download.ts", import.meta.url)), "utf8");
const out = mkdtempSync(join(tmpdir(), "download-test-"));
writeFileSync(
  join(out, "download.mjs"),
  ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } })
    .outputText,
);
const { quoteDocumentPath, filenameFromDisposition, safeFilename, documentFilename, QUOTE_DOCUMENT_FORMATS } =
  await import(pathToFileURL(join(out, "download.mjs")).href);

test("PDF and Word address the quotation document endpoint the API exposes", () => {
  assert.deepEqual([...QUOTE_DOCUMENT_FORMATS], ["pdf", "docx"]);
  assert.equal(
    quoteDocumentPath("6f1c2f5e-0a1b-4c3d-8e9f-0123456789ab", "pdf"),
    "/api/v1/customer-quotes/6f1c2f5e-0a1b-4c3d-8e9f-0123456789ab/document?format=pdf",
  );
  assert.equal(
    quoteDocumentPath("6f1c2f5e-0a1b-4c3d-8e9f-0123456789ab", "docx"),
    "/api/v1/customer-quotes/6f1c2f5e-0a1b-4c3d-8e9f-0123456789ab/document?format=docx",
  );
});

test("the server's Content-Disposition name wins when the header is visible", () => {
  assert.equal(
    documentFilename('attachment; filename="CQ-2026-0001.docx"', "OTHER-1", "q1", "docx"),
    "CQ-2026-0001.docx",
  );
  assert.equal(
    documentFilename('inline; filename="CQ-2026-0001.pdf"', null, "q1", "pdf"),
    "CQ-2026-0001.pdf",
  );
});

test("without an exposed header the name matches what the server would have sent", () => {
  assert.equal(documentFilename(null, "CQ-2026-0001", "q1", "docx"), "CQ-2026-0001.docx");
  assert.equal(documentFilename(null, "  CQ-2026-0001  ", "q1", "pdf"), "CQ-2026-0001.pdf");
  assert.equal(documentFilename(null, null, "quote-id", "docx"), "customer-quote-quote-id.docx");
  assert.equal(documentFilename(null, "", "quote-id", "pdf"), "customer-quote-quote-id.pdf");
});

test("filenames are read in quoted, unquoted and RFC 5987 forms", () => {
  assert.equal(filenameFromDisposition('attachment; filename="a b.pdf"'), "a b.pdf");
  assert.equal(filenameFromDisposition("attachment; filename=CQ-1.docx"), "CQ-1.docx");
  assert.equal(filenameFromDisposition("attachment; filename*=UTF-8''CQ%20-1.docx"), "CQ -1.docx");
  assert.equal(filenameFromDisposition(null), null);
  assert.equal(filenameFromDisposition("attachment"), null);
  assert.equal(filenameFromDisposition('attachment; filename=""'), null);
});

test("a filename can never escape a folder or carry control characters", () => {
  const traversal = documentFilename(null, "../../etc/passwd", "q1", "pdf");
  assert.ok(!traversal.includes("/"));
  assert.ok(!traversal.includes("\\"));
  assert.ok(traversal.endsWith(".pdf"));

  assert.equal(documentFilename(null, "CQ/2026", "q1", "docx"), "CQ-2026.docx");
  assert.equal(safeFilename("a\u0000b.pdf", "fallback.pdf"), "ab.pdf");
  assert.equal(safeFilename("   ", "fallback.pdf"), "fallback.pdf");
  assert.equal(safeFilename("..", "fallback.pdf"), "fallback.pdf");
});

test("a Persian quotation reference keeps its characters", () => {
  assert.equal(documentFilename(null, "پیش‌فاکتور-۱", "q1", "docx"), "پیش‌فاکتور-۱.docx");
});
