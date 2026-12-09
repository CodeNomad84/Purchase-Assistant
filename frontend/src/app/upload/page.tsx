"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  ApiError,
  apiGet,
  apiPost,
  apiUpload,
  type DetectedLine,
  type DetectionCommitPayload,
  type DocDetection,
  type FromImportResult,
  type ImportJob,
  type ImportListItem,
  type ReviewedLine,
} from "@/lib/api";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { currencyLabel, formatAmount, formatDate, localizeDigits } from "@/lib/format";
import { lineTotal, sumAmounts } from "@/lib/decimal";
import type { Messages } from "@/lib/messages";
import { useUser } from "@/lib/user";
import { Alert, Badge, errorText, humanize } from "@/components/ui";

const MAX_BYTES = 20 * 1024 * 1024;
const EXTENSIONS = [".csv", ".xlsx", ".xls", ".docx", ".pdf", ".png", ".jpg", ".jpeg"];
const ENCODINGS = [
  ["utf-8-sig", "UTF-8"],
  ["cp1252", "Windows-1252"],
  ["latin-1", "ISO-8859-1"],
  ["utf-16", "UTF-16"],
  ["cp1256", "Windows-1256 (Arabic/Persian)"],
];
const STATUS_TONE: Record<string, "green" | "blue" | "slate" | "red" | "amber"> = {
  accepted: "green",
  review: "amber",
  rejected: "red",
  skipped: "slate",
};
const META_FIELDS = [
  "title",
  "document_number",
  "document_date",
  "supplier_name",
  "customer_name",
  "currency",
] as const;
/** A reading below half confidence is shown as needing a human look, not as a failure. */
const confidenceTone = (value: number): "green" | "amber" | "red" =>
  value >= 0.8 ? "green" : value >= 0.5 ? "amber" : "red";
// Columns of the review table, in document order. These keys are the API's field names, so a cell
// edit needs no translation layer between the grid and the payload.
const REVIEW_FIELDS = [
  "product_name",
  "technical_spec",
  "maker_brand",
  "part_number",
  "supplier_name",
  "unit",
  "quantity",
  "unit_price",
  "currency",
] as const;
type ReviewField = (typeof REVIEW_FIELDS)[number];
type ReviewRow = { key: string; check: boolean } & Record<ReviewField, string>;
const DECIMAL_FIELDS: readonly ReviewField[] = ["quantity", "unit_price"];
let rowSeq = 0;
function nextKey(): string {
  rowSeq += 1;
  return `row-${rowSeq}`;
}
/** The reader's rows, as editable text. Supplier/currency come from the document header when it
 * prints them: that is the document's own label, not a guess, and the reviewer can change it. */
function toReviewRows(detection: DocDetection): ReviewRow[] {
  const supplier = detection.metadata.supplier_name ?? "";
  const currency = detection.metadata.currency ?? "";
  return detection.lines.map((line: DetectedLine) => ({
    key: nextKey(),
    check: line.needs_review || line.confidence < 0.5,
    product_name: line.name ?? "",
    technical_spec: line.description ?? "",
    maker_brand: line.manufacturer ?? "",
    part_number: line.product_code ?? "",
    supplier_name: supplier,
    unit: line.unit ?? "",
    quantity: line.quantity ?? "",
    unit_price: line.unit_price ?? "",
    currency: line.currency ?? currency,
  }));
}
function emptyReviewRow(supplier: string, currency: string): ReviewRow {
  return {
    key: nextKey(),
    check: false,
    product_name: "",
    technical_spec: "",
    maker_brand: "",
    part_number: "",
    supplier_name: supplier,
    unit: "",
    quantity: "",
    unit_price: "",
    currency,
  };
}
/** Empty cells travel as null: the server treats "no value" and "cleared value" identically. */
function toReviewedLine(row: ReviewRow): ReviewedLine {
  const cell = (field: ReviewField) => row[field].trim() || null;
  return {
    product_name: cell("product_name"),
    technical_spec: cell("technical_spec"),
    maker_brand: cell("maker_brand"),
    part_number: cell("part_number"),
    supplier_name: cell("supplier_name"),
    quantity: cell("quantity"),
    unit: cell("unit"),
    unit_price: cell("unit_price"),
    total_price: lineTotal(row.quantity.trim(), row.unit_price.trim()),
    currency: cell("currency"),
  };
}
function validateFile(file: File, m: Messages): string | null {
  const lower = file.name.toLowerCase();
  if (!EXTENSIONS.some((e) => lower.endsWith(e))) return m.upload.wrongType;
  if (file.size > MAX_BYTES) return m.upload.tooLarge;
  return null;
}

