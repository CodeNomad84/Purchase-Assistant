"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { apiGet, type Quotation, type QuotationOptions, type QuotationRevision } from "@/lib/api";
import { currencyLabel, formatAmount, formatDate, localizeDigits } from "@/lib/format";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { useUser } from "@/lib/user";
import { Alert, Badge, errorText, humanize } from "@/components/ui";
import { QuotationForm } from "@/components/QuotationForm";

const REVISABLE = ["received", "under_review"];

export default function QuotationDetailPage() {
  const { id } = useParams<{ id: string }>();
  const { current, permissions } = useUser();
  const email = current?.email;
  const { t, locale, org } = useI18n();
  const m = t.quotations;
  const d = m.detail;
  const mRef = useMessagesRef();
  const [quote, setQuote] = useState<Quotation | null>(null);
  const [options, setOptions] = useState<QuotationOptions | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [conflict, setConflict] = useState(false);
  const canManage = permissions.includes("quote.manage");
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
    Promise.all([
      apiGet<Quotation>(`/api/v1/quotations/${id}`, email),
      apiGet<QuotationOptions>("/api/v1/quotations/options", email),
    ])
      .then(([q, o]) => {
        setQuote(q);
        setOptions(o);
      })
      .catch((e: unknown) => setError(errorText(e, mRef.current)));
  }, [email, id, mRef]);
  useEffect(load, [load]);

  if (error && !quote) return <Alert title={m.loadFailed} message={error} onRetry={load} />;
  if (!quote || !options || !email) return <p role="status">{m.loading}</p>;

  const none = <span className="text-slate-500">{d.notProvided}</span>;
  const revisions = [...quote.revisions].reverse();
  const latest = revisions[0];
  const sourceText = (kind: string) =>
    kind === "manual" ? d.sourceManual : kind === "import" ? d.sourceImport : d.sourceUnknown;
  const revisable = canManage && REVISABLE.includes(quote.status) && quote.supplier_status !== "blocked";

  const renderRevision = (rev: QuotationRevision, isCurrent: boolean) => (
    <section
      key={rev.id}
      className="rounded-lg border border-slate-200 bg-white p-4"
      data-testid={`revision-${rev.revision_number}`}
      aria-label={`${d.revision} ${rev.revision_number}`}
    >
      <h3 className="font-semibold">
        {d.revision} {num(rev.revision_number)} {isCurrent && <Badge tone="blue">{d.current}</Badge>}{" "}
        {rev.is_expired && <Badge tone="red">{m.expired}</Badge>}
      </h3>
      <dl className="mt-2 grid gap-x-6 gap-y-1 text-sm md:grid-cols-3">
        <div>
          <dt className="text-slate-500">{m.colTotal}</dt>
          <dd data-testid={`rev-total-${rev.revision_number}`}>
            {formatAmount(rev.total_amount, locale, numberFormat)} {currencyLabel(rev.currency, t)}
          </dd>
        </div>
        <div>
          <dt className="text-slate-500">{d.lead}</dt>
          <dd>{rev.lead_time_days === null ? none : `${num(rev.lead_time_days)} ${d.days}`}</dd>
        </div>
        <div>
          <dt className="text-slate-500">{d.terms}</dt>
          <dd>{rev.payment_terms ?? none}</dd>
        </div>
        <div>
          <dt className="text-slate-500">{d.quotedOn}</dt>
          <dd>{rev.quoted_on ? formatDate(rev.quoted_on, dateOptions) : none}</dd>
        </div>
        <div>
          <dt className="text-slate-500">{d.validUntil}</dt>
          <dd>{rev.valid_until ? formatDate(rev.valid_until, dateOptions) : none}</dd>
        </div>
        <div>
          <dt className="text-slate-500">{d.source}</dt>
          <dd>{sourceText(rev.source_kind)}</dd>
        </div>
        {rev.revision_reason && (
          <div className="md:col-span-3">
            <dt className="text-slate-500">{d.reason}</dt>
            <dd>{rev.revision_reason}</dd>
          </div>
        )}
      </dl>
      {rev.lines === null ? (
        <p className="mt-3 text-sm text-slate-600">{d.notItemized}</p>
      ) : (
        <div className="mt-3 overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="bg-slate-50 text-xs uppercase text-slate-600">
              <tr>
                <th className="px-2 py-1 text-start">{m.form.colLine}</th>
                <th className="px-2 py-1 text-start">{m.form.colItem}</th>
                <th className="px-2 py-1 text-start">{m.form.colQuantity}</th>
                <th className="px-2 py-1 text-start">{m.form.colPrice}</th>
                <th className="px-2 py-1 text-end">{m.form.colLineTotal}</th>
              </tr>
            </thead>
            <tbody>
              {rev.lines.map((l) => (
                <tr key={l.line_number} className="border-t border-slate-100">
                  <td className="px-2 py-1">{num(l.line_number)}</td>
                  <td className="px-2 py-1">{l.description}</td>
                  <td className="px-2 py-1 whitespace-nowrap">
                    {formatAmount(l.quantity, locale, numberFormat)} {l.unit ?? ""}
                    {(l.quantity_differs || l.unit_differs) && (
                      <span className="block text-xs text-amber-800">
                        {d.requested}: {formatAmount(l.requested_quantity, locale, numberFormat)}{" "}
                        {l.requested_unit ?? ""}
                      </span>
                    )}
                  </td>
                  <td className="px-2 py-1">{formatAmount(l.unit_price, locale, numberFormat)}</td>
                  <td className="px-2 py-1 text-end">{formatAmount(l.line_total, locale, numberFormat)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {rev.lines_missing.length > 0 && (
            <p className="mt-2 text-sm text-amber-900">
              {d.missingLines}: {rev.lines_missing.map((n) => num(n)).join(", ")}
            </p>
          )}
        </div>
      )}
    </section>
  );

  return (
    <div className="space-y-6">
      <div>
        <Link href="/quotations" className="text-sm text-blue-700 underline">
          ← {d.back}
        </Link>
        <h1 className="mt-1 text-2xl font-semibold">
          {quote.quotation_reference ?? m.noReference}
          <span className="font-normal text-slate-600"> — {quote.supplier_name}</span>
        </h1>
        <p className="mt-1 text-sm text-slate-600">
          {d.request}: {quote.inquiry_reference} · <Badge>{m.status[quote.status] ?? quote.status}</Badge>{" "}
          <Badge>{humanize(quote.supplier_status)}</Badge>
        </p>
        {permissions.includes("comparison.read") && (
          <p className="mt-1 text-sm">
            <Link href="/comparison" className="text-blue-700 underline">
              {d.toComparison}
            </Link>
          </p>
        )}
      </div>
      {notice && (
        <p role="status" className="rounded border border-green-200 bg-green-50 p-3 text-sm text-green-900">
          {notice}
        </p>
      )}
      {conflict && (
        <p role="alert" data-testid="quotation-conflict" className="rounded border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900">
          {m.form.conflict}
        </p>
      )}
      {!canManage && (
        <p role="note" className="rounded border border-slate-200 bg-slate-50 p-3 text-sm">
          {d.readOnly}
        </p>
      )}
      {quote.warnings.length > 0 && (
        <ul className="space-y-1 rounded border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900" data-testid="quotation-warnings">
          {quote.warnings.map((w) => (
            <li key={w}>{m.warnings[w] ?? w}</li>
          ))}
        </ul>
      )}
      <div className="space-y-4">
        <h2 className="text-lg font-semibold">{d.history}</h2>
        {revisions.map((r) => renderRevision(r, r.id === latest.id))}
      </div>
      {canManage && !REVISABLE.includes(quote.status) && (
        <p className="text-sm text-slate-600">{d.notRevisable}</p>
      )}
      {revisable && (
        <section className="rounded-lg border border-slate-200 bg-white p-4">
          <h2 className="mb-3 text-lg font-semibold">{m.form.titleRevise}</h2>
          <QuotationForm
            key={latest.id}
            mode="revise"
            email={email}
            options={options}
            current={quote}
            onSaved={(q) => {
              setQuote(q);
              setConflict(false);
              setNotice(d.saved);
            }}
            onConflict={() => {
              setConflict(true);
              load();
            }}
          />
        </section>
      )}
    </div>
  );
}
