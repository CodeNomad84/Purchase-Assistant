"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { apiGet, type QuotationListItem, type QuotationOptions } from "@/lib/api";
import { currencyLabel, formatAmount, formatDate, localizeDigits } from "@/lib/format";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { useUser } from "@/lib/user";
import { Alert, Badge, errorText, humanize } from "@/components/ui";

const STATUS_TONE: Record<string, "green" | "amber" | "red" | "slate"> = {
  approved: "green",
  pending_review: "amber",
  candidate: "amber",
  blocked: "red",
};

export default function QuotationsPage() {
  const { current, permissions } = useUser();
  const email = current?.email;
  const { t, locale, org } = useI18n();
  const m = t.quotations;
  const mRef = useMessagesRef();
  const [items, setItems] = useState<QuotationListItem[] | null>(null);
  const [options, setOptions] = useState<QuotationOptions | null>(null);
  const [filter, setFilter] = useState("");
  const [error, setError] = useState<string | null>(null);
  const canManage = permissions.includes("quote.manage");
  const numberFormat = org?.settings.number_format ?? "locale";
  const dateOptions = {
    format: org?.settings.date_format ?? "locale",
    locale,
    timeZone: org?.settings.time_zone ?? "UTC",
  } as const;

  const load = useCallback(() => {
    if (!email) return;
    setError(null);
    const query = filter ? `?inquiry_id=${encodeURIComponent(filter)}` : "";
    Promise.all([
      apiGet<QuotationListItem[]>(`/api/v1/quotations${query}`, email),
      apiGet<QuotationOptions>("/api/v1/quotations/options", email),
    ])
      .then(([list, opts]) => {
        setItems(list);
        setOptions(opts);
      })
      .catch((e: unknown) => setError(errorText(e, mRef.current)));
  }, [email, filter, mRef]);
  useEffect(load, [load]);

  if (error && !items) return <Alert title={m.loadFailed} message={error} onRetry={load} />;
  if (!items || !options) return <p role="status">{m.loading}</p>;
  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold">{m.title}</h1>
        <p className="mt-1 max-w-3xl text-sm text-slate-600">{m.intro}</p>
      </div>
      <div className="flex flex-wrap items-end gap-3">
        <label className="text-sm">
          {m.filterRequest}
          <select
            className="ms-2 rounded border border-slate-300 bg-white px-2 py-1.5"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
          >
            <option value="">{m.allRequests}</option>
            {options.inquiries.map((i) => (
              <option key={i.id} value={i.id}>
                {i.reference}
              </option>
            ))}
          </select>
        </label>
        {canManage && (
          <>
            <Link
              href="/quotations/new"
              className="rounded bg-blue-700 px-4 py-2 text-sm font-medium text-white hover:bg-blue-800"
            >
              {m.newQuotation}
            </Link>
            <Link
              href="/quotations/import"
              className="rounded border border-blue-700 px-4 py-2 text-sm font-medium text-blue-800 hover:bg-blue-50"
            >
              {m.importFile}
            </Link>
          </>
        )}
      </div>
      {items.length === 0 ? (
        <p className="text-sm text-slate-600">{m.listEmpty}</p>
      ) : (
        <div className="overflow-x-auto rounded-lg border border-slate-200 bg-white">
          <table className="w-full text-sm" data-testid="quotation-list">
            <thead className="bg-slate-50 text-xs uppercase text-slate-600">
              <tr>
                <th className="px-3 py-2 text-start">{m.colRequest}</th>
                <th className="px-3 py-2 text-start">{m.colSupplier}</th>
                <th className="px-3 py-2 text-start">{m.colReference}</th>
                <th className="px-3 py-2 text-start">{m.colRevisions}</th>
                <th className="px-3 py-2 text-start">{m.colTotal}</th>
                <th className="px-3 py-2 text-start">{m.colValid}</th>
                <th className="px-3 py-2 text-start">{m.colStatus}</th>
                <th className="px-3 py-2" />
              </tr>
            </thead>
            <tbody>
              {items.map((q) => (
                <tr key={q.id} className="border-t border-slate-100" data-testid={`quote-${q.quotation_reference}`}>
                  <td className="px-3 py-2 font-medium">{q.inquiry_reference}</td>
                  <td className="px-3 py-2">
                    {q.supplier_name}{" "}
                    <Badge tone={STATUS_TONE[q.supplier_status] ?? "slate"}>{humanize(q.supplier_status)}</Badge>
                  </td>
                  <td className="px-3 py-2">{q.quotation_reference ?? m.noReference}</td>
                  <td className="px-3 py-2">{localizeDigits(String(q.revision_count), locale)}</td>
                  <td className="px-3 py-2 whitespace-nowrap">
                    {formatAmount(q.total_amount, locale, numberFormat)}{" "}
                    <span className="text-xs text-slate-600">{currencyLabel(q.currency, t)}</span>
                  </td>
                  <td className="px-3 py-2">
                    {q.valid_until ? formatDate(q.valid_until, { ...dateOptions }) : "—"}{" "}
                    {q.is_expired && <Badge tone="red">{m.expired}</Badge>}
                  </td>
                  <td className="px-3 py-2">
                    <Badge>{m.status[q.status] ?? q.status}</Badge>
                  </td>
                  <td className="px-3 py-2 text-end">
                    <Link className="text-blue-700 underline" href={`/quotations/${q.id}`}>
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
