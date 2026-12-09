"use client";

import { Fragment, useState } from "react";
import type { ComparisonResult, EntryResult } from "@/lib/api";
import { currencyLabel, formatAmount, formatDate, localizeDigits } from "@/lib/format";
import { useI18n } from "@/lib/i18n";
import { Badge, humanize } from "@/components/ui";

const STATUS_TONE: Record<string, "green" | "amber" | "red" | "slate"> = {
  approved: "green",
  pending_review: "amber",
  candidate: "amber",
  blocked: "red",
};

/** One table per currency: currencies are never mixed, converted or ranked against each other. */
export function ResultGroups({
  result,
  selectable,
  selected,
  onSelect,
}: {
  result: ComparisonResult;
  selectable?: boolean;
  selected?: string | null;
  onSelect?: (quoteId: string) => void;
}) {
  const { t, locale, org } = useI18n();
  const m = t.comparison;
  const numberFormat = org?.settings.number_format ?? "locale";
  const dateOptions = {
    format: org?.settings.date_format ?? "locale",
    locale,
    timeZone: org?.settings.time_zone ?? "UTC",
  } as const;
  const num = (n: number | string) => localizeDigits(String(n), locale);
  const [open, setOpen] = useState<string | null>(null);
  const none = <span className="text-slate-500">{m.notProvided}</span>;

  const row = (e: EntryResult) => (
    <Fragment key={e.quote_id}>
      <tr
        className={`border-t border-slate-100 align-top ${e.complete ? "" : "bg-amber-50"}`}
        data-testid={`entry-${e.supplier_name}`}
      >
        <td className="px-3 py-2 text-center">{e.rank === null ? "—" : num(e.rank)}</td>
        <td className="px-3 py-2">
          <div className="font-medium">{e.supplier_name}</div>
          <Badge tone={STATUS_TONE[e.supplier_status] ?? "slate"}>
            {humanize(e.supplier_status)}
          </Badge>
          {e.quotation_reference && (
            <div className="text-xs text-slate-600" data-testid={`ref-${e.supplier_name}`}>
              {m.reference}: {e.quotation_reference}
            </div>
          )}
          <div className="text-xs text-slate-500">
            {m.revision} {num(e.revision_number)}
          </div>
        </td>
        <td className="px-3 py-2 whitespace-nowrap" data-testid={`total-${e.supplier_name}`}>
          {formatAmount(e.source.total_amount, locale, numberFormat)}{" "}
          <span className="text-xs text-slate-600">{currencyLabel(e.source.currency, t)}</span>
        </td>
        <td className="px-3 py-2">
          {e.source.lead_time_days === null ? none : `${num(e.source.lead_time_days)} ${m.days}`}
        </td>
        <td className="px-3 py-2">
          <div>{e.source.payment_terms ?? none}</div>
          <div className="text-xs text-slate-600" data-testid={`incoterms-${e.supplier_name}`}>
            {m.colIncoterms}: {e.source.incoterms ?? m.notProvided}
          </div>
        </td>
        {/* What this organization recorded at onboarding: shown next to the numbers, never scored. */}
        <td className="px-3 py-2 text-xs" data-testid={`record-${e.supplier_name}`}>
          <div>
            <Badge tone={e.supplier_terms.is_trusted ? "green" : "slate"}>
              {e.supplier_terms.is_trusted ? m.trusted : m.notVetted}
            </Badge>
          </div>
          <div className="text-slate-600">
            {m.creditRating}: {e.supplier_terms.credit_rating ?? m.notProvided}
          </div>
          <div className="text-slate-600">
            {m.paymentTermsOnFile}: {e.supplier_terms.payment_terms ?? m.notProvided}
          </div>
          <div className="text-slate-600">
            {m.incotermsOnFile}: {e.supplier_terms.incoterms ?? m.notProvided}
          </div>
        </td>
        <td className="px-3 py-2">
          {e.source.valid_until ? formatDate(e.source.valid_until, { ...dateOptions }) : none}
        </td>
        <td className="px-3 py-2">
          {e.weighted_score === null ? (
            <Badge tone="amber">{m.incomplete}</Badge>
          ) : (
            formatAmount(e.weighted_score, locale, numberFormat)
          )}
        </td>
        <td className="px-3 py-2">
          <ul className="space-y-0.5 text-xs">
            {e.flags.map((f) => (
              <li key={f}>{m.flags[f] ?? f}</li>
            ))}
          </ul>
        </td>
        {selectable && (
          <td className="px-3 py-2">
            {e.recommendable ? (
              <input
                type="radio"
                name="recommend"
                aria-label={`${m.selectQuote}: ${e.supplier_name}`}
                checked={selected === e.quote_id}
                onChange={() => onSelect?.(e.quote_id)}
              />
            ) : (
              <span className="text-xs text-slate-500">{m.cannotRecommend}</span>
            )}
          </td>
        )}
      </tr>
      {e.lines && (
        <tr className="bg-slate-50">
          <td />
          <td colSpan={selectable ? 9 : 8} className="px-3 py-1 text-xs">
            <button
              type="button"
              className="underline"
              onClick={() => setOpen(open === e.quote_id ? null : e.quote_id)}
            >
              {m.lineDetail}
            </button>
            {open === e.quote_id && (
              <ul className="mt-1">
                {e.lines.map((l) => (
                  <li key={l.line_number}>
                    {num(l.line_number)}. {l.description} × {formatAmount(l.quantity, locale, numberFormat)}:{" "}
                    {l.unit_price === null ? m.notProvided : formatAmount(l.unit_price, locale, numberFormat)}
                  </li>
                ))}
              </ul>
            )}
          </td>
        </tr>
      )}
    </Fragment>
  );

  return (
    <div className="space-y-6">
      {result.cross_currency && (
        <p role="note" data-testid="cross-currency" className="rounded border border-blue-200 bg-blue-50 p-3 text-sm text-blue-900">
          {m.crossCurrency}
        </p>
      )}
      {result.groups.map((g) => (
        <section key={g.currency} aria-label={`${m.currencyGroup} ${g.currency}`} data-testid={`group-${g.currency}`}>
          <h3 className="mb-2 font-semibold">
            {m.currencyGroup}: {currencyLabel(g.currency, t)}
          </h3>
          <div className="overflow-x-auto rounded-lg border border-slate-200 bg-white">
            <table className="w-full text-sm">
              <thead className="bg-slate-50 text-xs uppercase text-slate-600">
                <tr>
                  <th className="px-3 py-2">{m.colRank}</th>
                  <th className="px-3 py-2 text-start">{m.colSupplier}</th>
                  <th className="px-3 py-2 text-start">{m.colTotal}</th>
                  <th className="px-3 py-2 text-start">{m.colLead}</th>
                  <th className="px-3 py-2 text-start">{m.colTerms}</th>
                  <th className="px-3 py-2 text-start">{m.colRecord}</th>
                  <th className="px-3 py-2 text-start">{m.colValid}</th>
                  <th className="px-3 py-2 text-start">{m.colScore}</th>
                  <th className="px-3 py-2 text-start">{m.colFlags}</th>
                  {selectable && <th className="px-3 py-2">{m.colSelect}</th>}
                </tr>
              </thead>
              <tbody>{g.entries.map(row)}</tbody>
            </table>
          </div>
          <p className="mt-1 text-xs text-slate-500">{m.recordHelp}</p>
        </section>
      ))}
    </div>
  );
}
