"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  apiGet,
  apiPost,
  apiUpload,
  type ImportJob,
  type ImportListItem,
} from "@/lib/api";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { currencyLabel, formatAmount, formatDate, localizeDigits } from "@/lib/format";
import type { Messages } from "@/lib/messages";
import { useUser } from "@/lib/user";
import { Alert, Badge, errorText, humanize } from "@/components/ui";

const MAX_BYTES = 10 * 1024 * 1024;
const EXTENSIONS = [".csv", ".xlsx", ".pdf"];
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
  const email = current?.email;
  const [job, setJob] = useState<ImportJob | null>(null);
  const [recent, setRecent] = useState<ImportListItem[]>([]);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [encoding, setEncoding] = useState("");
  const [dragging, setDragging] = useState(false);
  const [acknowledged, setAcknowledged] = useState(false);
  const [draftMapping, setDraftMapping] = useState<Record<string, string>>({});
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
    const result = await run(m.upload.uploading, () =>
      apiUpload<ImportJob>("/api/v1/imports", form, email),
    );
    if (result) {
      show(result);
      loadRecent();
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

  const pv = job?.preview;
  const mappingChanged =
    pv !== undefined && JSON.stringify(draftMapping) !== JSON.stringify(pv.mapping);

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
            accept=".csv,.xlsx,.pdf"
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
              <li>{pv.processing.malware_scan === "clean" ? m.upload.scanClean : m.upload.scanNone}</li>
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
            </div>
          )}

          {job.status !== "failed" && pv.columns.length > 0 && (
            <div>
              <h3 className="font-semibold">{m.upload.mapping}</h3>
              <p className="text-sm text-slate-600">{m.upload.mappingHelp}</p>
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
            </div>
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
