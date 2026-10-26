"use client";

import { useMemo, useState } from "react";
import { ApiError, apiPost, type Quotation, type QuotationOptions } from "@/lib/api";
import { isDecimal, lineTotal, sumAmounts } from "@/lib/decimal";
import { currencyLabel, formatAmount, localizeDigits } from "@/lib/format";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { errorText } from "@/components/ui";

const input = "mt-1 w-full rounded border border-slate-300 bg-white px-2 py-1.5";
const cell = "w-full rounded border border-slate-300 bg-white px-2 py-1";

interface LineDraft {
  quantity: string;
  unit: string;
  price: string;
}

/**
 * Manual entry (mode "create") and revisions (mode "revise") share one form. Line totals shown
 * here are an exact-decimal preview; the server validates and recalculates everything on save.
 */
export function QuotationForm({
  mode,
  email,
  options,
  current,
  initialInquiryId,
  onSaved,
  onConflict,
}: {
  mode: "create" | "revise";
  email: string;
  options: QuotationOptions;
  current?: Quotation;
  initialInquiryId?: string;
  onSaved: (q: Quotation) => void;
  onConflict?: () => void;
}) {
  const { t, locale, org } = useI18n();
  const f = t.quotations.form;
  const mRef = useMessagesRef();
  const numberFormat = org?.settings.number_format ?? "locale";
  const latest = current?.revisions[current.revisions.length - 1];

  const [inquiryId, setInquiryId] = useState(
    current?.inquiry_id ??
      (options.inquiries.some((i) => i.id === initialInquiryId) ? (initialInquiryId ?? "") : ""),
  );
  const [supplierId, setSupplierId] = useState(current?.supplier_id ?? "");
  const [reference, setReference] = useState("");
  const [quotedOn, setQuotedOn] = useState(latest?.quoted_on ?? "");
  const [validUntil, setValidUntil] = useState(latest?.valid_until ?? "");
  const [currency, setCurrency] = useState(latest?.currency ?? "");
  const [lead, setLead] = useState(latest?.lead_time_days?.toString() ?? "");
  const [terms, setTerms] = useState(latest?.payment_terms ?? "");
  const [itemized, setItemized] = useState(latest ? latest.lines !== null : true);
  const [total, setTotal] = useState(latest && latest.lines === null ? latest.total_amount : "");
  const [reason, setReason] = useState("");
  const [lines, setLines] = useState<Record<number, LineDraft>>(() =>
    Object.fromEntries(
      (latest?.lines ?? []).map((l) => [
        l.line_number,
        { quantity: l.quantity, unit: l.unit ?? "", price: l.unit_price },
      ]),
    ),
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const inquiry = options.inquiries.find((i) => i.id === inquiryId);
  const rfqLines = useMemo(() => inquiry?.lines ?? [], [inquiry]);
  const num = (n: string) => localizeDigits(n, locale);

  const totals = rfqLines.map((l) => {
    const d = lines[l.line_number];
    return d && d.quantity && d.price ? lineTotal(d.quantity, d.price) : null;
  });
  const preview = totals.some((x) => x !== null)
    ? sumAmounts(totals.filter((x): x is string => x !== null))
    : null;

  function setLine(n: number, patch: Partial<LineDraft>, requestedUnit: string | null) {
    setLines((prev) => ({
      ...prev,
      [n]: { ...({ quantity: "", unit: requestedUnit ?? "", price: "" } as LineDraft), ...prev[n], ...patch },
    }));
  }

  function body(): Record<string, unknown> | string {
    const out: Record<string, unknown> = { currency: currency.trim() };
    if (quotedOn) out.quoted_on = quotedOn;
    if (validUntil) out.valid_until = validUntil;
    if (lead.trim()) out.lead_time_days = Number(lead);
    if (terms.trim()) out.payment_terms = terms.trim();
    if (itemized) {
      const chosen = rfqLines
        .map((l) => ({ l, d: lines[l.line_number] }))
        .filter(({ d }) => d && (d.quantity.trim() || d.price.trim()));
      for (const { d } of chosen) {
        if (!isDecimal(d.quantity) || !isDecimal(d.price)) return "invalid-line";
      }
      out.lines = chosen.map(({ l, d }) => ({
        line_number: l.line_number,
        quantity: d.quantity.trim(),
        unit: d.unit.trim() || null,
        unit_price: d.price.trim(),
      }));
    } else {
      out.lines = [];
      out.total_amount = total.trim();
    }
    return out;
  }

  async function save(e: React.FormEvent) {
    e.preventDefault();
    const content = body();
    if (typeof content === "string") {
      setError(f.linesHint);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const saved =
        mode === "create"
          ? await apiPost<Quotation>(
              "/api/v1/quotations",
              {
                ...content,
                inquiry_id: inquiryId,
                supplier_id: supplierId,
                quotation_reference: reference.trim(),
              },
              email,
            )
          : await apiPost<Quotation>(
              `/api/v1/quotations/${current?.id}/revisions`,
              { ...content, expected_revision: latest?.revision_number, reason: reason.trim() },
              email,
            );
      onSaved(saved);
    } catch (err) {
      if (err instanceof ApiError && err.code === "QUOTATION_CONFLICT" && mode === "revise") {
        onConflict?.();
        setError(f.conflict);
      } else {
        setError(errorText(err, mRef.current));
      }
    } finally {
      setBusy(false);
    }
  }

  const canSubmit =
    !busy &&
    currency.trim().length === 3 &&
    (mode === "revise" ? reason.trim().length > 0 : inquiryId && supplierId && reference.trim()) &&
    (itemized ? rfqLines.length > 0 : total.trim().length > 0);

  return (
    <form onSubmit={(e) => void save(e)} className="space-y-6" data-testid="quotation-form">
      {mode === "revise" && <p className="text-sm text-slate-600">{f.reviseHelp}</p>}
      {error && (
        <p role="alert" data-testid="quotation-error" className="rounded border border-red-200 bg-red-50 p-3 text-sm text-red-900">
          {error}
        </p>
      )}
      {mode === "create" && (
        <div className="grid gap-4 md:grid-cols-2">
          <div className="text-sm">
            <label htmlFor="quotation-request">{f.request}</label>
            <select
              id="quotation-request"
              className={input}
              value={inquiryId}
              onChange={(e) => {
                setInquiryId(e.target.value);
                setLines({});
              }}
              required
            >
              <option value="">{f.chooseRequest}</option>
              {options.inquiries.map((i) => (
                <option key={i.id} value={i.id}>
                  {i.reference}
                  {i.title && i.title !== i.reference ? ` — ${i.title}` : ""}
                </option>
              ))}
            </select>
          </div>
          <div className="text-sm">
            <label htmlFor="quotation-supplier">{f.supplier}</label>
            <select
              id="quotation-supplier"
              className={input}
              value={supplierId}
              onChange={(e) => setSupplierId(e.target.value)}
              required
            >
              <option value="">{f.chooseSupplier}</option>
              {options.suppliers.map((s) => (
                <option key={s.id} value={s.id} disabled={!s.eligible}>
                  {s.name}
                  {!s.eligible ? ` (${f.supplierBlocked})` : ""}
                </option>
              ))}
            </select>
          </div>
          <label className="block text-sm md:col-span-2">
            {f.reference}
            <input className={input} value={reference} maxLength={100} onChange={(e) => setReference(e.target.value)} required />
          </label>
        </div>
      )}

      <div className="grid gap-4 md:grid-cols-4">
        <label className="block text-sm">
          {f.quotedOn}
          <input type="date" className={input} value={quotedOn} onChange={(e) => setQuotedOn(e.target.value)} />
        </label>
        <label className="block text-sm">
          {f.validUntil}
          <input type="date" className={input} value={validUntil} onChange={(e) => setValidUntil(e.target.value)} />
        </label>
        <label className="block text-sm">
          {f.currency}
          <input
            className={input}
            value={currency}
            maxLength={3}
            onChange={(e) => setCurrency(e.target.value.toUpperCase())}
            required
            aria-describedby="currency-hint"
            dir="ltr"
          />
          <span id="currency-hint" className="text-xs text-slate-500">
            {f.currencyHint}
          </span>
        </label>
        <label className="block text-sm">
          {f.leadTime}
          <input type="number" min={0} max={3650} className={input} value={lead} onChange={(e) => setLead(e.target.value)} />
        </label>
        <label className="block text-sm md:col-span-4">
          {f.paymentTerms}
          <input className={input} value={terms} maxLength={500} onChange={(e) => setTerms(e.target.value)} />
        </label>
      </div>

      <fieldset className="space-y-3">
        <legend className="text-lg font-semibold">{f.lines}</legend>
        <div className="flex gap-4 text-sm" role="radiogroup" aria-label={f.lines}>
          <label className="flex items-center gap-1">
            <input type="radio" checked={itemized} onChange={() => setItemized(true)} /> {f.itemized}
          </label>
          <label className="flex items-center gap-1">
            <input type="radio" checked={!itemized} onChange={() => setItemized(false)} /> {f.totalOnly}
          </label>
        </div>
        {itemized ? (
          rfqLines.length === 0 ? (
            <p className="text-sm text-slate-600">{f.chooseRequest}</p>
          ) : (
            <>
              <p className="text-sm text-slate-600">{f.linesHint}</p>
              <div className="overflow-x-auto rounded-lg border border-slate-200 bg-white">
                <table className="w-full text-sm" data-testid="quotation-lines">
                  <thead className="bg-slate-50 text-xs uppercase text-slate-600">
                    <tr>
                      <th className="px-3 py-2 text-start">{f.colLine}</th>
                      <th className="px-3 py-2 text-start">{f.colItem}</th>
                      <th className="px-3 py-2 text-start">{f.colRequested}</th>
                      <th className="px-3 py-2 text-start">{f.colQuantity}</th>
                      <th className="px-3 py-2 text-start">{f.colUnit}</th>
                      <th className="px-3 py-2 text-start">{f.colPrice}</th>
                      <th className="px-3 py-2 text-end">{f.colLineTotal}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rfqLines.map((l, i) => {
                      const d = lines[l.line_number] ?? { quantity: "", unit: l.unit ?? "", price: "" };
                      const amountId = `line-${l.line_number}`;
                      return (
                        <tr key={l.line_number} className="border-t border-slate-100">
                          <td className="px-3 py-2">{num(String(l.line_number))}</td>
                          <td className="px-3 py-2">{l.description}</td>
                          <td className="px-3 py-2 whitespace-nowrap">
                            {formatAmount(l.quantity, locale, numberFormat)} {l.unit ?? ""}
                          </td>
                          <td className="px-3 py-2">
                            <input
                              aria-label={`${f.colQuantity} ${l.line_number}`}
                              className={cell}
                              inputMode="decimal"
                              dir="ltr"
                              value={d.quantity}
                              onChange={(e) => setLine(l.line_number, { quantity: e.target.value }, l.unit)}
                            />
                          </td>
                          <td className="px-3 py-2">
                            <input
                              aria-label={`${f.colUnit} ${l.line_number}`}
                              className={cell}
                              dir="ltr"
                              maxLength={32}
                              value={d.unit}
                              onChange={(e) => setLine(l.line_number, { unit: e.target.value }, l.unit)}
                            />
                          </td>
                          <td className="px-3 py-2">
                            <input
                              aria-label={`${f.colPrice} ${l.line_number}`}
                              className={cell}
                              inputMode="decimal"
                              dir="ltr"
                              value={d.price}
                              onChange={(e) => setLine(l.line_number, { price: e.target.value }, l.unit)}
                            />
                          </td>
                          <td className="px-3 py-2 text-end" id={amountId} data-testid={amountId}>
                            {totals[i] === null ? "—" : formatAmount(totals[i] as string, locale, numberFormat)}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
              <p className="text-sm font-medium" data-testid="quotation-preview-total">
                {f.computedTotal}: {preview === null ? "—" : formatAmount(preview, locale, numberFormat)}{" "}
                {currency.length === 3 ? currencyLabel(currency, t) : ""}
              </p>
            </>
          )
        ) : (
          <label className="block max-w-xs text-sm">
            {f.total}
            <input
              className={input}
              inputMode="decimal"
              dir="ltr"
              value={total}
              onChange={(e) => setTotal(e.target.value)}
              aria-label={f.total}
            />
          </label>
        )}
      </fieldset>

      {mode === "revise" && (
        <label className="block text-sm">
          {f.reason}
          <input className={input} value={reason} maxLength={1000} onChange={(e) => setReason(e.target.value)} required />
        </label>
      )}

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
