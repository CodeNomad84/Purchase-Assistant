"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { apiGet, apiPost, type CustomerQuote } from "@/lib/api";
import { currencyLabel, formatAmount, formatDate, localizeDigits } from "@/lib/format";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { useUser } from "@/lib/user";
import { Alert, Badge, errorText } from "@/components/ui";
import { CustomerQuoteStatusBadge } from "@/components/SalesStatusBadge";
import { ExportMenu } from "@/components/ExportMenu";
import { CustomerQuoteForm } from "@/components/CustomerQuoteForm";

const REVISABLE = ["draft", "ready"];

export default function CustomerQuoteDetailPage() {
  const { id } = useParams<{ id: string }>();
  const { current, permissions } = useUser();
  const email = current?.email;
  const { t, locale, org } = useI18n();
  const m = t.customerQuotes;
  const mRef = useMessagesRef();
  const [quote, setQuote] = useState<CustomerQuote | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [revising, setRevising] = useState(false);
  const canManage = permissions.includes("customer_quote.manage");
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
    apiGet<CustomerQuote>(`/api/v1/customer-quotes/${id}`, email)
      .then(setQuote)
      .catch((e: unknown) => setError(errorText(e, mRef.current)));
  }, [email, id, mRef]);
  useEffect(load, [load]);

  async function markReady() {
    if (!email || !quote) return;
    setBusy(true);
    setError(null);
    try {
      const next = await apiPost<CustomerQuote>(
        `/api/v1/customer-quotes/${quote.id}/ready`,
        {},
        email,
      );
      setQuote(next);
      setNotice(m.readyDone);
    } catch (e) {
      setError(errorText(e, mRef.current));
      load();
    } finally {
      setBusy(false);
    }
  }

  if (error && !quote) return <Alert title={m.loadFailed} message={error} onRetry={load} />;
  if (!quote || !email) return <p role="status">{m.loading}</p>;

  const revisions = [...quote.revisions].reverse();
  const latestNumber = revisions[0]?.revision_number;
  const canRevise = canManage && REVISABLE.includes(quote.status);

  return (
    <div className="space-y-6">
      <div>
        <Link href={`/sales/requests/${quote.sales_request_id}`} className="text-sm text-blue-700 underline">
          ← {m.back}
        </Link>
        <h1 className="mt-1 text-2xl font-semibold" dir="ltr">
          {quote.reference ?? m.noReference}
        </h1>
        <p className="mt-1 flex flex-wrap items-center gap-2 text-sm text-slate-600">
          <CustomerQuoteStatusBadge status={quote.status} />
          <Link href={`/sales/requests/${quote.sales_request_id}`} className="text-blue-700 underline">
            {m.request}
          </Link>
          · {m.version} {num(quote.version)} · {formatDate(quote.created_at, { ...dateOptions, withTime: true })}
        </p>
      </div>

      {notice && (
        <p role="status" className="rounded border border-green-200 bg-green-50 p-3 text-sm text-green-900">
          {notice}
        </p>
      )}
      {error && (
        <p role="alert" data-testid="customer-quote-error" className="rounded border border-red-200 bg-red-50 p-3 text-sm text-red-900">
          {error}
        </p>
      )}

      <div className="flex flex-wrap items-center gap-3" data-testid="customer-quote-actions">
        <ExportMenu
          quoteId={quote.id}
          reference={quote.reference}
          email={email}
          onError={setError}
        />
        {canManage && quote.status === "draft" && (
          <button
            type="button"
            disabled={busy}
            onClick={() => void markReady()}
            className="rounded border border-blue-700 px-4 py-2 text-sm font-medium text-blue-800 disabled:opacity-50"
          >
            {busy ? m.working : m.ready}
          </button>
        )}
        {canRevise && (
          <button
            type="button"
            onClick={() => setRevising((v) => !v)}
            className="rounded border border-slate-300 px-4 py-2 text-sm hover:bg-slate-50"
          >
            {m.revise}
          </button>
        )}
      </div>
      {quote.status === "draft" && canManage && (
        <p className="text-sm text-slate-600">{m.readyHint}</p>
      )}
      {!canManage && (
        <p role="note" className="rounded border border-slate-200 bg-slate-50 p-3 text-sm">
          {m.readOnly}
        </p>
      )}
      {canRevise && revising && (
        <section
          aria-label={m.reviseTitle}
          className="space-y-3 rounded-lg border border-slate-200 bg-white p-4"
        >
          <h2 className="text-lg font-semibold">{m.reviseTitle}</h2>
          <CustomerQuoteForm
            mode="revise"
            email={email}
            current={quote}
            onSaved={(next) => {
              setQuote(next);
              setRevising(false);
              setNotice(m.revised);
            }}
          />
          <button type="button" onClick={() => setRevising(false)} className="text-sm underline">
            {m.cancel}
          </button>
        </section>
      )}

      <div className="space-y-4">
        <h2 className="text-lg font-semibold">{m.history}</h2>
        {revisions.length === 0 ? (
          <p className="text-sm text-slate-600">{m.noRevision}</p>
        ) : (
          revisions.map((rev) => {
            const isCurrent = rev.revision_number === latestNumber;
            return (
              <section
                key={rev.revision_number}
                className="rounded-lg border border-slate-200 bg-white p-4"
                data-testid={`quote-revision-${rev.revision_number}`}
                aria-label={`${m.revision} ${rev.revision_number}`}
              >
                <h3 className="font-semibold">
                  {m.revision} {num(rev.revision_number)} {isCurrent && <Badge tone="blue">{m.current}</Badge>}
                </h3>
                <dl className="mt-2 grid gap-x-6 gap-y-1 text-sm md:grid-cols-4">
                  <div>
                    <dt className="text-slate-500">{m.total}</dt>
                    <dd data-testid={`quote-revision-total-${rev.revision_number}`}>
                      {formatAmount(rev.total_amount, locale, numberFormat)}{" "}
                      {currencyLabel(rev.currency, t)}
                    </dd>
                  </div>
                  <div>
                    <dt className="text-slate-500">{m.quotedOn}</dt>
                    <dd>{rev.quoted_on ? formatDate(rev.quoted_on, dateOptions) : m.notProvided}</dd>
                  </div>
                  <div>
                    <dt className="text-slate-500">{m.validUntil}</dt>
                    <dd>{rev.valid_until ? formatDate(rev.valid_until, dateOptions) : m.notProvided}</dd>
                  </div>
                  <div>
                    <dt className="text-slate-500">{m.recorded}</dt>
                    <dd>{formatDate(rev.created_at, { ...dateOptions, withTime: true })}</dd>
                  </div>
                </dl>
                <div className="mt-3 overflow-x-auto rounded border border-slate-200">
                  <table className="w-full text-sm">
                    <thead className="bg-slate-50 text-xs uppercase text-slate-600">
                      <tr>
                        <th className="px-3 py-2 text-start">{m.colLine}</th>
                        <th className="px-3 py-2 text-start">{m.colDescription}</th>
                        <th className="px-3 py-2 text-start">{m.colQuantity}</th>
                        <th className="px-3 py-2 text-start">{m.colUnitPrice}</th>
                        <th className="px-3 py-2 text-start">{m.colLineTotal}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {rev.lines.map((line) => (
                        <tr key={line.line_number} className="border-t border-slate-100 align-top">
                          <td className="px-3 py-2">{num(line.line_number)}</td>
                          <td className="px-3 py-2">{line.description}</td>
                          <td className="px-3 py-2 whitespace-nowrap">
                            {formatAmount(line.quantity, locale, numberFormat)} {line.unit ?? ""}
                          </td>
                          <td className="px-3 py-2">{formatAmount(line.unit_price, locale, numberFormat)}</td>
                          <td className="px-3 py-2 text-end">
                            {formatAmount(line.line_total, locale, numberFormat)}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                {(rev.terms || rev.notes) && (
                  <dl className="mt-3 grid gap-3 text-sm md:grid-cols-2">
                    {rev.terms && (
                      <div>
                        <dt className="text-slate-500">{m.terms}</dt>
                        <dd className="whitespace-pre-wrap">{rev.terms}</dd>
                      </div>
                    )}
                    {rev.notes && (
                      <div>
                        <dt className="text-slate-500">{m.notes}</dt>
                        <dd className="whitespace-pre-wrap">{rev.notes}</dd>
                      </div>
                    )}
                  </dl>
                )}

              </section>
            );
          })
        )}
      </div>
    </div>
  );
}