export default function UploadPage() {
  const { current } = useUser();
  const { t: m, locale, org } = useI18n();
  const messagesRef = useMessagesRef();
  const numberFormat = org?.settings.number_format ?? "locale";
  const num = (n: number | string) => localizeDigits(String(n), locale);
  // "skipped" = the operator's MALWARE_SCAN_ENABLED kill switch waived the verdict; it must not
  // be shown as "not configured" (which only happens when no scanner is set up at all).
  const scanLabel = (status: string): string =>
    ({ clean: m.upload.scanClean, skipped: m.upload.scanSkipped })[status] ?? m.upload.scanNone;
  const email = current?.email;
  const [job, setJob] = useState<ImportJob | null>(null);
  const [detection, setDetection] = useState<DocDetection | null>(null);
  const [pending, setPending] = useState<File | null>(null);
  const [recent, setRecent] = useState<ImportListItem[]>([]);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [encoding, setEncoding] = useState("");
  const [dragging, setDragging] = useState(false);
  const [acknowledged, setAcknowledged] = useState(false);
  const [draftMapping, setDraftMapping] = useState<Record<string, string>>({});
  const [reviewRows, setReviewRows] = useState<ReviewRow[]>([]);
  const [reviewAck, setReviewAck] = useState(false);
  const [reviewNeedsAck, setReviewNeedsAck] = useState(false);
  // Upload -> search: what the web said about each product this import created, and which engine
  // the member asked for ("" = let the server pick, exactly like the discovery page).
  const [followUp, setFollowUp] = useState<FromImportResult | null>(null);
  const [followUpMode, setFollowUpMode] = useState<"" | "free" | "paid">("");
  const input = useRef<HTMLInputElement>(null);

  const loadRecent = useCallback(() => {
    if (!email) return;
    apiGet<ImportListItem[]>("/api/v1/imports", email)
      .then(setRecent)
      .catch((e: unknown) => setError(errorText(e, messagesRef.current)));
  }, [email, messagesRef]);
  useEffect(loadRecent, [loadRecent]);

  const show = (next: ImportJob) => {
    setJob(next);
    setDraftMapping(next.preview.mapping);
    setAcknowledged(false);
    // Results from another import would be misread against this file, so they never survive it.
    setFollowUp((prev) => (prev && prev.job_id === next.id ? prev : null));
  };

  async function run<T>(label: string, task: () => Promise<T>): Promise<T | undefined> {
    setBusy(label);
    setError(null);
    try {
      return await task();
    } catch (e) {
      setError(errorText(e, m));
      return undefined;
    } finally {
      setBusy(null);
    }
  }

  async function upload(file: File) {
    if (!email) {
      setError(m.upload.noUser);
      return;
    }
    const problem = validateFile(file, m);
    if (problem) {
      setError(problem);
      return;
    }
    const form = new FormData();
    form.append("file", file);
    if (encoding) form.append("encoding", encoding);
    // Step 1: read the document and show what it looks like. No import job, no stored data.
    const read = await run(m.upload.detect.reading, () =>
      apiUpload<DocDetection>("/api/v1/imports/detect", form, email),
    );
    if (read) {
      setDetection(read);
      setPending(file);
      setJob(null);
      setReviewRows(toReviewRows(read));
      setReviewAck(false);
      setReviewNeedsAck(false);
    }
  }

  /** Step 2: the operator accepted the reading, so run the real (re-computable) import preview. */
  async function startImport() {
    if (!email || !pending) return;
    const form = new FormData();
    form.append("file", pending);
    if (encoding) form.append("encoding", encoding);
    const result = await run(m.upload.uploading, () =>
      apiUpload<ImportJob>("/api/v1/imports", form, email),
    );
    if (result) {
      show(result);
      setDetection(null);
      setPending(null);
      loadRecent();
    }
  }

  function discard() {
    setDetection(null);
    setPending(null);
    setReviewRows([]);
  }

  function editCell(key: string, field: ReviewField, value: string) {
    setReviewRows((rows) =>
      rows.map((row) =>
        row.key === key ? { ...row, [field]: value, check: false } : row,
      ),
    );
  }

  function addRow() {
    const supplier = detection?.metadata.supplier_name ?? "";
    const currency = detection?.metadata.currency ?? "";
    setReviewRows((rows) => [...rows, emptyReviewRow(supplier, currency)]);
  }

  function deleteRow(key: string) {
    setReviewRows((rows) => rows.filter((row) => row.key !== key));
  }

  /** Commit the rows exactly as the reviewer left them; the server re-validates every cell. */
  async function commitReviewed() {
    if (!email || !detection || !pending) return;
    const payload: DetectionCommitPayload = {
      sha256: detection.sha256,
      acknowledge_skipped: reviewAck,
      lines: reviewRows.map(toReviewedLine),
    };
    const form = new FormData();
    form.append("file", pending);
    form.append("payload", JSON.stringify(payload));
    setBusy(m.upload.detect.review.importing);
    setError(null);
    try {
      const job = await apiUpload<ImportJob>("/api/v1/imports/detect/commit", form, email);
      show(job);
      setDetection(null);
      setPending(null);
      setReviewRows([]);
      loadRecent();
    } catch (e) {
      setError(errorText(e, messagesRef.current));
      // 409 IMPORT_INVALID_STATE means some rows cannot be imported: offer to skip them rather
      // than making the reviewer hunt for the one bad row.
      if (e instanceof ApiError && e.code === "IMPORT_INVALID_STATE") setReviewNeedsAck(true);
    } finally {
      setBusy(null);
    }
  }

  async function open(id: string) {
    if (!email) return;
    const result = await run(m.upload.uploading, () =>
      apiGet<ImportJob>(`/api/v1/imports/${id}`, email),
    );
    if (result) show(result);
  }

  async function applyMapping() {
    if (!email || !job) return;
    const result = await run(m.upload.uploading, () =>
      apiPost<ImportJob>(`/api/v1/imports/${job.id}/preview`, { mapping: draftMapping }, email),
    );
    if (result) show(result);
  }

  async function confirm() {
    if (!email || !job || !job.preview.preview_sha256) return;
    const sha = job.preview.preview_sha256;
    const result = await run(m.upload.confirming, () =>
      apiPost<ImportJob>(
        `/api/v1/imports/${job.id}/confirm`,
        { preview_sha256: sha, acknowledge_rejected_rows: acknowledged },
        email,
      ),
    );
    if (result) {
      show(result);
      loadRecent();
    }
  }

  async function cancel() {
    if (!email || !job) return;
    const result = await run(m.upload.cancel, () =>
      apiPost<ImportJob>(`/api/v1/imports/${job.id}/cancel`, {}, email),
    );
    if (result) {
      show(result);
      loadRecent();
    }
  }

  /** Upload -> search: one grounded web search per product this confirmed import created. */
  async function searchSuppliers() {
    if (!email || !job || job.status !== "confirmed") return;
    const result = await run(m.upload.searchingSuppliers, () =>
      apiPost<FromImportResult>(
        `/api/v1/searches/from-import/${job.id}`,
        // Omitting the mode is meaningful: the server then prefers the paid engine when it is
        // configured and falls back to the keyless free one, the same rule a typed search follows.
        followUpMode ? { mode: followUpMode } : {},
        email,
      ),
    );
    if (result) setFollowUp(result);
  }

  const pv = job?.preview;
  const mappingChanged =
    pv !== undefined && JSON.stringify(draftMapping) !== JSON.stringify(pv.mapping);
  // Live totals for the review grid: the same exact-decimal helpers the quotation form uses, so
  // what the reviewer sees is what the server will recompute.
  const reviewTotals = reviewRows
    .map((row) => lineTotal(row.quantity.trim(), row.unit_price.trim()))
    .filter((value): value is string => value !== null);
  const reviewSum = reviewTotals.length > 0 ? sumAmounts(reviewTotals) : null;
  const reviewCurrencies = new Set(
    reviewRows
      .filter((row) => row.unit_price.trim())
      .map((row) => row.currency.trim().toUpperCase()),
  );
  const reviewMixed = reviewCurrencies.size > 1;
  const reviewCanImport = reviewRows.some((row) => row.product_name.trim() !== "");

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold">{m.upload.title}</h1>
        <p className="mt-1 max-w-3xl text-sm text-slate-600">{m.upload.intro}</p>
      </div>

      <div className="flex flex-wrap items-end gap-4">
        <div
          role="button"
          tabIndex={0}
          aria-label={m.upload.dropPrompt}
          onClick={() => input.current?.click()}
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault();
              input.current?.click();
            }
          }}
          onDragOver={(e) => {
            e.preventDefault();
            setDragging(true);
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={(e) => {
            e.preventDefault();
            setDragging(false);
            const file = e.dataTransfer.files[0];
            if (file) void upload(file);
          }}
          className={`flex min-w-[18rem] flex-1 cursor-pointer flex-col items-center justify-center rounded-lg border-2 border-dashed px-6 py-10 text-center ${
            dragging ? "border-blue-600 bg-blue-50" : "border-slate-300 bg-white"
          }`}
        >
          <span className="font-medium">{m.upload.dropPrompt}</span>
          <span className="mt-1 text-sm text-slate-500">{m.upload.dropFormats}</span>
          <input
            ref={input}
            type="file"
            accept=".csv,.xlsx,.xls,.docx,.pdf,.png,.jpg,.jpeg"
            className="sr-only"
            tabIndex={-1}
            onChange={(e) => {
              const file = e.target.files?.[0];
              if (file) void upload(file);
              e.target.value = "";
            }}
          />
        </div>
        <label className="text-sm">
          <span className="block text-slate-600">{m.upload.encoding}</span>
          <select
            value={encoding}
            onChange={(e) => setEncoding(e.target.value)}
            className="mt-1 rounded border border-slate-300 bg-white px-2 py-1.5"
          >
            <option value="">{m.upload.encodingAuto}</option>
            {ENCODINGS.map(([v, l]) => (
              <option key={v} value={v}>
                {l}
              </option>
            ))}
          </select>
        </label>
      </div>

      {busy && (
        <p role="status" className="text-sm text-slate-700">
          {busy}
        </p>
      )}
      {error && <Alert title={m.upload.requestFailed} message={error} />}

      {detection && (
        <section
          aria-labelledby="detect-title"
          className="space-y-4 rounded-lg border border-slate-200 bg-white p-4"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 id="detect-title" className="text-lg font-semibold">
              {m.upload.detect.title}: <span dir="auto">{detection.filename}</span>
            </h2>
            <div className="flex flex-wrap items-center gap-2">
              <Badge tone={detection.method === "ai" ? "blue" : "slate"}>
                {detection.method === "ai" ? m.upload.detect.methodAi : m.upload.detect.methodRules}
              </Badge>
              <Badge tone={confidenceTone(detection.confidence)}>
                {m.upload.detect.confidence} {num(Math.round(detection.confidence * 100))}%
              </Badge>
            </div>
          </div>

          <p className="text-sm text-slate-600">{m.upload.detect.saved}</p>

          <div>
            <h3 className="font-semibold">{m.upload.detect.type}</h3>
            <p className="mt-1">
              <Badge tone={detection.doc_type === "unknown" ? "slate" : "blue"}>
                {m.upload.detect.types[detection.doc_type] ?? detection.doc_type}
              </Badge>
            </p>
          </div>

          <dl className="grid gap-x-6 gap-y-1 text-sm sm:grid-cols-2">
            <div><dt className="inline text-slate-500">{m.upload.info.format}: </dt><dd className="inline">{detection.kind.toUpperCase()}</dd></div>
            <div><dt className="inline text-slate-500">{m.upload.info.size}: </dt><dd className="inline">{num((detection.size_bytes / 1024).toFixed(1))} KB</dd></div>
            <div><dt className="inline text-slate-500">{m.upload.info.parser}: </dt><dd className="inline" dir="ltr">{detection.parser_name ?? "—"} {detection.parser_version ?? ""}</dd></div>
            <div><dt className="inline text-slate-500">{m.upload.info.provenance}: </dt><dd className="inline font-mono text-xs" dir="ltr">{detection.sha256.slice(0, 16)}…</dd></div>
          </dl>

          {META_FIELDS.some((field) => detection.metadata[field]) && (
            <div>
              <h3 className="font-semibold">{m.upload.detect.metadata}</h3>
              <p className="text-sm text-slate-600">
                {m.upload.detect.metaSource[detection.metadata.source]}
              </p>
              <dl className="mt-1 grid gap-x-6 gap-y-1 text-sm sm:grid-cols-2">
                {META_FIELDS.filter((field) => detection.metadata[field]).map((field) => (
                  <div key={field}>
                    <dt className="inline text-slate-500">{m.upload.detect.meta[field]}: </dt>
                    <dd className="inline" dir="auto">{detection.metadata[field]}</dd>
                  </div>
                ))}
              </dl>
            </div>
          )}

          <div className="text-sm">
            <h3 className="font-semibold">{m.upload.detect.table}</h3>
            {detection.columns.length === 0 ? (
              <p className="mt-1 text-slate-700">{m.upload.detect.noTable}</p>
            ) : (
              <ul className="mt-1 list-disc space-y-1 ps-5 text-slate-700">
                <li dir="auto">{detection.columns.join(" · ")}</li>
                {detection.header_row !== null && (
                  <li>{m.upload.detect.headerRow}: {num(detection.header_row)}</li>
                )}
                {detection.preamble_rows_skipped > 0 && (
                  <li>{num(detection.preamble_rows_skipped)} {m.upload.detect.preambleSkipped}</li>
                )}
              </ul>
            )}
          </div>
          {detection.lines.length > 0 && (
            <>
              <dl className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                {Object.entries(m.upload.detect.counts).map(([key, label]) => (
                  <div key={key} className="rounded border border-slate-200 p-2">
                    <dt className="text-xs text-slate-600">{label}</dt>
                    <dd className="text-xl font-semibold tabular-nums">
                      {num(detection.counts[key] ?? 0)}
                    </dd>
                  </div>
                ))}
              </dl>
            </>
          )}

          <div className="space-y-2">
            <h3 className="font-semibold">
              {m.upload.detect.review.title}
              {reviewRows.length > 0 && ` (${num(reviewRows.length)})`}
            </h3>
            <p className="text-sm text-slate-600">{m.upload.detect.review.intro}</p>
            {detection.lines_truncated && (
              <p className="text-sm text-slate-600">{m.upload.detect.linesTruncated}</p>
            )}
            {reviewRows.length === 0 ? (
              <p className="text-sm text-slate-700">{m.upload.detect.review.empty}</p>
            ) : (
              <div className="overflow-x-auto rounded border border-slate-200">
                <table className="w-full min-w-[64rem] text-start text-sm">
                  <thead className="bg-slate-50 text-slate-600">
                    <tr>
                      <th scope="col" className="px-2 py-2 text-start">#</th>
                      {REVIEW_FIELDS.map((field) => (
                        <th key={field} scope="col" className="px-2 py-2 text-start">
                          {m.upload.detect.review.fields[field]}
                        </th>
                      ))}
                      <th scope="col" className="px-2 py-2 text-start">
                        {m.upload.detect.review.total}
                      </th>
                      <th scope="col" className="px-2 py-2 text-start">
                        <span className="sr-only">{m.upload.detect.review.deleteRow}</span>
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {reviewRows.map((row, index) => {
                      const total = lineTotal(row.quantity.trim(), row.unit_price.trim());
                      return (
                        <tr key={row.key} className="border-t border-slate-100 align-top">
                          <td className="px-2 py-2 tabular-nums text-slate-600">
                            {num(index + 1)}
                          </td>
                          {REVIEW_FIELDS.map((field) => (
                            <td key={field} className="px-1 py-1">
                              <input
                                value={row[field]}
                                onChange={(e) => editCell(row.key, field, e.target.value)}
                                aria-label={`${m.upload.detect.review.fields[field]} ${index + 1}`}
                                inputMode={DECIMAL_FIELDS.includes(field) ? "decimal" : "text"}
                                dir="auto"
                                className="min-h-[40px] w-full min-w-[6rem] rounded border border-slate-300 bg-white px-2 py-1 text-sm focus:border-blue-600 focus:outline-none"
                              />
                            </td>
                          ))}
                          <td className="px-2 py-2 tabular-nums" dir="auto">
                            {total === null
                              ? "—"
                              : `${formatAmount(total, locale, numberFormat)} ${currencyLabel(row.currency.trim().toUpperCase(), m)}`.trim()}
                            {row.check && (
                              <div className="mt-1">
                                <Badge tone="amber">{m.upload.detect.lowConfidence}</Badge>
                              </div>
                            )}
                          </td>
                          <td className="px-1 py-1">
                            <button
                              type="button"
                              onClick={() => deleteRow(row.key)}
                              aria-label={`${m.upload.detect.review.deleteRow} ${index + 1}`}
                              className="min-h-[40px] rounded border border-slate-300 px-2 text-slate-600"
                            >
                              ✕
                            </button>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
            <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
              <button
                type="button"
                onClick={addRow}
                className="min-h-[40px] rounded border border-slate-400 px-3"
              >
                + {m.upload.detect.review.addRow}
              </button>
              {reviewSum !== null && (
                <p>
                  <span className="text-slate-500">{m.upload.detect.review.rowsTotal}: </span>
                  <span className="font-medium tabular-nums">
                    {formatAmount(reviewSum, locale, numberFormat)}
                  </span>
                </p>
              )}
            </div>
            {reviewMixed && (
              <p className="text-sm text-amber-800">{m.upload.detect.mixedCurrency}</p>
            )}
            <p className="text-xs text-slate-600">{m.upload.detect.review.prefilled}</p>
            <p className="text-xs text-slate-600">{m.currencyNote}</p>
          </div>
          {detection.issues.length > 0 && (
            <div>
              <h3 className="font-semibold">{m.upload.detect.issues}</h3>
              <ul className="mt-1 list-disc space-y-1 ps-5 text-sm">
                {detection.issues.map((issue, index) => (
                  <li
                    key={index}
                    className={issue.severity === "error" ? "text-red-800" : "text-amber-800"}
                  >
                    {m.upload.issues[issue.code] ?? issue.message}
                  </li>
                ))}
              </ul>
            </div>
          )}

          <details className="text-sm">
            <summary className="cursor-pointer font-semibold">{m.upload.detect.reasons}</summary>
            <ul className="mt-1 list-disc space-y-1 ps-5 text-slate-700" dir="auto">
              {detection.reasons.map((reason, index) => (
                <li key={index}>{reason}</li>
              ))}
            </ul>
            <p className="mt-2 font-semibold">{m.upload.detect.aiTrace}</p>
            {detection.ai ? (
              <p className="text-slate-700" dir="ltr">
                {detection.ai.provider} / {detection.ai.model} ·{" "}
                {m.upload.detect.aiOutcome[detection.ai.outcome]} ·{" "}
                {detection.ai.prompt_version} / {detection.ai.schema_version}
                {detection.ai.error ? ` · ${detection.ai.error}` : ""}
              </p>
            ) : (
              <p className="text-slate-700">{m.upload.detect.noAi}</p>
            )}
          </details>

          {reviewNeedsAck && (
            <label className="flex items-start gap-2 text-sm">
              <input
                type="checkbox"
                checked={reviewAck}
                onChange={(e) => setReviewAck(e.target.checked)}
                className="mt-1"
              />
              <span>{m.upload.detect.review.acknowledge}</span>
            </label>
          )}
          {!reviewCanImport && reviewRows.length > 0 && (
            <p className="text-sm text-amber-800">{m.upload.detect.review.noName}</p>
          )}
          <div className="flex flex-wrap gap-2 border-t border-slate-200 pt-3">
            <button
              type="button"
              onClick={() => void commitReviewed()}
              disabled={busy !== null || !reviewCanImport || (reviewNeedsAck && !reviewAck)}
              className="rounded bg-blue-700 px-4 py-2 text-sm font-medium text-white disabled:opacity-50"
            >
              {m.upload.detect.review.importRows}
            </button>
            {detection.columns.length > 0 && (
              <button
                type="button"
                onClick={() => void startImport()}
                disabled={busy !== null}
                className="rounded border border-slate-400 px-4 py-2 text-sm"
              >
                {m.upload.detect.continueImport}
              </button>
            )}
            <button
              type="button"
              onClick={discard}
              disabled={busy !== null}
              className="rounded border border-slate-400 px-4 py-2 text-sm"
            >
              {m.upload.detect.discard}
            </button>
          </div>
        </section>
      )}

      {job && pv && (
        <section aria-labelledby="job-title" className="space-y-5 rounded-lg border border-slate-200 bg-white p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 id="job-title" className="text-lg font-semibold">
              {job.filename}
            </h2>
            <Badge
              tone={
                job.status === "confirmed" ? "green" : job.status === "failed" ? "red" : job.status === "cancelled" ? "slate" : "amber"
              }
            >
              {m.upload.status[job.status] ?? job.status}
            </Badge>
          </div>

          <dl className="grid gap-x-6 gap-y-1 text-sm sm:grid-cols-2">
            <div><dt className="inline text-slate-500">{m.upload.info.format}: </dt><dd className="inline">{pv.file.kind.toUpperCase()}</dd></div>
            <div><dt className="inline text-slate-500">{m.upload.info.size}: </dt><dd className="inline">{num((pv.file.size_bytes / 1024).toFixed(1))} KB</dd></div>
            <div><dt className="inline text-slate-500">{m.upload.info.parser}: </dt><dd className="inline" dir="ltr">{pv.file.parser_name} {pv.file.parser_version}</dd></div>
            <div><dt className="inline text-slate-500">{m.upload.info.provenance}: </dt><dd className="inline font-mono text-xs" dir="ltr">{pv.file.sha256.slice(0, 16)}…</dd></div>
            {pv.options.encoding && (
              <div><dt className="inline text-slate-500">{m.upload.info.encodingDelimiter}: </dt><dd className="inline" dir="ltr">{pv.options.encoding} / {pv.options.delimiter === "\t" ? m.upload.info.tab : pv.options.delimiter}</dd></div>
            )}
          </dl>

          <div className="rounded border border-slate-200 bg-slate-50 p-3 text-sm">
            <p className="font-medium">{m.upload.processing}</p>
            <ul className="mt-1 list-disc ps-5 text-slate-700">
              <li>{m.upload.deterministicParser}</li>
              <li>{pv.processing.ocr_used ? m.upload.ocrUsed : m.upload.ocrNotUsed}</li>
              <li>{pv.processing.llm_used ? m.upload.llmUsed : m.upload.llmNotUsed}</li>
              <li>{scanLabel(pv.processing.malware_scan)}</li>
            </ul>
          </div>

          {job.duplicate_of_confirmed_import && (
            <p role="status" className="rounded border border-blue-200 bg-blue-50 p-3 text-sm text-blue-900">
              {m.upload.duplicateConfirmed}
            </p>
          )}

          {pv.file_errors.length > 0 && (
            <Alert
              title={job.status === "failed" ? m.upload.failed : m.upload.fileWarnings}
              message={pv.file_errors.map((e) => e.message).join(" ")}
            />
          )}

          {job.status === "cancelled" && <p className="text-sm">{m.upload.cancelled}</p>}

          {job.status === "confirmed" && (
            <div role="status" className="rounded border border-green-200 bg-green-50 p-4">
              <p className="font-medium text-green-900">{m.upload.done}</p>
              <dl className="mt-2 grid gap-1 text-sm sm:grid-cols-2">
                {Object.entries(m.upload.summaryLabels).map(([k, label]) => (
                  <div key={k}><dt className="inline text-slate-600">{label}: </dt><dd className="inline font-medium tabular-nums">{num(job.summary[k] ?? 0)}</dd></div>
                ))}
              </dl>
              <Link href="/catalog" className="mt-3 inline-block rounded bg-blue-700 px-3 py-1.5 text-sm text-white">
                {m.upload.viewCatalog}
              </Link>

              <div className="mt-4 rounded border border-green-300 bg-white p-3">
                <p className="font-medium text-slate-900">{m.upload.searchSuppliers}</p>
                <p className="mt-1 text-sm text-slate-600">{m.upload.searchSuppliersIntro}</p>
                <div className="mt-2 flex flex-wrap items-end gap-3">
                  <label className="text-sm">
                    <span className="block text-slate-600">{m.upload.searchSuppliersMode}</span>
                    <select
                      value={followUpMode}
                      onChange={(e) => {
                        const next = e.target.value;
                        setFollowUpMode(next === "free" || next === "paid" ? next : "");
                      }}
                      className="mt-1 rounded border border-slate-300 bg-white px-2 py-1.5"
                    >
                      <option value="">{m.upload.searchSuppliersAuto}</option>
                      <option value="free">{m.upload.searchSuppliersFree}</option>
                      <option value="paid">{m.upload.searchSuppliersPaid}</option>
                    </select>
                  </label>
                  <button
                    type="button"
                    onClick={() => void searchSuppliers()}
                    disabled={busy !== null}
                    className="rounded bg-slate-900 px-3 py-1.5 text-sm text-white disabled:opacity-60"
                  >
                    {m.upload.searchSuppliers}
                  </button>
                </div>

                {followUp && (
                  <div data-testid="import-search-results" className="mt-3 space-y-2 text-sm">
                    <p className="font-medium text-slate-900">
                      {m.upload.searchSuppliersSummary
                        .replace("{searched}", num(followUp.searched))
                        .replace("{total}", num(followUp.items.length))}
                    </p>
                    <ul className="space-y-2">
                      {followUp.items.map((item) => (
                        <li key={item.product_id} className="rounded border border-slate-200 p-2">
                          <div className="flex flex-wrap items-center gap-2">
                            <span dir="auto" className="font-medium">{item.product_name}</span>
                            {item.search_mode && (
                              <Badge tone={item.search_mode === "paid" ? "blue" : "slate"}>
                                {item.search_mode === "paid"
                                  ? m.upload.searchSuppliersPaidBadge
                                  : m.upload.searchSuppliersFreeBadge}
                              </Badge>
                            )}
                          </div>
                          {item.error ? (
                            <p className="mt-1 text-red-800">
                              {m.upload.searchSuppliersFailed} {item.error}
                            </p>
                          ) : item.candidates === 0 ? (
                            <p className="mt-1 text-slate-600">{m.upload.searchSuppliersNoOffers}</p>
                          ) : (
                            <p className="mt-1 text-slate-700">
                              {m.upload.searchSuppliersOffers.replace("{count}", num(item.candidates))}
                              {item.top_supplier && (
                                <>
                                  {" · "}
                                  <span dir="auto">{item.top_supplier}</span>
                                </>
                              )}
                              {item.top_price && (
                                <>
                                  {" · "}
                                  <span className="tabular-nums">
                                    {item.top_currency ? `${currencyLabel(item.top_currency, m)} ` : ""}
                                    {formatAmount(item.top_price, locale, numberFormat)}
                                  </span>
                                </>
                              )}
                            </p>
                          )}
                          {item.top_url && (
                            <a
                              href={item.top_url}
                              target="_blank"
                              rel="noreferrer noopener"
                              dir="ltr"
                              className="mt-1 inline-block text-blue-700 underline"
                            >
                              {item.top_url}
                            </a>
                          )}
                          {item.search_id && (
                            <Link
                              href={`/discovery?id=${item.search_id}`}
                              className="mt-1 inline-block text-sm text-blue-700 underline"
                            >
                              {m.upload.searchSuppliersOpenSearch}
                            </Link>
                          )}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            </div>
          )}

          {job.status !== "failed" && pv.columns.length > 0 && (
            <details className="rounded border border-slate-200 p-3">
              <summary className="cursor-pointer font-semibold">{m.upload.mapping}</summary>
              <p className="mt-2 text-sm text-slate-600">{m.upload.mappingHelp}</p>
              {Object.keys(pv.ambiguous).length > 0 && (
                <p className="mt-1 text-sm text-amber-800">
                  {m.upload.ambiguousIntro}{" "}
                  {Object.entries(pv.ambiguous).map(([f, cols]) => `${f} (${cols.join(" / ")})`).join("; ")}
                </p>
              )}
              <div className="mt-2 grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
                {pv.fields.map((f) => (
                  <label key={f.key} className="text-sm">
                    <span className="block text-slate-700">
                      {m.upload.fields[f.key] ?? f.label}
                      {f.required && <span className="text-red-700"> *</span>}
                    </span>
                    <select
                      disabled={job.status !== "preview"}
                      value={draftMapping[f.key] ?? ""}
                      onChange={(e) => setDraftMapping({ ...draftMapping, [f.key]: e.target.value })}
                      className="mt-1 w-full rounded border border-slate-300 bg-white px-2 py-1.5 disabled:bg-slate-100"
                    >
                      <option value="">{m.upload.notMapped}</option>
                      {pv.columns.map((c) => (
                        <option key={c} value={c} dir="auto">{c}</option>
                      ))}
                    </select>
                  </label>
                ))}
              </div>
              {job.status === "preview" && (
                <button
                  type="button"
                  onClick={() => void applyMapping()}
                  disabled={!mappingChanged || busy !== null}
                  className="mt-3 rounded border border-slate-400 px-3 py-1.5 text-sm disabled:opacity-50"
                >
                  {m.upload.applyMapping}
                </button>
              )}
            </details>
          )}

          {job.status !== "failed" && pv.counts.rows_total !== undefined && pv.counts.rows_total > 0 && (
            <>
              <div>
                <h3 className="font-semibold">{m.upload.summary}</h3>
                <dl className="mt-2 grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-5">
                  {Object.entries(m.upload.counts).map(([k, label]) => (
                    <div key={k} className="rounded border border-slate-200 p-2">
                      <dt className="text-xs text-slate-600">{label}</dt>
                      <dd className="text-xl font-semibold tabular-nums">{num(pv.counts[k] ?? 0)}</dd>
                    </div>
                  ))}
                </dl>
              </div>

              <div>
                <h3 className="font-semibold">{m.upload.rows}</h3>
                {pv.rows_truncated && <p className="text-sm text-slate-600">{m.upload.rowsTruncated}</p>}
                <p className="mt-1 text-xs text-slate-600">{m.currencyNote}</p>
                <div className="mt-2 overflow-x-auto rounded border border-slate-200">
                  <table className="w-full min-w-[56rem] text-start text-sm">
                    <thead className="bg-slate-50 text-slate-600">
                      <tr>
                        {m.upload.columns.map((h) => (
                          <th key={h} scope="col" className="px-3 py-2 text-start">{h}</th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {pv.rows.map((r) => {
                        const label = m.upload.actions[r.action] ?? r.action;
                        return (
                          <tr key={`${r.sheet}-${r.row}`} className="border-t border-slate-100 align-top">
                            <td className="px-3 py-2 tabular-nums">{num(r.row)}</td>
                            <td className="px-3 py-2">
                              <Badge tone={STATUS_TONE[r.status] ?? "slate"}>{m.upload.rowStatus[r.status] ?? r.status}</Badge>
                              <div className="mt-1 text-xs text-slate-600">{label}</div>
                            </td>
                            <td className="px-3 py-2" dir="auto">{r.values.name ?? "—"}</td>
                            <td className="px-3 py-2" dir="auto">{r.values.product_code ?? "—"}</td>
                            <td className="px-3 py-2" dir="auto">{r.values.manufacturer ?? "—"}</td>
                            <td className="px-3 py-2" dir="auto">{r.values.supplier_name ?? "—"}</td>
                            <td className="px-3 py-2 tabular-nums">
                              {r.values.unit_price
                                ? `${formatAmount(r.values.unit_price, locale, numberFormat)} ${currencyLabel(r.values.currency, m)}`
                                : "—"}
                            </td>
                            <td className="space-y-1 px-3 py-2">
                              {r.flags.map((f) => (
                                <div key={f}><Badge tone="amber">{m.upload.flags[f] ?? humanize(f)}</Badge></div>
                              ))}
                              {r.candidates.length > 0 && (
                                <div className="text-xs text-slate-600" dir="auto">{m.upload.similarTo} {r.candidates.join("، ")}</div>
                              )}
                              {r.issues.map((i, n) => (
                                <div key={n} className={`text-xs ${i.severity === "error" ? "text-red-800" : "text-amber-800"}`}>
                                  {m.upload.issues[i.code] ?? i.message}
                                </div>
                              ))}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              </div>
            </>
          )}

          {job.status === "preview" && (
            <div className="space-y-3 border-t border-slate-200 pt-4">
              {!pv.can_confirm && <p className="text-sm text-slate-700">{m.upload.nothingToImport}</p>}
              {pv.requires_acknowledgement && (
                <label className="flex items-start gap-2 text-sm">
                  <input type="checkbox" checked={acknowledged} onChange={(e) => setAcknowledged(e.target.checked)} className="mt-1" />
                  <span>{m.upload.acknowledge} ({num(pv.counts.rows_rejected)})</span>
                </label>
              )}
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  onClick={() => void confirm()}
                  disabled={!pv.can_confirm || mappingChanged || busy !== null || (pv.requires_acknowledgement && !acknowledged)}
                  className="rounded bg-blue-700 px-4 py-2 text-sm font-medium text-white disabled:opacity-50"
                >
                  {m.upload.confirm}
                </button>
                <button type="button" onClick={() => void cancel()} disabled={busy !== null} className="rounded border border-slate-400 px-4 py-2 text-sm">
                  {m.upload.cancel}
                </button>
              </div>
              {mappingChanged && <p className="text-sm text-amber-800">{m.upload.applyFirst}</p>}
            </div>
          )}
          {job.status !== "preview" && (
            <button type="button" onClick={() => setJob(null)} className="rounded border border-slate-400 px-3 py-1.5 text-sm">
              {m.upload.newUpload}
            </button>
          )}
        </section>
      )}

      <section aria-labelledby="recent">
        <h2 id="recent" className="text-lg font-semibold">{m.upload.recent}</h2>
        {recent.length === 0 ? (
          <p className="mt-2 text-sm">{m.upload.recentEmpty}</p>
        ) : (
          <ul className="mt-2 divide-y divide-slate-100 rounded-lg border border-slate-200 bg-white">
            {recent.map((r) => (
              <li key={r.id} className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-sm">
                <span>
                  <span className="font-medium">{r.filename}</span>{" "}
                  <Badge tone={r.status === "confirmed" ? "green" : r.status === "failed" ? "red" : "slate"}>{m.upload.status[r.status] ?? r.status}</Badge>
                  <span className="ms-2 text-slate-500">{num(r.rows_total)} {m.upload.rowsUnit} · {formatDate(r.created_at, { format: org?.settings.date_format ?? "locale", locale, timeZone: org?.settings.time_zone ?? "UTC", withTime: true })}</span>
                </span>
                <button type="button" onClick={() => void open(r.id)} className="rounded border border-slate-300 px-2 py-1">
                  {m.upload.open}
                </button>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
