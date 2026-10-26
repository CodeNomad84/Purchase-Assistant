"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { apiGet, type RfqPage, type RfqStatus } from "@/lib/api";
import { formatDate, localizeDigits } from "@/lib/format";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { useUser } from "@/lib/user";
import { Alert, errorText } from "@/components/ui";
import { RfqStatusBadge } from "@/components/RfqStatusBadge";

const PAGE = 25;
const STATUSES: RfqStatus[] = [
  "draft",
  "open",
  "evaluation",
  "approval_pending",
  "approved",
  "rejected",
  "closed",
  "cancelled",
];

export default function RfqListPage() {
  const { current, permissions } = useUser();
  const email = current?.email;
  const { t, locale, org } = useI18n();
  const m = t.rfqs;
  const mRef = useMessagesRef();
  const [page, setPage] = useState<RfqPage | null>(null);
  const [term, setTerm] = useState("");
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("");
  const [offset, setOffset] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const canManage = permissions.includes("inquiry.manage");
  const dateOptions = {
    format: org?.settings.date_format ?? "locale",
    locale,
    timeZone: org?.settings.time_zone ?? "UTC",
  } as const;
  const num = (n: number) => localizeDigits(String(n), locale);

  // debounce the search box
  useEffect(() => {
    const id = setTimeout(() => {
      setQ(term.trim());
      setOffset(0);
    }, 250);
    return () => clearTimeout(id);
  }, [term]);

  const load = useCallback(() => {
    if (!email) return;
    setError(null);
    const params = new URLSearchParams({ limit: String(PAGE), offset: String(offset) });
    if (q) params.set("q", q);
    if (status) params.set("status", status);
    apiGet<RfqPage>(`/api/v1/rfqs?${params.toString()}`, email)
      .then(setPage)
      .catch((e: unknown) => setError(errorText(e, mRef.current)));
  }, [email, q, status, offset, mRef]);
  useEffect(load, [load]);

  if (error && !page) return <Alert title={m.loadFailed} message={error} onRetry={load} />;
  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold">{m.title}</h1>
        <p className="mt-1 max-w-3xl text-sm text-slate-600">{m.intro}</p>
      </div>
      <div className="flex flex-wrap items-end gap-3">
        <input
          type="search"
          aria-label={m.search}
          placeholder={m.search}
          className="min-w-[16rem] rounded border border-slate-300 bg-white px-2 py-1.5 text-sm"
          value={term}
          onChange={(e) => setTerm(e.target.value)}
        />
        <select
          aria-label={m.colStatus}
          className="rounded border border-slate-300 bg-white px-2 py-1.5 text-sm"
          value={status}
          onChange={(e) => {
            setStatus(e.target.value);
            setOffset(0);
          }}
        >
          <option value="">{m.allStatuses}</option>
          {STATUSES.map((s) => (
            <option key={s} value={s}>
              {m.status[s]}
            </option>
          ))}
        </select>
        {canManage && (
          <Link
            href="/rfqs/new"
            className="rounded bg-blue-700 px-4 py-2 text-sm font-medium text-white hover:bg-blue-800"
          >
            {m.newRequest}
          </Link>
        )}
      </div>
      {!page ? (
        <p role="status">{m.loading}</p>
      ) : page.items.length === 0 ? (
        <p className="text-sm text-slate-600">{m.listEmpty}</p>
      ) : (
        <>
          <div className="overflow-x-auto rounded-lg border border-slate-200 bg-white">
            <table className="w-full text-sm" data-testid="rfq-list">
              <thead className="bg-slate-50 text-xs uppercase text-slate-600">
                <tr>
                  <th className="px-3 py-2 text-start">{m.colReference}</th>
                  <th className="px-3 py-2 text-start">{m.colTitle}</th>
                  <th className="px-3 py-2 text-start">{m.colStatus}</th>
                  <th className="px-3 py-2 text-start">{m.colRequester}</th>
                  <th className="px-3 py-2 text-start">{m.colItems}</th>
                  <th className="px-3 py-2 text-start">{m.colQuotes}</th>
                  <th className="px-3 py-2 text-start">{m.colUpdated}</th>
                  <th className="px-3 py-2" />
                </tr>
              </thead>
              <tbody>
                {page.items.map((r) => (
                  <tr key={r.id} className="border-t border-slate-100" data-testid={`rfq-${r.reference}`}>
                    <td className="px-3 py-2 font-medium" dir="ltr">
                      {r.reference}
                    </td>
                    <td className="px-3 py-2">{r.title ?? "—"}</td>
                    <td className="px-3 py-2">
                      <RfqStatusBadge status={r.status} />
                    </td>
                    <td className="px-3 py-2">{r.requester_name ?? "—"}</td>
                    <td className="px-3 py-2">{num(r.line_count)}</td>
                    <td className="px-3 py-2">{num(r.quote_count)}</td>
                    <td className="px-3 py-2">{formatDate(r.updated_at, { ...dateOptions, withTime: true })}</td>
                    <td className="px-3 py-2 text-end">
                      <Link className="text-blue-700 underline" href={`/rfqs/${r.id}`}>
                        {m.open}
                      </Link>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="flex items-center gap-3 text-sm text-slate-600">
            <span data-testid="rfq-total">
              {num(page.total)} {m.results}
            </span>
            <button
              type="button"
              disabled={offset === 0}
              onClick={() => setOffset(Math.max(0, offset - PAGE))}
              className="rounded border border-slate-300 px-2 py-1 disabled:opacity-40"
            >
              {m.previous}
            </button>
            <button
              type="button"
              disabled={offset + PAGE >= page.total}
              onClick={() => setOffset(offset + PAGE)}
              className="rounded border border-slate-300 px-2 py-1 disabled:opacity-40"
            >
              {m.next}
            </button>
          </div>
        </>
      )}
    </div>
  );
}
