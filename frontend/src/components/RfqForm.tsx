"use client";

import { useState } from "react";
import { ApiError, apiPost, apiPut, type Rfq } from "@/lib/api";
import { isDecimal } from "@/lib/decimal";
import { localizeDigits } from "@/lib/format";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { errorText } from "@/components/ui";

const input = "mt-1 w-full rounded border border-slate-300 bg-white px-2 py-1.5";

interface ItemDraft {
  description: string;
  specification: string;
  quantity: string;
  unit: string;
  needed_by: string;
}

const EMPTY: ItemDraft = { description: "", specification: "", quantity: "", unit: "", needed_by: "" };

/** More than six decimals is refused by the server; refuse it here too (never round). */
function validQuantity(value: string): boolean {
  const v = value.trim();
  if (!isDecimal(v)) return false;
  const [, frac = ""] = v.split(".");
  return frac.length <= 6 && Number(v) > 0;
}

/** Creates a draft (mode "create") or edits one (mode "edit"). Saving is always a draft save;
 *  submission is a separate, explicit action on the detail page. */
export function RfqForm({
  mode,
  email,
  current,
  onSaved,
  onConflict,
}: {
  mode: "create" | "edit";
  email: string;
  current?: Rfq;
  onSaved: (rfq: Rfq) => void;
  onConflict?: () => void;
}) {
  const { t, locale } = useI18n();
  const f = t.rfqs.form;
  const mRef = useMessagesRef();
  const [reference, setReference] = useState("");
  const [title, setTitle] = useState(current?.title ?? "");
  const [description, setDescription] = useState(current?.description ?? "");
  const [items, setItems] = useState<ItemDraft[]>(
    current && current.lines.length > 0
      ? current.lines.map((l) => ({
          description: l.description,
          specification: l.specification ?? "",
          quantity: l.quantity.replace(/(\.\d*?)0+$/, "$1").replace(/\.$/, ""),
          unit: l.unit ?? "",
          needed_by: l.needed_by ?? "",
        }))
      : [{ ...EMPTY }],
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  function patch(index: number, change: Partial<ItemDraft>) {
    setItems((prev) => prev.map((it, i) => (i === index ? { ...it, ...change } : it)));
  }

  async function save(e: React.FormEvent) {
    e.preventDefault();
    const filled = items.filter((it) => Object.values(it).some((v) => v.trim()));
    for (const it of filled) {
      if (!it.description.trim() || !it.unit.trim()) return setError(f.itemRequired);
      if (!validQuantity(it.quantity)) return setError(f.invalidQuantity);
    }
    const body = {
      title: title.trim(),
      description: description.trim() || null,
      lines: filled.map((it) => ({
        description: it.description.trim(),
        specification: it.specification.trim() || null,
        quantity: it.quantity.trim(),
        unit: it.unit.trim(),
        needed_by: it.needed_by || null,
      })),
    };
    setBusy(true);
    setError(null);
    try {
      const saved =
        mode === "create"
          ? await apiPost<Rfq>("/api/v1/rfqs", { ...body, reference: reference.trim() || undefined }, email)
          : await apiPut<Rfq>(`/api/v1/rfqs/${current?.id}`, { ...body, expected_version: current?.version }, email);
      onSaved(saved);
    } catch (err) {
      if (err instanceof ApiError && err.code === "RFQ_CONFLICT" && mode === "edit") {
        onConflict?.();
        setError(f.conflict);
      } else {
        setError(errorText(err, mRef.current));
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={(e) => void save(e)} className="space-y-6" data-testid="rfq-form">
      {error && (
        <p role="alert" data-testid="rfq-error" className="rounded border border-red-200 bg-red-50 p-3 text-sm text-red-900">
          {error}
        </p>
      )}
      <div className="grid gap-4 md:grid-cols-2">
        <label className="block text-sm md:col-span-2">
          {f.title}
          <input className={input} value={title} maxLength={300} onChange={(e) => setTitle(e.target.value)} required />
        </label>
        {mode === "create" && (
          <label className="block text-sm">
            {f.reference}
            <input className={input} value={reference} maxLength={100} dir="ltr" onChange={(e) => setReference(e.target.value)} />
            <span className="text-xs text-slate-500">{f.referenceHint}</span>
          </label>
        )}
        <label className="block text-sm md:col-span-2">
          {f.description}
          <textarea className={input} rows={3} maxLength={4000} value={description} onChange={(e) => setDescription(e.target.value)} />
        </label>
      </div>

      <fieldset className="space-y-3">
        <legend className="text-lg font-semibold">{f.items}</legend>
        <p className="text-sm text-slate-600">{f.itemsHint}</p>
        {items.map((it, i) => (
          <div key={i} className="rounded-lg border border-slate-200 bg-white p-3" data-testid={`rfq-item-${i + 1}`}>
            <div className="mb-2 flex items-center justify-between text-sm font-medium">
              <span>#{localizeDigits(String(i + 1), locale)}</span>
              {items.length > 1 && (
                <button
                  type="button"
                  className="text-red-700 underline"
                  onClick={() => setItems((prev) => prev.filter((_, j) => j !== i))}
                >
                  {f.removeItem}
                </button>
              )}
            </div>
            <div className="grid gap-3 md:grid-cols-4">
              <label className="block text-sm md:col-span-4">
                {f.itemDescription}
                <input
                  aria-label={`${f.itemDescription} ${i + 1}`}
                  className={input}
                  maxLength={2000}
                  value={it.description}
                  onChange={(e) => patch(i, { description: e.target.value })}
                />
              </label>
              <label className="block text-sm md:col-span-4">
                {f.specification}
                <textarea
                  aria-label={`${f.specification} ${i + 1}`}
                  className={input}
                  rows={2}
                  maxLength={4000}
                  value={it.specification}
                  onChange={(e) => patch(i, { specification: e.target.value })}
                />
              </label>
              <label className="block text-sm">
                {f.quantity}
                <input
                  aria-label={`${f.quantity} ${i + 1}`}
                  className={input}
                  inputMode="decimal"
                  dir="ltr"
                  value={it.quantity}
                  onChange={(e) => patch(i, { quantity: e.target.value })}
                />
              </label>
              <label className="block text-sm">
                {f.unit}
                <input
                  aria-label={`${f.unit} ${i + 1}`}
                  className={input}
                  maxLength={32}
                  dir="ltr"
                  value={it.unit}
                  onChange={(e) => patch(i, { unit: e.target.value })}
                />
              </label>
              <label className="block text-sm">
                {f.neededBy}
                <input
                  aria-label={`${f.neededBy} ${i + 1}`}
                  type="date"
                  className={input}
                  value={it.needed_by}
                  onChange={(e) => patch(i, { needed_by: e.target.value })}
                />
              </label>
            </div>
          </div>
        ))}
        <button
          type="button"
          onClick={() => setItems((prev) => [...prev, { ...EMPTY }])}
          className="rounded border border-blue-700 px-3 py-1.5 text-sm text-blue-800"
        >
          {f.addItem}
        </button>
      </fieldset>

      <button
        type="submit"
        disabled={busy || !title.trim()}
        className="rounded bg-blue-700 px-4 py-2 text-sm font-medium text-white hover:bg-blue-800 disabled:opacity-50"
      >
        {busy ? f.saving : f.saveDraft}
      </button>
    </form>
  );
}
