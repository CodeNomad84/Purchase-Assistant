"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { apiGet, apiPost, type Approval, type ApprovalStep } from "@/lib/api";
import { currencyLabel, formatAmount, formatDate, localizeDigits } from "@/lib/format";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { useUser } from "@/lib/user";
import { Alert, Badge, errorText } from "@/components/ui";
import { ResultGroups } from "@/components/ResultGroups";

const input = "mt-1 w-full rounded border border-slate-300 bg-white px-2 py-1.5";

export default function ReviewDetailPage() {
  const { id } = useParams<{ id: string }>();
  const { current, permissions } = useUser();
  const email = current?.email;
  const { t, locale, org } = useI18n();
  const m = t.review;
  const mRef = useMessagesRef();
  const [req, setReq] = useState<Approval | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [comments, setComments] = useState<Record<string, string>>({});
  const numberFormat = org?.settings.number_format ?? "locale";
  const dateOptions = {
    format: org?.settings.date_format ?? "locale",
    locale,
    timeZone: org?.settings.time_zone ?? "UTC",
  } as const;

  const load = useCallback(() => {
    if (!email) return;
    setError(null);
    apiGet<Approval>(`/api/v1/approvals/${id}`, email)
      .then(setReq)
      .catch((e: unknown) => setError(errorText(e, mRef.current)));
  }, [email, id, mRef]);
  useEffect(load, [load]);

  async function decide(step: ApprovalStep, decision: "approved" | "rejected" | "changes_requested") {
    if (!email || !req) return;
    const comment = (comments[step.id] ?? "").trim();
    if (decision !== "approved" && !comment) {
      setError(mRef.current.review.commentRequired);
      return;
    }
    if (decision === "approved" && !window.confirm(m.confirmApprove)) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const out = await apiPost<Approval>(
        `/api/v1/approvals/${req.id}/steps/${step.id}/decision`,
        { decision, comment: comment || null, payload_sha256: req.payload_sha256 },
        email,
      );
      setReq(out);
      setNotice(m.recorded);
    } catch (e) {
      setError(errorText(e, mRef.current));
      load();
    } finally {
      setBusy(false);
    }
  }

  if (error && !req) return <Alert title={m.loadFailed} message={error} onRetry={load} />;
  if (!req) return <p role="status">{m.loading}</p>;
  const rec = req.payload.recommendation;
  const recEntry = req.payload.result?.groups
    .flatMap((g) => g.entries)
    .find((e) => e.quote_id === rec?.quote_id);
  const tone = req.status === "approved" ? "green" : req.status === "pending" ? "amber" : req.status === "rejected" ? "red" : "slate";

  return (
    <div className="space-y-8">
      <div>
        <Link href="/review" className="text-sm text-blue-700 underline">
          ← {m.back}
        </Link>
        <h1 className="mt-1 text-2xl font-semibold">
          {permissions.includes("inquiry.read") && typeof req.payload.inquiry_id === "string" ? (
            <Link href={`/rfqs/${req.payload.inquiry_id}`} className="underline" dir="ltr">
              {req.inquiry_reference}
            </Link>
          ) : (
            req.inquiry_reference
          )}{" "}
          <Badge tone={tone}>{t.comparison.approvalStatus[req.status] ?? req.status}</Badge>
        </h1>
        <p className="mt-1 text-sm text-slate-600">
          {m.colBy}: {req.requested_by_name} · {formatDate(req.created_at, { ...dateOptions, withTime: true })} ·{" "}
          {m.version} {localizeDigits(String(req.comparison_version), locale)}
        </p>
        <p role="note" className="mt-2 rounded border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">{m.noOrder}</p>
        {!req.comparison_is_current && req.status !== "superseded" && (
          <p role="alert" className="mt-2 rounded border border-red-200 bg-red-50 p-3 text-sm text-red-900">{m.outdatedNotice}</p>
        )}
      </div>
      {notice && <p role="status" className="rounded border border-green-200 bg-green-50 p-3 text-sm text-green-900">{notice}</p>}
      {error && <p role="alert" data-testid="review-error" className="rounded border border-red-200 bg-red-50 p-3 text-sm text-red-900">{error}</p>}

      <section aria-labelledby="what-h" className="rounded-lg border border-slate-200 bg-white p-4" data-testid="what">
        <h2 id="what-h" className="text-lg font-semibold">{m.recommendationHeading}</h2>
        {rec && (
          <dl className="mt-2 grid gap-1 text-sm md:grid-cols-[10rem_1fr]">
            <dt className="text-slate-500">{m.supplier}</dt>
            <dd className="font-medium">{rec.supplier_name}</dd>
            {recEntry && (
              <>
                <dt className="text-slate-500">{m.total}</dt>
                <dd>
                  {formatAmount(recEntry.source.total_amount, locale, numberFormat)}{" "}
                  {currencyLabel(recEntry.source.currency, t)}
                </dd>
              </>
            )}
            <dt className="text-slate-500">{m.rationale}</dt>
            <dd className="whitespace-pre-wrap">{rec.rationale}</dd>
            {req.note && (
              <>
                <dt className="text-slate-500">{m.note}</dt>
                <dd className="whitespace-pre-wrap">{req.note}</dd>
              </>
            )}
          </dl>
        )}
      </section>

      {req.payload.result && <ResultGroups result={req.payload.result} />}

      <section aria-labelledby="steps-h">
        <h2 id="steps-h" className="text-lg font-semibold">{m.stepsTitle}</h2>
        <ul className="mt-2 space-y-3">
          {req.steps.map((s) => (
            <li key={s.id} className="rounded-lg border border-slate-200 bg-white p-3" data-testid={`step-${s.name}`}>
              <p className="font-medium">
                {m.stage} {localizeDigits(String(s.stage), locale)}: {s.name}{" "}
                <Badge tone={s.status === "approved" ? "green" : s.status === "active" ? "amber" : "slate"}>
                  {m.stepStatus[s.status] ?? s.status}
                </Badge>
              </p>
              <p className="text-xs text-slate-600">
                {s.role_name}
                {s.department ? ` · ${s.department}` : ""} · {m.needs}: {localizeDigits(String(s.approvals), locale)}/
                {localizeDigits(String(s.required_approvals), locale)}
              </p>
              <ul className="mt-2 space-y-1 text-sm">
                {s.decisions.map((d) => (
                  <li key={d.id}>
                    <strong>{d.actor_name}</strong> — {m.decisionLabel[d.decision]}
                    {d.comment ? `: ${d.comment}` : ""}{" "}
                    <span className="text-xs text-slate-500">{formatDate(d.decided_at, { ...dateOptions, withTime: true })}</span>
                  </li>
                ))}
              </ul>
              {s.can_decide && (
                <div className="mt-3 space-y-2 border-t border-slate-100 pt-3">
                  <h3 className="text-sm font-medium">{m.yourDecision}</h3>
                  <label className="block text-sm">
                    {m.comment}
                    <textarea rows={2} maxLength={4000} className={input} value={comments[s.id] ?? ""}
                      onChange={(e) => setComments({ ...comments, [s.id]: e.target.value })} />
                  </label>
                  <div className="flex flex-wrap gap-2">
                    <button type="button" disabled={busy} onClick={() => void decide(s, "approved")}
                      className="rounded bg-green-700 px-3 py-2 text-sm font-medium text-white disabled:opacity-50">{m.approve}</button>
                    <button type="button" disabled={busy} onClick={() => void decide(s, "changes_requested")}
                      className="rounded border border-slate-300 px-3 py-2 text-sm disabled:opacity-50">{m.requestChanges}</button>
                    <button type="button" disabled={busy} onClick={() => void decide(s, "rejected")}
                      className="rounded bg-red-700 px-3 py-2 text-sm font-medium text-white disabled:opacity-50">{m.reject}</button>
                  </div>
                </div>
              )}
            </li>
          ))}
        </ul>
      </section>

      <section aria-labelledby="hist-h">
        <h2 id="hist-h" className="text-lg font-semibold">{m.historyTitle}</h2>
        <ol className="mt-2 space-y-1 text-sm" data-testid="history">
          {req.history.map((e, i) => (
            <li key={i}>
              <span className="text-xs text-slate-500">{formatDate(e.at, { ...dateOptions, withTime: true })}</span>{" "}
              {m.event[e.kind]}
              {e.actor_name ? ` — ${e.actor_name}` : ""}
              {e.kind === "decision" && typeof e.detail.decision === "string"
                ? `: ${m.decisionLabel[e.detail.decision] ?? e.detail.decision}`
                : ""}
            </li>
          ))}
        </ol>
      </section>
    </div>
  );
}
