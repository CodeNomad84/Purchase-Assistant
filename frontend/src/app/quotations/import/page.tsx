"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  apiGet,
  apiGetBlob,
  apiPost,
  apiUpload,
  type ImportListItem,
  type QuotationImportJob,
} from "@/lib/api";
import { currencyLabel, formatAmount, localizeDigits } from "@/lib/format";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { useUser } from "@/lib/user";
import { Badge, errorText } from "@/components/ui";

const MAX_BYTES = 10 * 1024 * 1024;
const STATUS_TONE: Record<string, "green" | "amber" | "red" | "slate"> = {
  accepted: "green",
  review: "amber",
  rejected: "red",
  skipped: "slate",
};

export default function QuotationImportPage() {
  const { current, permissions } = useUser();
  const email = current?.email;
  const { t, locale, org } = useI18n();
  const m = t.quotations.imp;
  const mRef = useMessagesRef();
  const numberFormat = org?.settings.number_format ?? "locale";
  const num = (n: number | string) => localizeDigits(String(n), locale);
  const [job, setJob] = useState<QuotationImportJob | null>(null);
  const [recent, setRecent] = useState<ImportListItem[]>([]);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [ackRejected, setAckRejected] = useState(false);
  const [ackRevisions, setAckRevisions] = useState(false);
  const [draft, setDraft] = useState<Record<string, string>>({});
  const input = useRef<HTMLInputElement>(null);
  const canManage = permissions.includes("quote.manage");

  const loadRecent = useCallback(() => {
    if (!email || !canManage) return;
    apiGet<ImportListItem[]>("/api/v1/quotation-imports", email)
      .then(setRecent)
      .catch((e: unknown) => setError(errorText(e, mRef.current)));
  }, [email, canManage, mRef]);
  useEffect(loadRecent, [loadRecent]);

  const show = (next: QuotationImportJob) => {
    setJob(next);
    setDraft(next.preview.mapping);
    setAckRejected(false);
    setAckRevisions(false);
  };

  async function run<T>(label: string, task: () => Promise<T>): Promise<T | undefined> {
    setBusy(label);
    setError(null);
    try {
      return await task();
    } catch (e) {
      setError(errorText(e, t));
      return undefined;
    } finally {
      setBusy(null);
    }
  }

  async function upload(file: File) {
    if (!email) return;
    const lower = file.name.toLowerCase();
    if (!(lower.endsWith(".csv") || lower.endsWith(".xlsx"))) return setError(m.wrongType);
    if (file.size > MAX_BYTES) return setError(m.tooLarge);
    const form = new FormData();
    form.append("file", file);
    const result = await run(m.uploading, () =>
      apiUpload<QuotationImportJob>("/api/v1/quotation-imports", form, email),
    );
    if (result) {
      show(result);
      loadRecent();
    }
  }

  async function downloadTemplate() {
    if (!email) return;
    const blob = await run(m.template, () => apiGetBlob("/api/v1/quotation-imports/template", email));
    if (!blob) return;
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "quotation-import-template.csv";
    a.click();
    URL.revokeObjectURL(url);
  }

  async function post(path: string, body: unknown, label: string) {
    if (!email || !job) return;
    const result = await run(label, () =>
      apiPost<QuotationImportJob>(`/api/v1/quotation-imports/${job.id}/${path}`, body, email),
    );
    if (result) {
      show(result);
      loadRecent();
    }
  }

  if (!canManage) {
    return <p role="alert" className="rounded border border-red-200 bg-red-50 p-3 text-sm">{t.errors.forbidden}</p>;
  }

  const pv = job?.preview;
  const counts = pv?.counts ?? {};
  const mappingChanged = pv !== undefined && JSON.stringify(draft) !== JSON.stringify(pv.mapping);
  const issueText = (code: string, message: string) => m.issues[code] ?? message;
  const confirmReady =
    job?.status === "preview" &&
    pv?.can_confirm === true &&
    (!pv.requires_acknowledgement || ackRejected) &&
    (!pv.requires_revision_acknowledgement || ackRevisions) &&
    !mappingChanged;

  return (
    <div className="space-y-6">
      <div>
        <Link href="/quotations" className="text-sm text-blue-700 underline">
          ← {t.quotations.title}
        </Link>
        <h1 className="mt-1 text-2xl font-semibold">{m.title}</h1>
        <p className="mt-1 max-w-3xl text-sm text-slate-600">{m.intro}</p>
      </div>

      {error && (
        <p role="alert" data-testid="import-error" className="rounded border border-red-200 bg-red-50 p-3 text-sm text-red-900">
          {error}
        </p>
      )}
      {busy && <p role="status" className="text-sm text-slate-600">{busy}</p>}

      <div className="flex flex-wrap items-center gap-4">
        <button
          type="button"
          onClick={() => input.current?.click()}
          className="rounded bg-blue-700 px-4 py-2 text-sm font-medium text-white hover:bg-blue-800"
        >
          {m.dropPrompt}
        </button>
        <input
          ref={input}
          type="file"
          accept=".csv,.xlsx"
          className="sr-only"
          aria-label={m.dropPrompt}
          data-testid="quotation-file"
          onChange={(e) => {
            const file = e.target.files?.[0];
            if (file) void upload(file);
            e.target.value = "";
          }}
        />
        <button type="button" onClick={() => void downloadTemplate()} className="text-sm text-blue-700 underline">
          {m.template}
        </button>
        <span className="text-sm text-slate-500">
          {m.dropFormats}. {m.templateDoc}
        </span>
      </div>

      {job && pv && (
        <div className="space-y-6" data-testid="import-preview">
          {job.duplicate_of_confirmed_import && (
            <p role="note" className="rounded border border-blue-200 bg-blue-50 p-3 text-sm text-blue-900">
              {m.duplicate}
            </p>
          )}
          <section className="rounded-lg border border-slate-200 bg-white p-4">
            <h2 className="font-semibold">{m.fileTitle}</h2>
            <p className="mt-1 text-sm text-slate-600">
              {job.filename} · {pv.file.kind.toUpperCase()} · <Badge>{job.status}</Badge>
            </p>
            {pv.file_errors.map((i, n) => (
              <p key={n} role="alert" className="mt-2 text-sm text-red-900">{issueText(i.code, i.message)}</p>
            ))}
          </section>

          <section className="rounded-lg border border-slate-200 bg-white p-4" aria-labelledby="map-h">
            <h2 id="map-h" className="font-semibold">{m.mapping}</h2>
            <p className="mt-1 text-sm text-slate-600">{m.mappingHelp}</p>
            {pv.missing_required.length > 0 && (
              <p role="alert" data-testid="missing-required" className="mt-2 text-sm text-red-900">
                {m.missingRequired}: {pv.missing_required.join(", ")}
              </p>
            )}
            <div className="mt-3 grid gap-3 md:grid-cols-3">
              {pv.fields.map((f) => (
                <label key={f.key} className="block text-sm">
                  {f.label}
                  {f.required ? <span className="text-red-700"> *</span> : null}
                  <select
                    className="mt-1 w-full rounded border border-slate-300 bg-white px-2 py-1.5"
                    value={draft[f.key] ?? ""}
                    disabled={job.status !== "preview"}
                    aria-label={f.label}
                    onChange={(e) => setDraft({ ...draft, [f.key]: e.target.value })}
                  >
                    <option value="">{m.unmapped}</option>
                    {pv.columns.map((c) => (
                      <option key={c} value={c}>
                        {c}
                      </option>
                    ))}
                  </select>
                </label>
              ))}
            </div>
            {job.status === "preview" && (
              <button
                type="button"
                disabled={!mappingChanged || busy !== null}
                onClick={() => void post("preview", { mapping: draft }, m.uploading)}
                className="mt-3 rounded border border-blue-700 px-3 py-1.5 text-sm text-blue-800 disabled:opacity-50"
              >
                {m.applyMapping}
              </button>
            )}
          </section>

          <section aria-labelledby="sum-h">
            <h2 id="sum-h" className="font-semibold">{m.summary}</h2>
            <dl className="mt-2 grid gap-3 md:grid-cols-4" data-testid="import-counts">
              {Object.entries(m.counts).map(([key, label]) => (
                <div key={key} className="rounded border border-slate-200 bg-white p-3">
                  <dt className="text-xs text-slate-500">{label}</dt>
                  <dd className="text-xl font-semibold" data-testid={`count-${key}`}>
                    {num(counts[key] ?? 0)}
                  </dd>
                </div>
              ))}
            </dl>
          </section>

          <section aria-labelledby="grp-h">
            <h2 id="grp-h" className="font-semibold">{m.groupsTitle}</h2>
            <div className="mt-2 overflow-x-auto rounded-lg border border-slate-200 bg-white">
              <table className="w-full text-sm" data-testid="import-groups">
                <thead className="bg-slate-50 text-xs uppercase text-slate-600">
                  <tr>
                    <th className="px-3 py-2 text-start">{m.colRequest}</th>
                    <th className="px-3 py-2 text-start">{m.colSupplier}</th>
                    <th className="px-3 py-2 text-start">{m.colReference}</th>
                    <th className="px-3 py-2 text-start">{m.colAction}</th>
                    <th className="px-3 py-2 text-start">{m.colTotal}</th>
                    <th className="px-3 py-2 text-start">{m.colLines}</th>
                    <th className="px-3 py-2 text-start">{m.colFindings}</th>
                  </tr>
                </thead>
                <tbody>
                  {pv.groups.map((g) => (
                    <tr
                      key={g.index}
                      className="border-t border-slate-100 align-top"
                      data-testid={`group-${g.quotation_reference}`}
                      data-action={g.action}
                    >
                      <td className="px-3 py-2">{g.inquiry_reference}</td>
                      <td className="px-3 py-2">{g.supplier_name}</td>
                      <td className="px-3 py-2">{g.quotation_reference}</td>
                      <td className="px-3 py-2">
                        <Badge tone={STATUS_TONE[g.status]}>{m.actions[g.action]}</Badge>
                        {g.existing_revision !== null && g.action === "revise" && (
                          <div className="text-xs text-slate-500">
                            {m.previousTotal} {formatAmount(g.previous_total ?? "", locale, numberFormat)}
                          </div>
                        )}
                      </td>
                      <td className="px-3 py-2 whitespace-nowrap">
                        {g.total_amount === null ? "—" : formatAmount(g.total_amount, locale, numberFormat)}{" "}
                        {g.currency ? currencyLabel(g.currency, t) : ""}
                      </td>
                      <td className="px-3 py-2">{num(g.line_count)}</td>
                      <td className="px-3 py-2">
                        <ul className="space-y-0.5 text-xs">
                          {g.issues.map((i, n) => (
                            <li key={n} className={i.severity === "error" ? "text-red-800" : "text-amber-800"}>
                              {issueText(i.code, i.message)}
                            </li>
                          ))}
                        </ul>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {pv.groups_truncated && <p className="mt-1 text-xs text-slate-500">{m.truncated}</p>}
          </section>

          <section aria-labelledby="row-h">
            <h2 id="row-h" className="font-semibold">{m.rowsTitle}</h2>
            <div className="mt-2 overflow-x-auto rounded-lg border border-slate-200 bg-white">
              <table className="w-full text-sm" data-testid="import-rows">
                <thead className="bg-slate-50 text-xs uppercase text-slate-600">
                  <tr>
                    <th className="px-3 py-2 text-start">{m.colRow}</th>
                    <th className="px-3 py-2 text-start">{m.colStatus}</th>
                    <th className="px-3 py-2 text-start">{m.colReference}</th>
                    <th className="px-3 py-2 text-start">{t.quotations.form.colLine}</th>
                    <th className="px-3 py-2 text-start">{t.quotations.form.colQuantity}</th>
                    <th className="px-3 py-2 text-start">{t.quotations.form.colPrice}</th>
                    <th className="px-3 py-2 text-start">{m.colFindings}</th>
                  </tr>
                </thead>
                <tbody>
                  {pv.rows.map((r) => (
                    <tr key={`${r.sheet}-${r.row}`} className="border-t border-slate-100 align-top" data-testid={`row-${r.row}`}>
                      <td className="px-3 py-2">{num(r.row)}</td>
                      <td className="px-3 py-2">
                        <Badge tone={STATUS_TONE[r.status]}>{m.rowStatus[r.status]}</Badge>
                      </td>
                      <td className="px-3 py-2">{r.values.quotation_reference ?? "—"}</td>
                      <td className="px-3 py-2">{r.values.line_number ?? "—"}</td>
                      <td className="px-3 py-2">{r.values.quantity ?? "—"}</td>
                      <td className="px-3 py-2">{r.values.unit_price ?? "—"}</td>
                      <td className="px-3 py-2">
                        <ul className="space-y-0.5 text-xs">
                          {r.issues.map((i, n) => (
                            <li key={n} className={i.severity === "error" ? "text-red-800" : "text-amber-800"}>
                              {issueText(i.code, i.message)}
                            </li>
                          ))}
                        </ul>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {pv.rows_truncated && <p className="mt-1 text-xs text-slate-500">{m.truncated}</p>}
          </section>

          {job.status === "preview" && (
            <section className="space-y-3 rounded-lg border border-slate-200 bg-white p-4">
              {pv.requires_acknowledgement && (
                <label className="flex items-start gap-2 text-sm">
                  <input type="checkbox" checked={ackRejected} onChange={(e) => setAckRejected(e.target.checked)} />
                  {m.ackRejected}
                </label>
              )}
              {pv.requires_revision_acknowledgement && (
                <label className="flex items-start gap-2 text-sm">
                  <input type="checkbox" checked={ackRevisions} onChange={(e) => setAckRevisions(e.target.checked)} />
                  {m.ackRevisions}
                </label>
              )}
              {!pv.can_confirm && pv.missing_required.length === 0 && (
                <p className="text-sm text-slate-600">{m.nothingToImport}</p>
              )}
              <div className="flex gap-3">
                <button
                  type="button"
                  disabled={!confirmReady || busy !== null}
                  onClick={() =>
                    void post(
                      "confirm",
                      {
                        preview_sha256: pv.preview_sha256,
                        acknowledge_rejected: ackRejected,
                        acknowledge_revisions: ackRevisions,
                      },
                      m.confirming,
                    )
                  }
                  className="rounded bg-blue-700 px-4 py-2 text-sm font-medium text-white hover:bg-blue-800 disabled:opacity-50"
                >
                  {m.confirm}
                </button>
                <button
                  type="button"
                  disabled={busy !== null}
                  onClick={() => void post("cancel", {}, m.cancel)}
                  className="rounded border border-slate-400 px-4 py-2 text-sm"
                >
                  {m.cancel}
                </button>
              </div>
            </section>
          )}

          {job.status === "confirmed" && (
            <section role="status" data-testid="import-done" className="rounded border border-green-200 bg-green-50 p-4 text-sm text-green-900">
              <p className="font-semibold">{m.done}</p>
              <p>
                {m.resultCreated}: {num(job.summary.quotations_created ?? 0)} · {m.resultRevised}:{" "}
                {num(job.summary.quotations_revised ?? 0)} · {m.resultLines}: {num(job.summary.lines_imported ?? 0)}
              </p>
              <p>{m.resultNoSuppliers}</p>
              <Link href="/quotations" className="mt-2 inline-block text-blue-800 underline">
                {m.viewQuotations}
              </Link>
            </section>
          )}
          {job.status === "cancelled" && (
            <p role="status" className="text-sm text-slate-700">{m.cancelled}</p>
          )}
        </div>
      )}

      <section aria-labelledby="recent-h">
        <h2 id="recent-h" className="font-semibold">{m.recent}</h2>
        {recent.length === 0 ? (
          <p className="mt-1 text-sm text-slate-600">{m.noRecent}</p>
        ) : (
          <ul className="mt-2 divide-y divide-slate-100 rounded-lg border border-slate-200 bg-white text-sm">
            {recent.map((r) => (
              <li key={r.id} className="flex items-center justify-between gap-3 px-3 py-2">
                <span>
                  {r.filename} <Badge>{r.status}</Badge>
                </span>
                <button
                  type="button"
                  className="text-blue-700 underline"
                  onClick={() =>
                    email &&
                    void run(m.uploading, () =>
                      apiGet<QuotationImportJob>(`/api/v1/quotation-imports/${r.id}`, email),
                    ).then((j) => j && show(j))
                  }
                >
                  {m.open}
                </button>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
