"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import {
  apiGet,
  apiPost,
  type ComparableInquiry,
  type ComparisonListItem,
  type Comparison,
} from "@/lib/api";
import { formatDate, localizeDigits } from "@/lib/format";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { useUser } from "@/lib/user";
import { Alert, Badge, errorText } from "@/components/ui";

export default function ComparisonListPage() {
  const { current, permissions } = useUser();
  const email = current?.email;
  const { t, locale, org } = useI18n();
  const m = t.comparison;
  const mRef = useMessagesRef();
  const router = useRouter();
  const [items, setItems] = useState<ComparisonListItem[] | null>(null);
  const [rfqs, setRfqs] = useState<ComparableInquiry[]>([]);
  const [pick, setPick] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const canManage = permissions.includes("comparison.manage");
  const dateOptions = {
    format: org?.settings.date_format ?? "locale",
    locale,
    timeZone: org?.settings.time_zone ?? "UTC",
  } as const;

  const load = useCallback(() => {
    if (!email) return;
    setError(null);
    Promise.all([
      apiGet<ComparisonListItem[]>("/api/v1/comparisons", email),
      apiGet<ComparableInquiry[]>("/api/v1/comparisons/inquiries", email),
    ])
      .then(([list, inquiries]) => {
        setItems(list);
        setRfqs(inquiries);
      })
      .catch((e: unknown) => setError(errorText(e, mRef.current)));
  }, [email, mRef]);
  useEffect(load, [load]);

  async function create() {
    if (!email || !pick) return;
    setBusy(true);
    setError(null);
    try {
      const created = await apiPost<Comparison>("/api/v1/comparisons", { inquiry_id: pick }, email);
      router.push(`/comparison/${created.id}`);
    } catch (e) {
      setError(errorText(e, mRef.current));
      setBusy(false);
    }
  }

  if (error && !items) return <Alert title={m.loadFailed} message={error} onRetry={load} />;
  if (!items) return <p role="status">{m.loading}</p>;
  return (
    <div className="space-y-8">
      <div>
        <h1 className="text-2xl font-semibold">{m.title}</h1>
        <p className="mt-1 max-w-3xl text-sm text-slate-600">{m.intro}</p>
      </div>
      {error && (
        <p role="alert" className="rounded border border-red-200 bg-red-50 p-3 text-sm text-red-900">
          {error}
        </p>
      )}
      {canManage && (
        <section className="rounded-lg border border-slate-200 bg-white p-4" aria-labelledby="new-h">
          <h2 id="new-h" className="text-lg font-semibold">
            {m.newTitle}
          </h2>
          {rfqs.length === 0 ? (
            <p className="mt-2 text-sm text-slate-600">{m.rfqNone}</p>
          ) : (
            <div className="mt-3 flex flex-wrap items-end gap-2">
              <select
                aria-label={m.chooseRfq}
                className="min-w-[16rem] rounded border border-slate-300 bg-white px-2 py-1.5"
                value={pick}
                onChange={(e) => setPick(e.target.value)}
              >
                <option value="">{m.chooseRfq}</option>
                {rfqs.map((r) => (
                  <option key={r.inquiry_id} value={r.inquiry_id}>
                    {r.reference}
                    {r.title && r.title !== r.reference ? ` — ${r.title}` : ""} (
                    {localizeDigits(String(r.quote_count), locale)} {m.quotes})
                  </option>
                ))}
              </select>
              <button
                type="button"
                disabled={!pick || busy}
                onClick={() => void create()}
                className="rounded bg-blue-700 px-4 py-2 text-sm font-medium text-white hover:bg-blue-800 disabled:opacity-50"
              >
                {busy ? m.working : m.create}
              </button>
            </div>
          )}
        </section>
      )}
      {items.length === 0 ? (
        <p className="text-sm text-slate-600">{m.listEmpty}</p>
      ) : (
        <div className="overflow-x-auto rounded-lg border border-slate-200 bg-white">
          <table className="w-full text-sm" data-testid="comparison-list">
            <thead className="bg-slate-50 text-xs uppercase text-slate-600">
              <tr>
                <th className="px-3 py-2 text-start">{m.colRequest}</th>
                <th className="px-3 py-2 text-start">{m.colStatus}</th>
                <th className="px-3 py-2 text-start">{m.colVersion}</th>
                <th className="px-3 py-2 text-start">{m.quotes}</th>
                <th className="px-3 py-2 text-start">{m.colUpdated}</th>
                <th className="px-3 py-2" />
              </tr>
            </thead>
            <tbody>
              {items.map((c) => (
                <tr key={c.id} className="border-t border-slate-100">
                  <td className="px-3 py-2 font-medium">
                    {c.inquiry_reference}
                    {c.title ? <span className="font-normal text-slate-600"> — {c.title}</span> : null}
                  </td>
                  <td className="px-3 py-2">
                    <Badge tone={c.has_recommendation ? "blue" : "slate"}>
                      {c.status === "recommended" ? m.statusRecommended : m.statusDraft}
                    </Badge>
                  </td>
                  <td className="px-3 py-2">{localizeDigits(String(c.version), locale)}</td>
                  <td className="px-3 py-2">{localizeDigits(String(c.quote_count), locale)}</td>
                  <td className="px-3 py-2">{formatDate(c.updated_at, { ...dateOptions, withTime: true })}</td>
                  <td className="px-3 py-2 text-end">
                    <Link className="text-blue-700 underline" href={`/comparison/${c.id}`}>
                      {m.open}
                    </Link>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
