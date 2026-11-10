"use client";

import { useRef, useState } from "react";
import { apiPost, type CustomerQuote, type CustomerQuoteRevisionInput } from "@/lib/api";
import { isDecimal, lineTotal, sumAmounts } from "@/lib/decimal";
import { currencyLabel, formatAmount, localizeDigits } from "@/lib/format";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { errorText } from "@/components/ui";

const input = "mt-1 w-full rounded border border-slate-300 bg-white px-2 py-1.5";
const cell = "w-full rounded border border-slate-300 bg-white px-2 py-1";

interface LineDraft {
  key: string;
  description: string;
  quantity: string;
  unit: string;
  price: string;
}

const blankFields = { description: "", quantity: "", unit: "", price: "" };

/**
 * Creates a quotation for a sales request (mode "create") or adds an immutable revision to an
 * existing one (mode "revise"). Totals shown here are an exact-decimal preview; the server
 * recalculates every figure from the lines and is authoritative.
 */
export function CustomerQuoteForm({
  mode,
  email,
  requestId,
  current,
  defaultCurrency,
  onSaved,
}: {
  mode: "create" | "revise";
  email: string;
  requestId?: string;
  current?: CustomerQuote;
  defaultCurrency?: string | null;
  onSaved: (quote: CustomerQuote) => void;
}) {
  const { t, locale, org } = useI18n();
  const f = t.customerQuotes.form;
  const mRef = useMessagesRef();
  const numberFormat = org?.settings.number_format ?? "locale";
  const latest = current?.revisions[current.revisions.length - 1];
  const num = (n: string | number) => localizeDigits(String(n), locale);
  const seq = useRef(0);
  const nextLine = (): LineDraft => ({ key: `line-${seq.current++}`, ...blankFields });

  const [currency, setCurrency] = useState(
    (latest?.currency ?? defaultCurrency ?? "").toUpperCase(),
  );
  const [validUntil, setValidUntil] = useState(latest?.valid_until ?? "");
  const [quotedOn, setQuotedOn] = useState(latest?.quoted_on ?? "");
  const [terms, setTerms] = useState(latest?.terms ?? "");
  const [notes, setNotes] = useState(latest?.notes ?? "");
  const [lines, setLines] = useState<LineDraft[]>(() =>
    latest && latest.lines.length > 0
      ? latest.lines.map((l) => ({
          key: `line-${seq.current++}`,
          description: l.description,
          quantity: l.quantity,
          unit: l.unit ?? "",
          price: l.unit_price,
        }))
      : [nextLine()],
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  function patchLine(key: string, patch: Partial<LineDraft>) {
    setLines((prev) => prev.map((l) => (l.key === key ? { ...l, ...patch } : l)));
  }

  const complete = (l: LineDraft) =>
    l.description.trim().length > 0 &&
    l.unit.trim().length > 0 &&
    isDecimal(l.quantity) &&
    Number(l.quantity) > 0 &&
    isDecimal(l.price);

  const amounts = lines.map((l) => (complete(l) ? lineTotal(l.quantity, l.price) : null));
  const preview = amounts.some((a) => a !== null)
    ? sumAmounts(amounts.filter((a): a is string => a !== null))
    : null;
  const filled = lines.filter(
    (l) => l.description.trim() || l.quantity.trim() || l.unit.trim() || l.price.trim(),
  );
  const canSubmit =
    !busy &&
    currency.trim().length === 3 &&
    validUntil.length > 0 &&
    filled.length > 0 &&
    filled.every(complete);

  function revision(): CustomerQuoteRevisionInput | null {
    if (filled.length === 0 || !filled.every(complete)) return null;
    const body: CustomerQuoteRevisionInput = {
      currency: currency.trim().toUpperCase(),
      valid_until: validUntil,
      lines: filled.map((l) => ({
        description: l.description.trim(),
        quantity: l.quantity.trim(),
        unit: l.unit.trim(),
        unit_price: l.price.trim(),
      })),
    };
    if (quotedOn) body.quoted_on = quotedOn;
    if (terms.trim()) body.terms = terms.trim();
    if (notes.trim()) body.notes = notes.trim();
    return body;
  }
  async function save(e: React.FormEvent) {
    e.preventDefault();
    const body = revision();
    if (!body) {
      setError(f.invalidLine);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const saved =
        mode === "create"
          ? await apiPost<CustomerQuote>(
              "/api/v1/customer-quotes",
              { sales_request_id: requestId, first_revision: body },
              email,
            )
          : await apiPost<CustomerQuote>(
              `/api/v1/customer-quotes/${current?.id}/revisions`,
              body,
              email,
            );
      onSaved(saved);
    } catch (err) {
      setError(errorText(err, mRef.current));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={(e) => void save(e)} className="space-y-5" data-testid="customer-quote-form">
      {mode === "revise" && <p className="text-sm text-slate-600">{f.reviseHelp}</p>}
      {error && (
        <p
          role="alert"
          data-testid="customer-quote-form-error"
          className="rounded border border-red-200 bg-red-50 p-3 text-sm text-red-900"
        >
          {error}
        </p>
      )}
      <div className="grid gap-4 md:grid-cols-4">
        <label className="block text-sm">
          {f.currency}
          <input
            className={input}
            value={currency}
            maxLength={3}
            onChange={(e) => setCurrency(e.target.value.toUpperCase())}
            aria-describedby="quote-currency-hint"
            dir="ltr"
            required
          />
          <span id="quote-currency-hint" className="text-xs text-slate-500">
            {f.currencyHint}
          </span>
        </label>
        <label className="block text-sm">
          {f.validUntil}
          <input
            type="date"
            className={input}
            value={validUntil}
            onChange={(e) => setValidUntil(e.target.value)}
            required
          />
        </label>
        <label className="block text-sm">
          {f.quotedOn}
          <input
            type="date"
            className={input}
            value={quotedOn}
            onChange={(e) => setQuotedOn(e.target.value)}
          />
        </label>
      </div>
      <div className="grid gap-4 md:grid-cols-2">
        <label className="block text-sm">
          {f.terms}
          <textarea
            className={input}
            rows={2}
            maxLength={4000}
            value={terms}
            onChange={(e) => setTerms(e.target.value)}
          />
        </label>
        <label className="block text-sm">
          {f.notes}
          <textarea
            className={input}
            rows={2}
            maxLength={4000}
            value={notes}
            onChange={(e) => setNotes(e.target.value)}
          />
        </label>
      </div>
      <fieldset className="space-y-3">
        <legend className="text-lg font-semibold">{f.lines}</legend>
        <p className="text-sm text-slate-600">{f.linesHint}</p>
        <div className="overflow-x-auto rounded-lg border border-slate-200 bg-white">
          <table className="w-full text-sm" data-testid="customer-quote-lines">
            <thead className="bg-slate-50 text-xs uppercase text-slate-600">
              <tr>
                <th className="px-3 py-2 text-start">{f.colLine}</th>
                <th className="px-3 py-2 text-start">{f.colDescription}</th>
                <th className="px-3 py-2 text-start">{f.colQuantity}</th>
                <th className="px-3 py-2 text-start">{f.colUnit}</th>
                <th className="px-3 py-2 text-start">{f.colUnitPrice}</th>
                <th className="px-3 py-2 text-start">{f.colLineTotal}</th>
                <th className="px-3 py-2" />
              </tr>
            </thead>
            <tbody>
              {lines.map((line, i) => (
                <tr key={line.key} className="border-t border-slate-100 align-top">
                  <td className="px-3 py-2">{num(i + 1)}</td>
                  <td className="px-3 py-2">
                    <input
                      aria-label={`${f.colDescription} ${i + 1}`}
                      className={cell}
                      maxLength={2000}
                      value={line.description}
                      onChange={(e) => patchLine(line.key, { description: e.target.value })}
                    />
                  </td>
                  <td className="px-3 py-2">
                    <input
                      aria-label={`${f.colQuantity} ${i + 1}`}
                      className={cell}
                      inputMode="decimal"
                      dir="ltr"
                      value={line.quantity}
                      onChange={(e) => patchLine(line.key, { quantity: e.target.value })}
                    />
                  </td>
                  <td className="px-3 py-2">
                    <input
                      aria-label={`${f.colUnit} ${i + 1}`}
                      className={cell}
                      maxLength={32}
                      dir="ltr"
                      value={line.unit}
                      onChange={(e) => patchLine(line.key, { unit: e.target.value })}
                    />
                  </td>
                  <td className="px-3 py-2">
                    <input
                      aria-label={`${f.colUnitPrice} ${i + 1}`}
                      className={cell}
                      inputMode="decimal"
                      dir="ltr"
                      value={line.price}
                      onChange={(e) => patchLine(line.key, { price: e.target.value })}
                    />
                  </td>
                  <td className="px-3 py-2 text-end whitespace-nowrap" data-testid={`quote-line-total-${i + 1}`}>
                    {amounts[i] === null ? "—" : formatAmount(amounts[i] as string, locale, numberFormat)}
                  </td>
                  <td className="px-3 py-2 text-end">
                    <button
                      type="button"
                      disabled={lines.length === 1}
                      onClick={() => setLines((prev) => prev.filter((l) => l.key !== line.key))}
                      className="text-xs text-red-700 underline disabled:opacity-40"
                      aria-label={`${f.removeLine} ${i + 1}`}
                    >
                      {f.removeLine}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <button
            type="button"
            onClick={() => setLines((prev) => [...prev, nextLine()])}
            className="rounded border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-50"
          >
            {f.addLine}
          </button>
          <p className="text-sm font-medium" data-testid="customer-quote-preview-total">
            {f.computedTotal}: {preview === null ? "—" : formatAmount(preview, locale, numberFormat)}{" "}
            {currency.trim().length === 3 ? currencyLabel(currency, t) : ""}
          </p>
        </div>
      </fieldset>

      <button
        type="submit"
        disabled={!canSubmit}
        className="rounded bg-blue-700 px-4 py-2 text-sm font-medium text-white hover:bg-blue-800 disabled:opacity-50"
      >
        {busy ? f.saving : mode === "create" ? f.save : f.saveRevision}
      </button>
    </form>
  );
}

