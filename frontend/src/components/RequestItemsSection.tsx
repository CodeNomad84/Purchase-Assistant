"use client";

/**
 * The customer's requested lines, as read from the uploaded request sheet, and the supplier search
 * that each line triggers. The page never infers anything: a line without a quantity stays without
 * one, an unreadable row is listed as an issue, and "not searched yet" is shown as such rather than
 * as "no supplier found".
 */

import { useCallback, useEffect, useRef, useState } from "react";
import {
  apiGet,
  apiPost,
  apiUpload,
  type Issue,
  type RequestItems,
  type RequestItemsSearch,
} from "@/lib/api";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { errorText } from "@/components/ui";
import { formatAmount, localizeDigits } from "@/lib/format";

const POLL_MS = 2000;
const MAX_POLLS = 15;

export function RequestItemsSection({
  requestId,
  email,
  canUpload,
  numberFormat,
}: {
  requestId: string;
  email: string;
  canUpload: boolean;
  numberFormat: "locale" | "western" | "european" | "persian";
}) {
  const { t, locale } = useI18n();
  const s = t.salesRequests.items;
  const mRef = useMessagesRef();
  const [data, setData] = useState<RequestItems | null>(null);
  const [issues, setIssues] = useState<Issue[]>([]);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const polls = useRef(0);

  const load = useCallback(async () => {
    try {
      const out = await apiGet<RequestItems>(`/api/v1/sales-requests/${requestId}/items`, email);
      setData(out);
    } catch (e) {
      setError(errorText(e, mRef.current));
    }
  }, [requestId, email, mRef]);

  useEffect(() => {
    void load();
  }, [load]);

  // The supplier search runs after the upload response, so poll briefly while lines are pending.
  const pending = data?.items.some((i) => i.searched_at === null) ?? false;
  useEffect(() => {
    if (!pending || polls.current >= MAX_POLLS) return;
    const timer = setTimeout(() => {
      polls.current += 1;
      void load();
    }, POLL_MS);
    return () => clearTimeout(timer);
  }, [pending, data, load]);

  async function upload(file: File) {
    setBusy(true);
    setError(null);
    setNotice(null);
    polls.current = 0;
    const form = new FormData();
    form.append("file", file);
    try {
      const out = await apiUpload<RequestItems>(
        `/api/v1/sales-requests/${requestId}/items`,
        form,
        email,
      );
      setData(out);
      setIssues(out.issues);
      if (out.duplicate) setNotice(s.duplicate);
    } catch (e) {
      setError(errorText(e, mRef.current));
    } finally {
      setBusy(false);
    }
  }

  async function retry() {
    setBusy(true);
    setError(null);
    polls.current = 0;
    try {
      await apiPost<RequestItemsSearch>(
        `/api/v1/sales-requests/${requestId}/items/search`,
        {},
        email,
      );
      await load();
    } catch (e) {
      setError(errorText(e, mRef.current));
    } finally {
      setBusy(false);
    }
  }

  const status = (item: RequestItems["items"][number]) => {
    if (item.search_error) return `${s.failed} (${item.search_error})`;
    if (item.searched_at === null) return s.searching;
    return item.candidates.length === 0 ? s.none : `${item.candidates.length} ${s.suppliers}`;
  };

  return (
    <section aria-labelledby="request-items-h" className="space-y-3" data-testid="request-items">
      <h2 id="request-items-h" className="text-lg font-semibold">
        {s.title}
      </h2>
      <p className="max-w-3xl text-sm text-slate-600">{s.intro}</p>
      {error && (
        <p role="alert" className="rounded border border-red-200 bg-red-50 p-3 text-sm text-red-900">
          {error}
        </p>
      )}
      {notice && (
        <p
          role="status"
          className="rounded border border-green-200 bg-green-50 p-3 text-sm text-green-900"
        >
          {notice}
        </p>
      )}

      {canUpload && (
        <div className="flex flex-wrap items-center gap-3">
          <label className="inline-flex cursor-pointer items-center gap-2 rounded border border-blue-700 px-3 py-1.5 text-sm text-blue-800">
            <input
              type="file"
              accept=".csv,.xlsx,.xls,.docx"
              className="sr-only"
              disabled={busy}
              onChange={(e) => {
                const file = e.target.files?.[0];
                e.target.value = "";
                if (file) void upload(file);
              }}
            />
            {busy ? s.uploading : s.upload}
          </label>
          <span className="text-xs text-slate-600">{s.formats}</span>
        </div>
      )}

      {issues.length > 0 && (
        <div
          className="rounded border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900"
          data-testid="request-item-issues"
        >
          <p className="font-medium">{s.issues}</p>
          <ul className="mt-1 list-disc ps-5">
            {issues.map((issue, index) => (
              <li key={`${issue.code}-${index}`}>{issue.message}</li>
            ))}
          </ul>
        </div>
      )}

      {!data ? (
        <p role="status">{s.searching}</p>
      ) : data.items.length === 0 ? (
        <p className="text-sm text-slate-600">{s.noItems}</p>
      ) : (
        <div className="overflow-x-auto rounded-lg border border-slate-200 bg-white">
          <table className="w-full text-sm">
            <thead className="bg-slate-50 text-xs uppercase text-slate-600">
              <tr>
                <th className="px-3 py-2 text-start">{s.colLine}</th>
                <th className="px-3 py-2 text-start">{s.colName}</th>
                <th className="px-3 py-2 text-start">{s.colQuantity}</th>
                <th className="px-3 py-2 text-start">{s.colStatus}</th>
              </tr>
            </thead>
            <tbody>
              {data.items.map((item) => (
                <tr key={item.id} className="border-t border-slate-100 align-top">
                  <td className="px-3 py-2">{localizeDigits(String(item.line_number), locale)}</td>
                  <td className="px-3 py-2">
                    <span className="font-medium">{item.name}</span>
                    <span className="mt-0.5 block text-xs text-slate-600">
                      {[item.product_code, item.manufacturer, item.model]
                        .filter(Boolean)
                        .join(" · ")}
                    </span>
                  </td>
                  <td className="whitespace-nowrap px-3 py-2">
                    {item.quantity === null
                      ? "—"
                      : `${formatAmount(item.quantity, locale, numberFormat)}${
                          item.unit ? ` ${item.unit}` : ""
                        }`}
                  </td>
                  <td className="px-3 py-2">
                    <span>{status(item)}</span>
                    {item.candidates.length > 0 && (
                      <ul className="mt-1 space-y-0.5 text-xs">
                        {item.candidates.map((c) => (
                          <li key={c.result_id}>
                            <a
                              className="text-blue-700 underline"
                              href={c.source_url}
                              target="_blank"
                              rel="noreferrer noopener"
                            >
                              {c.supplier_name ?? c.title ?? c.source_url}
                            </a>
                            {c.reported_price && c.currency
                              ? ` — ${formatAmount(c.reported_price, locale, numberFormat)} ${
                                  c.currency
                                }`
                              : ""}
                          </li>
                        ))}
                      </ul>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {canUpload && data !== null && data.items.length > 0 && (
        <button
          type="button"
          disabled={busy}
          onClick={() => void retry()}
          className="rounded border border-slate-300 px-3 py-1.5 text-sm disabled:opacity-50"
        >
          {busy ? s.retrying : s.retry}
        </button>
      )}
    </section>
  );
}

