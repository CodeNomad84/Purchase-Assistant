"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { apiGet, apiPost, type Comparison, type Rfq, type RfqEvent } from "@/lib/api";
import { currencyLabel, formatAmount, formatDate, localizeDigits } from "@/lib/format";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { useUser } from "@/lib/user";
import { Alert, Badge, errorText } from "@/components/ui";
import { RfqStatusBadge } from "@/components/RfqStatusBadge";

const ACCEPTS = ["open", "imported", "evaluation"];
const FLOW = ["draft", "open", "evaluation", "approval_pending", "decision", "closed"] as const;

function stage(status: string): number {
  if (status === "draft") return 0;
  if (status === "open" || status === "imported") return 1;
  if (status === "evaluation") return 2;
  if (status === "approval_pending") return 3;
  if (status === "approved" || status === "rejected") return 4;
  return 5;
}

export default function RfqDetailPage() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const { current, permissions } = useUser();
  const email = current?.email;
  const { t, locale, org } = useI18n();
  const m = t.rfqs;
  const d = m.detail;
  const mRef = useMessagesRef();
  const [rfq, setRfq] = useState<Rfq | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [pending, setPending] = useState<"cancel" | "close" | null>(null);
  const [reason, setReason] = useState("");
  const numberFormat = org?.settings.number_format ?? "locale";
  const num = (n: string | number) => localizeDigits(String(n), locale);
  const dateOptions = {
    format: org?.settings.date_format ?? "locale",
    locale,
    timeZone: org?.settings.time_zone ?? "UTC",
  } as const;

  const load = useCallback(() => {
    if (!email) return;
    setError(null);
    apiGet<Rfq>(`/api/v1/rfqs/${id}`, email)
      .then(setRfq)
      .catch((e: unknown) => setError(errorText(e, mRef.current)));
  }, [email, id, mRef]);
  useEffect(load, [load]);

  async function act(action: "submit" | "cancel" | "close") {
    if (!email || !rfq) return;
    if (action === "cancel" && !reason.trim()) return setError(d.reasonRequired);
    setBusy(true);
    setError(null);
    try {
      const next = await apiPost<Rfq>(
        `/api/v1/rfqs/${rfq.id}/${action}`,
        { expected_version: rfq.version, reason: reason.trim() || null },
        email,
      );
      setRfq(next);
      setPending(null);
      setReason("");
    } catch (e) {
      setError(errorText(e, mRef.current));
      load();
    } finally {
      setBusy(false);
    }
  }

  async function startComparison() {
    if (!email || !rfq) return;
    setBusy(true);
    setError(null);
    try {
      const created = await apiPost<Comparison>("/api/v1/comparisons", { inquiry_id: rfq.id }, email);
      router.push(`/comparison/${created.id}`);
    } catch (e) {
      setError(errorText(e, mRef.current));
      setBusy(false);
    }
  }

  if (error && !rfq) return <Alert title={m.loadFailed} message={error} onRetry={load} />;
  if (!rfq || !email) return <p role="status">{m.loading}</p>;

  const canQuote = permissions.includes("quote.manage") && ACCEPTS.includes(rfq.status);
  const canCompare = permissions.includes("comparison.manage") && ACCEPTS.includes(rfq.status);
  const canSeeComparison = permissions.includes("comparison.read");
  const eventText = (e: RfqEvent): string => {
    if (e.action === "rfq.created") return d.created_event;
    if (e.action === "rfq.updated") return d.updated_event;
    if (e.action === "rfq.status_backfilled") return d.backfilled;
    return d.systemTrigger[e.trigger ?? ""] ?? `${e.from_status} → ${e.to_status}`;
  };
  const current_stage = stage(rfq.status);
  const stepLabel = (s: (typeof FLOW)[number]): string =>
    s === "decision" ? `${m.status.approved} / ${m.status.rejected}` : m.status[s === "open" ? "open" : s];

  return (
    <div className="space-y-8">
      <div>
        <Link href="/rfqs" className="text-sm text-blue-700 underline">
          ← {d.back}
        </Link>
        <h1 className="mt-1 text-2xl font-semibold">
          <span dir="ltr">{rfq.reference}</span>
          {rfq.title ? <span className="font-normal text-slate-600"> — {rfq.title}</span> : null}
        </h1>
        <p className="mt-1 text-sm text-slate-600">
          <RfqStatusBadge status={rfq.status} /> · {d.requester}: {rfq.requester_name ?? "—"} · {d.version}{" "}
          {num(rfq.version)} · {d.created}: {formatDate(rfq.created_at, { ...dateOptions, withTime: true })}
        </p>
        <p className="mt-1 text-sm text-slate-600" data-testid="rfq-status-help">
          {m.statusHelp[rfq.status]}
        </p>
      </div>

      {error && (
        <p role="alert" data-testid="rfq-error" className="rounded border border-red-200 bg-red-50 p-3 text-sm text-red-900">
          {error}
        </p>
      )}

      <ol className="flex flex-wrap gap-2 text-xs" aria-label={d.lifecycle} data-testid="rfq-flow">
        {FLOW.map((s, i) => (
          <li
            key={s}
            aria-current={i === current_stage ? "step" : undefined}
            className={`rounded px-2 py-1 ${
              i === current_stage
                ? "bg-blue-700 text-white"
                : i < current_stage
                  ? "bg-blue-100 text-blue-900"
                  : "bg-slate-100 text-slate-600"
            }`}
          >
            {stepLabel(s)}
          </li>
        ))}
      </ol>

      {!permissions.includes("inquiry.manage") && (
        <p role="note" className="rounded border border-slate-200 bg-slate-50 p-3 text-sm">
          {d.readOnly}
        </p>
      )}
      {rfq.status === "draft" && rfq.can_edit && (
        <p className="text-sm text-slate-600">
          {d.draftNote} {d.submitHelp}
        </p>
      )}

      {(rfq.can_edit || rfq.allowed_actions.length > 0) && (
        <div className="flex flex-wrap items-start gap-3" data-testid="rfq-actions">
          {rfq.can_edit && (
            <Link
              href={`/rfqs/${rfq.id}/edit`}
              className="rounded border border-blue-700 px-4 py-2 text-sm font-medium text-blue-800"
            >
              {d.edit}
            </Link>
          )}
          {rfq.allowed_actions.includes("submit") && (
            <button
              type="button"
              disabled={busy}
              onClick={() => void act("submit")}
              className="rounded bg-blue-700 px-4 py-2 text-sm font-medium text-white hover:bg-blue-800 disabled:opacity-50"
            >
              {busy ? d.working : d.submit}
            </button>
          )}
          {rfq.allowed_actions.includes("cancel") && pending !== "cancel" && (
            <button
              type="button"
              onClick={() => {
                setPending("cancel");
                setReason("");
              }}
              className="rounded border border-red-700 px-4 py-2 text-sm text-red-800"
            >
              {d.cancelAction}
            </button>
          )}
          {rfq.allowed_actions.includes("close") && pending !== "close" && (
            <button
              type="button"
              onClick={() => {
                setPending("close");
                setReason("");
              }}
              className="rounded border border-slate-500 px-4 py-2 text-sm"
            >
              {d.closeAction}
            </button>
          )}
          {pending && (
            <div className="flex flex-wrap items-end gap-2" data-testid="rfq-reason-box">
              <label className="text-sm">
                {d.reasonLabel}
                <input
                  className="ms-2 w-72 rounded border border-slate-300 bg-white px-2 py-1.5"
                  value={reason}
                  maxLength={1000}
                  onChange={(e) => setReason(e.target.value)}
                />
              </label>
              <button
                type="button"
                disabled={busy}
                onClick={() => void act(pending)}
                className="rounded bg-red-700 px-3 py-1.5 text-sm text-white disabled:opacity-50"
              >
                {pending === "cancel" ? d.confirmCancel : d.confirmClose}
              </button>
              <button type="button" onClick={() => setPending(null)} className="text-sm underline">
                {d.back2}
              </button>
            </div>
          )}
        </div>
      )}

      {rfq.description && (
        <section>
          <h2 className="font-semibold">{d.description}</h2>
          <p className="mt-1 whitespace-pre-wrap text-sm">{rfq.description}</p>
        </section>
      )}

      <section aria-labelledby="items-h">
        <h2 id="items-h" className="text-lg font-semibold">
          {d.items}
        </h2>
        <div className="mt-2 overflow-x-auto rounded-lg border border-slate-200 bg-white">
          <table className="w-full text-sm" data-testid="rfq-lines">
            <thead className="bg-slate-50 text-xs uppercase text-slate-600">
              <tr>
                <th className="px-3 py-2 text-start">{d.colLine}</th>
                <th className="px-3 py-2 text-start">{d.colItem}</th>
                <th className="px-3 py-2 text-start">{d.colSpec}</th>
                <th className="px-3 py-2 text-start">{d.colQty}</th>
                <th className="px-3 py-2 text-start">{d.colNeeded}</th>
              </tr>
            </thead>
            <tbody>
              {rfq.lines.map((l) => (
                <tr key={l.line_number} className="border-t border-slate-100 align-top">
                  <td className="px-3 py-2">{num(l.line_number)}</td>
                  <td className="px-3 py-2">{l.description}</td>
                  <td className="px-3 py-2 whitespace-pre-wrap">{l.specification ?? "—"}</td>
                  <td className="px-3 py-2 whitespace-nowrap">
                    {formatAmount(l.quantity, locale, numberFormat)} {l.unit}
                  </td>
                  <td className="px-3 py-2">{l.needed_by ? formatDate(l.needed_by, dateOptions) : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      {rfq.status !== "draft" && (
        <section aria-labelledby="linked-h" className="space-y-6" data-testid="rfq-linked">
          <h2 id="linked-h" className="text-lg font-semibold">
            {d.linked}
          </h2>

          <div>
            <h3 className="font-medium">{d.quotes}</h3>
            {rfq.quotes.length === 0 ? (
              <p className="mt-1 text-sm text-slate-600">{d.quotesNone}</p>
            ) : (
              <ul className="mt-2 divide-y divide-slate-100 rounded-lg border border-slate-200 bg-white text-sm">
                {rfq.quotes.map((q) => (
                  <li key={q.id} className="flex flex-wrap items-center justify-between gap-2 px-3 py-2">
                    <Link className="text-blue-700 underline" href={`/quotations/${q.id}`}>
                      {q.supplier_name} · {q.quotation_reference ?? "—"}
                    </Link>
                    <span className="whitespace-nowrap">
                      {formatAmount(q.total_amount, locale, numberFormat)} {currencyLabel(q.currency, t)} ·{" "}
                      {d.revisions}: {num(q.revision_count)}
                    </span>
                  </li>
                ))}
              </ul>
            )}
            {canQuote && (
              <div className="mt-2 flex flex-wrap gap-3 text-sm">
                <Link
                  href={`/quotations/new?inquiry=${rfq.id}`}
                  className="rounded border border-blue-700 px-3 py-1.5 text-blue-800"
                >
                  {d.enterQuotation}
                </Link>
                <Link href="/quotations/import" className="rounded border border-blue-700 px-3 py-1.5 text-blue-800">
                  {d.importQuotations}
                </Link>
              </div>
            )}
          </div>

          {canSeeComparison && (
            <div>
              <h3 className="font-medium">{d.comparison}</h3>
              {rfq.comparisons.length === 0 ? (
                <p className="mt-1 text-sm text-slate-600">{d.comparisonNone}</p>
              ) : (
                <ul className="mt-2 divide-y divide-slate-100 rounded-lg border border-slate-200 bg-white text-sm">
                  {rfq.comparisons.map((c) => (
                    <li key={c.id} className="flex flex-wrap items-center justify-between gap-2 px-3 py-2">
                      <Link className="text-blue-700 underline" href={`/comparison/${c.id}`}>
                        {d.openComparison}
                        {c.title ? ` — ${c.title}` : ""}
                      </Link>
                      <Badge tone={c.has_recommendation ? "blue" : "slate"}>
                        {c.has_recommendation ? d.recommended : d.noRecommendation}
                      </Badge>
                    </li>
                  ))}
                </ul>
              )}
              {canCompare && rfq.comparisons.length === 0 && rfq.quotes.length > 0 && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void startComparison()}
                  className="mt-2 rounded border border-blue-700 px-3 py-1.5 text-sm text-blue-800 disabled:opacity-50"
                >
                  {d.startComparison}
                </button>
              )}
            </div>
          )}

          <div>
            <h3 className="font-medium">{d.approval}</h3>
            {rfq.approvals.length === 0 ? (
              <p className="mt-1 text-sm text-slate-600">{d.approvalNone}</p>
            ) : (
              <ul className="mt-2 divide-y divide-slate-100 rounded-lg border border-slate-200 bg-white text-sm">
                {rfq.approvals.map((a) => (
                  <li key={a.id} className="flex flex-wrap items-center justify-between gap-2 px-3 py-2">
                    <Link className="text-blue-700 underline" href={`/review/${a.id}`}>
                      {d.openApproval}
                    </Link>
                    <Badge>{t.comparison.approvalStatus[a.status] ?? a.status}</Badge>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </section>
      )}

      <section aria-labelledby="hist-h">
        <h2 id="hist-h" className="text-lg font-semibold">
          {d.history}
        </h2>
        {rfq.history.length === 0 ? (
          <p className="mt-1 text-sm text-slate-600">{d.historyEmpty}</p>
        ) : (
          <ol className="mt-2 space-y-2 border-s-2 border-slate-200 ps-4 text-sm" data-testid="rfq-history">
            {rfq.history.map((e, i) => (
              <li key={i} data-testid="rfq-event" data-to={e.to_status ?? ""}>
                <span className="font-medium">{eventText(e)}</span>
                {e.to_status && (
                  <span className="text-slate-600">
                    {" "}
                    ({m.status[e.from_status ?? ""] ?? e.from_status} → {m.status[e.to_status] ?? e.to_status})
                  </span>
                )}
                <span className="block text-xs text-slate-500">
                  {formatDate(e.created_at, { ...dateOptions, withTime: true })}
                  {e.actor_name ? ` · ${d.by} ${e.actor_name}` : ""}
                  {e.reason ? ` · ${e.reason}` : ""}
                </span>
              </li>
            ))}
          </ol>
        )}
      </section>
    </div>
  );
}
