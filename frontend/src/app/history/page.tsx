"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { apiGet, apiPost, type HistoryItem, type SearchResponse } from "@/lib/api";
import { messages as m } from "@/lib/messages";
import { useUser } from "@/lib/user";
import { Alert, Badge, errorText, formatAge } from "@/components/ui";

export default function HistoryPage() {
  const { current } = useUser();
  const email = current?.email;
  const router = useRouter();
  const [q, setQ] = useState("");
  const [debounced, setDebounced] = useState("");
  const [items, setItems] = useState<HistoryItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);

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
      .catch((e: unknown) => setError(errorText(e)));
  }, [email, debounced]);
  useEffect(load, [load]);

  async function refresh(id: string) {
    if (!email) return;
    setBusyId(id);
    setError(null);
    try {
      const r = await apiPost<SearchResponse>(`/api/v1/searches/${id}/refresh`, {}, email);
      router.push(`/discovery?id=${r.search_id}`);
    } catch (e) {
      setError(errorText(e));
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
      <label className="block max-w-md text-sm">
        <span className="sr-only">{m.history.filter}</span>
        <input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder={m.history.filter} className="w-full rounded border border-slate-300 bg-white px-3 py-2" />
      </label>
      {error && <Alert title="Could not complete the request" message={error} onRetry={load} />}
      {!items && !error && <p role="status">{m.history.loading}</p>}
      {items && items.length === 0 && <p className="rounded border border-slate-200 bg-white p-4 text-sm">{m.history.empty}</p>}
      {items && items.length > 0 && (
        <div className="overflow-x-auto rounded-lg border border-slate-200 bg-white">
          <table className="w-full min-w-[60rem] text-left text-sm">
            <thead className="bg-slate-50 text-slate-600">
              <tr>{["Query", "Provider", "Result", "Cache", "Sources", "Retrieved", ""].map((h) => <th key={h} scope="col" className="px-3 py-2">{h}</th>)}</tr>
            </thead>
            <tbody>
              {items.map((i) => (
                <tr key={i.id} className="border-t border-slate-100 align-top">
                  <td className="px-3 py-2">
                    <span className="font-medium">{i.query}</span>
                    {i.run_count_for_query > 1 && <div className="text-xs text-slate-500">{i.run_count_for_query} runs kept</div>}
                  </td>
                  <td className="px-3 py-2">{i.provider} {i.is_demo && <Badge tone="amber">DEMO</Badge>}</td>
                  <td className="px-3 py-2">
                    <Badge tone={i.status === "failed" ? "red" : "green"}>{i.status}</Badge>
                    <div className="text-xs text-slate-600">{i.result_count} results</div>
                    {i.error_codes.map((c) => <div key={c} className="text-xs text-red-800">{c}</div>)}
                  </td>
                  <td className="px-3 py-2">
                    <Badge tone={i.status === "failed" ? "slate" : i.fresh ? "green" : "amber"}>{i.fresh ? "fresh" : "expired"}</Badge>
                    {i.forced_refresh && <div className="text-xs text-slate-600">manual refresh</div>}
                  </td>
                  <td className="px-3 py-2 text-xs">{i.source_hosts.join(", ") || "—"}</td>
                  <td className="px-3 py-2 whitespace-nowrap">
                    {new Date(i.retrieved_at).toLocaleString()}
                    <div className="text-xs text-slate-500">{formatAge(i.age_seconds)}</div>
                  </td>
                  <td className="space-x-2 whitespace-nowrap px-3 py-2">
                    <Link href={`/discovery?id=${i.id}`} className="rounded border border-slate-300 px-2 py-1">{m.history.open}</Link>
                    <button type="button" disabled={busyId !== null} onClick={() => void refresh(i.id)} className="rounded border border-slate-300 px-2 py-1 disabled:opacity-50">
                      {busyId === i.id ? m.history.refreshing : m.history.refresh}
                    </button>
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
