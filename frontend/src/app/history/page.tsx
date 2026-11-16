"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { apiGet, apiPost, type HistoryItem, type SearchResponse } from "@/lib/api";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { formatDate, localizeDigits } from "@/lib/format";
import { useUser } from "@/lib/user";
import { Alert, Badge, errorText, formatAge } from "@/components/ui";

export default function HistoryPage() {
  const { current, permissions, permissionsReady } = useUser();
  const { t: m, locale, org } = useI18n();
  const messagesRef = useMessagesRef();
  const email = current?.email;
  const router = useRouter();
  const [q, setQ] = useState("");
  const [debounced, setDebounced] = useState("");
  const [items, setItems] = useState<HistoryItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const dateOptions = {
    format: org?.settings.date_format ?? "locale",
    locale,
    timeZone: org?.settings.time_zone ?? "UTC",
    withTime: true,
  } as const;
  const num = (value: number | string) => localizeDigits(String(value), locale);
  const canRefresh = !permissionsReady || permissions.includes("search.run");
  const readOnly = permissionsReady && !canRefresh;

  useEffect(() => {
    const t = setTimeout(() => setDebounced(q.trim()), 300);
    return () => clearTimeout(t);
  }, [q]);

  const load = useCallback(() => {
    if (!email) return;
    const qs = debounced ? `?q=${encodeURIComponent(debounced)}` : "";
    apiGet<HistoryItem[]>(`/api/v1/searches${qs}`, email)
      .then((d) => {
        setItems(d);
        setError(null);
      })
      .catch((e: unknown) => setError(errorText(e, messagesRef.current)));
  }, [email, debounced, messagesRef]);
  useEffect(load, [load]);

  async function refresh(id: string) {
    if (!email || !canRefresh) return;
    setBusyId(id);
    setError(null);
    try {
      const r = await apiPost<SearchResponse>(`/api/v1/searches/${id}/refresh`, {}, email);
      router.push(`/discovery?id=${r.search_id}`);
    } catch (e) {
      setError(errorText(e, messagesRef.current));
    } finally {
      setBusyId(null);
    }
  }

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-2xl font-semibold">{m.history.title}</h1>
        <p className="mt-1 text-sm text-slate-600">{m.history.intro}</p>
      </div>
      {readOnly && (
        <p role="note" className="rounded border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
          {m.history.readOnly}
        </p>
      )}
      <label className="block max-w-md text-sm">
        <span className="sr-only">{m.history.filter}</span>
        <input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder={m.history.filter} className="w-full rounded border border-slate-300 bg-white px-3 py-2" />
      </label>
      {error && <Alert title={m.history.loadFailed} message={error} onRetry={load} />}
      {!items && !error && <p role="status">{m.history.loading}</p>}
      {items && items.length === 0 && <p className="rounded border border-slate-200 bg-white p-4 text-sm">{m.history.empty}</p>}
      {items && items.length > 0 && (
        <div className="overflow-x-auto rounded-lg border border-slate-200 bg-white">
          <table className="w-full min-w-[60rem] text-start text-sm">
            <thead className="bg-slate-50 text-slate-600">
              <tr>{m.history.columns.map((h, index) => <th key={index} scope="col" className="px-3 py-2">{h}</th>)}</tr>
            </thead>
            <tbody>
              {items.map((i) => (
                <tr key={i.id} className="border-t border-slate-100 align-top">
                  <td className="px-3 py-2">
                    <span className="font-medium">{i.query}</span>
                    {i.run_count_for_query > 1 && (
                      <div className="text-xs text-slate-500">
                        {num(i.run_count_for_query)} {m.history.runsKept}
                      </div>
                    )}
                  </td>
                  <td className="px-3 py-2">{i.provider} {i.is_demo && <Badge tone="amber">{m.history.demo}</Badge>}</td>
                  <td className="px-3 py-2">
                    <Badge tone={i.status === "failed" ? "red" : "green"}>
                      {m.history.statuses[i.status] ?? i.status}
                    </Badge>
                    <div className="text-xs text-slate-600">{num(i.result_count)} {m.history.results}</div>
                    {i.error_codes.map((c) => <div key={c} className="text-xs text-red-800">{c}</div>)}
                  </td>
                  <td className="px-3 py-2">
                    <Badge tone={i.status === "failed" ? "slate" : i.fresh ? "green" : "amber"}>
                      {i.fresh ? m.history.fresh : m.history.expired}
                    </Badge>
                    {i.forced_refresh && <div className="text-xs text-slate-600">{m.history.manualRefresh}</div>}
                  </td>
                  <td className="px-3 py-2 text-xs">{i.source_hosts.join(", ") || "—"}</td>
                  <td className="px-3 py-2 whitespace-nowrap">
                    {formatDate(i.retrieved_at, dateOptions)}
                    <div className="text-xs text-slate-500">{formatAge(i.age_seconds, m, locale)}</div>
                  </td>
                  <td className="whitespace-nowrap px-3 py-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <Link href={`/discovery?id=${i.id}`} className="rounded border border-slate-300 px-2 py-1">{m.history.open}</Link>
                      <button
                        type="button"
                        disabled={busyId !== null || !canRefresh}
                        onClick={() => void refresh(i.id)}
                        className="rounded border border-slate-300 px-2 py-1 disabled:opacity-50"
                      >
                        {busyId === i.id ? m.history.refreshing : m.history.refresh}
                      </button>
                    </div>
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
