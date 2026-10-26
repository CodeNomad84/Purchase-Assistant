"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { ApiError, apiGet, apiPost, apiPut, type Approval, type Comparison } from "@/lib/api";
import { formatAmount, localizeDigits } from "@/lib/format";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { useUser } from "@/lib/user";
import { Alert, Badge, errorText } from "@/components/ui";
import { ResultGroups } from "@/components/ResultGroups";

const input = "mt-1 w-full rounded border border-slate-300 bg-white px-2 py-1.5";

export default function ComparisonDetailPage() {
  const { id } = useParams<{ id: string }>();
  const { current, permissions } = useUser();
  const email = current?.email;
  const { t, locale, org } = useI18n();
  const m = t.comparison;
  const mRef = useMessagesRef();
  const router = useRouter();
  const [cmp, setCmp] = useState<Comparison | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [conflict, setConflict] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [price, setPrice] = useState("100");
  const [lead, setLead] = useState("0");
  const [selected, setSelected] = useState<string | null>(null);
  const [rationale, setRationale] = useState("");
  const [note, setNote] = useState("");
  const canManage = permissions.includes("comparison.manage");
  const canSubmit = permissions.includes("approval.submit");
  const numberFormat = org?.settings.number_format ?? "locale";

  const load = useCallback(() => {
    if (!email) return;
    setError(null);
    setConflict(false);
    apiGet<Comparison>(`/api/v1/comparisons/${id}`, email)
      .then((c) => {
        setCmp(c);
        setPrice(c.criteria.price_weight.replace(/\.0+$/, ""));
        setLead(c.criteria.lead_time_weight.replace(/\.0+$/, ""));
        setSelected(c.recommendation?.quote_id ?? null);
      })
      .catch((e: unknown) => setError(errorText(e, mRef.current)));
  }, [email, id, mRef]);
  useEffect(load, [load]);

  async function act<T>(run: () => Promise<T>, done?: string): Promise<T | null> {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const out = await run();
      if (done) setNotice(done);
      return out;
    } catch (e) {
      if (e instanceof ApiError && e.code === "COMPARISON_CONFLICT") setConflict(true);
      else setError(errorText(e, mRef.current));
      return null;
    } finally {
      setBusy(false);
    }
  }

  if (error && !cmp) return <Alert title={m.loadFailed} message={error} onRetry={load} />;
  if (!cmp || !email) return <p role="status">{m.loading}</p>;

  const sum = Number(price || 0) + Number(lead || 0);
  const weightsValid = sum === 100 && Number(price) >= 0 && Number(lead) >= 0;
  const criteriaDirty =
    Number(price) !== Number(cmp.criteria.price_weight) ||
    Number(lead) !== Number(cmp.criteria.lead_time_weight);
  const base = `/api/v1/comparisons/${cmp.id}`;
  const openApproval = cmp.approvals.find((a) => a.status === "pending" && a.is_current);

  return (
    <div className="space-y-8">
      <div>
        <Link href="/comparison" className="text-sm text-blue-700 underline">
          ← {m.title}
        </Link>
        <h1 className="mt-1 text-2xl font-semibold">
          {permissions.includes("inquiry.read") ? (
            <Link href={`/rfqs/${cmp.inquiry_id}`} className="underline" dir="ltr">
              {cmp.inquiry_reference}
            </Link>
          ) : (
            cmp.inquiry_reference
          )}
          {cmp.title ? <span className="font-normal text-slate-600"> — {cmp.title}</span> : null}
        </h1>
        <p className="mt-1 text-sm text-slate-600">
          <Badge tone={cmp.status === "recommended" ? "blue" : "slate"}>
            {cmp.status === "recommended" ? m.statusRecommended : m.statusDraft}
          </Badge>{" "}
          {m.colVersion} {localizeDigits(String(cmp.version), locale)}
        </p>
        <p role="note" className="mt-2 rounded border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
          {m.notApproved}
        </p>
      </div>

      {!canManage && (
        <p role="note" className="rounded border border-slate-200 bg-slate-50 p-3 text-sm">{m.readOnly}</p>
      )}
      {notice && (
        <p role="status" className="rounded border border-green-200 bg-green-50 p-3 text-sm text-green-900">{notice}</p>
      )}
      {conflict && (
        <div role="alert" className="rounded border border-red-200 bg-red-50 p-3 text-sm text-red-900">
          {m.conflict}{" "}
          <button type="button" className="underline" onClick={load}>
            {m.reload}
          </button>
        </div>
      )}
      {error && (
        <p role="alert" data-testid="cmp-error" className="rounded border border-red-200 bg-red-50 p-3 text-sm text-red-900">
          {error}
        </p>
      )}

      <section aria-labelledby="items-h">
        <h2 id="items-h" className="text-lg font-semibold">{m.requestItems}</h2>
        <div className="mt-2 overflow-x-auto rounded-lg border border-slate-200 bg-white">
          <table className="w-full text-sm">
            <thead className="bg-slate-50 text-xs uppercase text-slate-600">
              <tr>
                <th className="px-3 py-2 text-start">{m.colLine}</th>
                <th className="px-3 py-2 text-start">{m.colItem}</th>
                <th className="px-3 py-2 text-start">{m.colQty}</th>
              </tr>
            </thead>
            <tbody>
              {cmp.lines.map((l) => (
                <tr key={l.line_number} className="border-t border-slate-100">
                  <td className="px-3 py-2">{localizeDigits(String(l.line_number), locale)}</td>
                  <td className="px-3 py-2">{l.description}</td>
                  <td className="px-3 py-2">
                    {formatAmount(l.quantity, locale, numberFormat)} {l.unit ?? ""}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section aria-labelledby="crit-h" className="rounded-lg border border-slate-200 bg-white p-4">
        <h2 id="crit-h" className="text-lg font-semibold">{m.criteriaTitle}</h2>
        <p className="text-sm text-slate-600">{m.criteriaHelp}</p>
        <div className="mt-3 flex flex-wrap items-end gap-4">
          <label className="text-sm">
            {m.priceWeight}
            <input type="number" min={0} max={100} step="1" className={`${input} w-28`} value={price} disabled={!canManage}
              onChange={(e) => setPrice(e.target.value)} />
          </label>
          <label className="text-sm">
            {m.leadWeight}
            <input type="number" min={0} max={100} step="1" className={`${input} w-28`} value={lead} disabled={!canManage}
              onChange={(e) => setLead(e.target.value)} />
          </label>
          <p className={`text-sm ${weightsValid ? "text-slate-600" : "font-semibold text-red-700"}`} data-testid="weights-sum">
            {m.weightsSum}: {localizeDigits(String(sum), locale)}
          </p>
          {canManage && (
            <>
              <button type="button" disabled={busy || !weightsValid || !criteriaDirty}
                className="rounded bg-blue-700 px-3 py-2 text-sm font-medium text-white disabled:opacity-50"
                onClick={() =>
                  void act(
                    () => apiPut<Comparison>(base, { expected_version: cmp.version, criteria: { price_weight: price, lead_time_weight: lead } }, email),
                    m.saved,
                  ).then(load)
                }>
                {m.saveCriteria}
              </button>
              <button type="button" disabled={busy}
                className="rounded border border-slate-300 px-3 py-2 text-sm"
                onClick={() =>
                  void act(() => apiPut<Comparison>(base, { expected_version: cmp.version, refresh_revisions: true }, email), m.saved).then(load)
                }>
                {m.refresh}
              </button>
            </>
          )}
        </div>
        <p className="mt-2 text-xs text-slate-500">{m.refreshHelp}</p>
      </section>

      <ResultGroups
        result={cmp.result}
        selectable={canManage}
        selected={selected}
        onSelect={setSelected}
      />

      <section aria-labelledby="rec-h" className="rounded-lg border border-slate-200 bg-white p-4">
        <h2 id="rec-h" className="text-lg font-semibold">{m.recommendTitle}</h2>
        {cmp.recommendation && (
          <div className="mt-2 text-sm" data-testid="recommendation">
            <p>
              {m.recommendedSupplier}: <strong>{cmp.recommendation.supplier_name}</strong>
            </p>
            <p className="mt-1 whitespace-pre-wrap text-slate-700">{cmp.recommendation.rationale}</p>
          </div>
        )}
        {canManage && (
          <form
            className="mt-3 space-y-2"
            onSubmit={(e) => {
              e.preventDefault();
              if (!selected) return;
              void act(
                () => apiPost<Comparison>(`${base}/recommendation`, { expected_version: cmp.version, quote_id: selected, rationale }, email),
                m.saved,
              ).then(load);
            }}
          >
            <label className="block text-sm">
              {m.rationale}
              <textarea required maxLength={4000} rows={3} className={input} value={rationale} onChange={(e) => setRationale(e.target.value)} />
            </label>
            <button type="submit" disabled={busy || !selected || !rationale.trim()}
              className="rounded bg-blue-700 px-4 py-2 text-sm font-medium text-white disabled:opacity-50">
              {busy ? m.working : m.recommend}
            </button>
            {!selected && <p className="text-xs text-slate-500">{m.selectQuote}</p>}
          </form>
        )}
      </section>

      <section aria-labelledby="appr-h" className="rounded-lg border border-slate-200 bg-white p-4">
        <h2 id="appr-h" className="text-lg font-semibold">{m.approvalsTitle}</h2>
        {cmp.approvals.length === 0 ? (
          <p className="mt-2 text-sm text-slate-600">{m.noApprovals}</p>
        ) : (
          <ul className="mt-2 space-y-1 text-sm" data-testid="approval-list">
            {cmp.approvals.map((a: Comparison["approvals"][number]) => (
              <li key={a.id}>
                <Badge tone={a.status === "approved" ? "green" : a.status === "pending" ? "amber" : "slate"}>
                  {m.approvalStatus[a.status] ?? a.status}
                </Badge>{" "}
                {m.colVersion} {localizeDigits(String(a.comparison_version), locale)} (
                {a.is_current ? m.current : m.outdated}){" "}
                <Link className="text-blue-700 underline" href={`/review/${a.id}`}>
                  {m.open}
                </Link>
              </li>
            ))}
          </ul>
        )}
        {canSubmit && !openApproval && (
          <div className="mt-4 space-y-2">
            <h3 className="font-medium">{m.submitTitle}</h3>
            <label className="block text-sm">
              {m.submitNote}
              <textarea rows={2} maxLength={4000} className={input} value={note} onChange={(e) => setNote(e.target.value)} />
            </label>
            <button type="button"
              disabled={busy || cmp.recommendation === null}
              className="rounded bg-blue-700 px-4 py-2 text-sm font-medium text-white disabled:opacity-50"
              onClick={() =>
                void act(() => apiPost<Approval>("/api/v1/approvals", { comparison_id: cmp.id, expected_version: cmp.version, note: note.trim() || null }, email)).then(
                  (a) => a && router.push(`/review/${a.id}`),
                )
              }>
              {busy ? m.working : m.submit}
            </button>
            {cmp.recommendation === null && <p className="text-xs text-slate-500">{m.submitNeedsRecommendation}</p>}
          </div>
        )}
      </section>
    </div>
  );
}
