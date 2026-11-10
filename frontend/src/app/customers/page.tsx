"use client";

import { useCallback, useEffect, useState } from "react";
import {
  apiGet,
  apiPost,
  apiPut,
  type Customer,
  type CustomerCreateInput,
  type CustomerFields,
  type CustomerPage,
} from "@/lib/api";
import { formatDate, localizeDigits } from "@/lib/format";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { useUser } from "@/lib/user";
import { Alert, errorText } from "@/components/ui";

const PAGE = 25;
const input = "mt-1 w-full rounded border border-slate-300 bg-white px-2 py-1.5";

interface Draft {
  name: string;
  contact_name: string;
  email: string;
  phone: string;
  country_code: string;
  currency: string;
  notes: string;
}

const EMPTY: Draft = {
  name: "",
  contact_name: "",
  email: "",
  phone: "",
  country_code: "",
  currency: "",
  notes: "",
};

const clean = (value: string): string | null => value.trim() || null;

/** The name is fixed at creation; every other attribute can be corrected later. */
function fields(draft: Draft): CustomerFields {
  return {
    contact_name: clean(draft.contact_name),
    email: clean(draft.email),
    phone: clean(draft.phone),
    country_code: clean(draft.country_code)?.toUpperCase() ?? null,
    currency: clean(draft.currency)?.toUpperCase() ?? null,
    notes: clean(draft.notes),
  };
}

function CustomerForm({
  initial,
  nameEditable,
  submitLabel,
  onSubmit,
  onCancel,
}: {
  initial: Draft;
  nameEditable: boolean;
  submitLabel: string;
  onSubmit: (draft: Draft) => Promise<void>;
  onCancel: () => void;
}) {
  const { t } = useI18n();
  const m = t.customers;
  const [draft, setDraft] = useState<Draft>(initial);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const set = (patch: Partial<Draft>) => setDraft((prev) => ({ ...prev, ...patch }));

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await onSubmit(draft);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form
      onSubmit={(e) => void submit(e)}
      className="space-y-4 rounded-lg border border-slate-200 bg-white p-4"
      data-testid="customer-form"
    >
      {error && (
        <p role="alert" className="rounded border border-red-200 bg-red-50 p-3 text-sm text-red-900">
          {error}
        </p>
      )}
      <div className="grid gap-4 md:grid-cols-3">
        <label className="block text-sm">
          {m.name}
          <input
            className={input}
            value={draft.name}
            maxLength={300}
            required={nameEditable}
            disabled={!nameEditable}
            onChange={(e) => set({ name: e.target.value })}
          />
          {!nameEditable && <span className="text-xs text-slate-500">{m.nameFixed}</span>}
        </label>
        <label className="block text-sm">
          {m.contactName}
          <input
            className={input}
            value={draft.contact_name}
            maxLength={200}
            onChange={(e) => set({ contact_name: e.target.value })}
          />
        </label>
        <label className="block text-sm">
          {m.email}
          <input
            className={input}
            type="email"
            dir="ltr"
            value={draft.email}
            maxLength={320}
            onChange={(e) => set({ email: e.target.value })}
          />
        </label>
        <label className="block text-sm">
          {m.phone}
          <input
            className={input}
            dir="ltr"
            value={draft.phone}
            maxLength={64}
            onChange={(e) => set({ phone: e.target.value })}
          />
        </label>
        <label className="block text-sm">
          {m.country}
          <input
            className={input}
            dir="ltr"
            value={draft.country_code}
            maxLength={2}
            onChange={(e) => set({ country_code: e.target.value.toUpperCase() })}
          />
        </label>
        <label className="block text-sm">
          {m.currency}
          <input
            className={input}
            dir="ltr"
            value={draft.currency}
            maxLength={3}
            onChange={(e) => set({ currency: e.target.value.toUpperCase() })}
          />
        </label>
        <label className="block text-sm md:col-span-3">
          {m.notes}
          <textarea
            className={input}
            rows={2}
            maxLength={4000}
            value={draft.notes}
            onChange={(e) => set({ notes: e.target.value })}
          />
        </label>
      </div>
      <div className="flex items-center gap-3">
        <button
          type="submit"
          disabled={busy || (nameEditable && !draft.name.trim())}
          className="rounded bg-blue-700 px-4 py-2 text-sm font-medium text-white hover:bg-blue-800 disabled:opacity-50"
        >
          {busy ? m.saving : submitLabel}
        </button>
        <button type="button" onClick={onCancel} className="text-sm underline">
          {m.cancel}
        </button>
      </div>
    </form>
  );
}
export default function CustomersPage() {
  const { current, permissions } = useUser();
  const email = current?.email;
  const { t, locale, org } = useI18n();
  const m = t.customers;
  const mRef = useMessagesRef();
  const [page, setPage] = useState<CustomerPage | null>(null);
  const [term, setTerm] = useState("");
  const [q, setQ] = useState("");
  const [offset, setOffset] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [editing, setEditing] = useState<{ id: string; draft: Draft } | null>(null);
  const canManage = permissions.includes("customer.manage");
  const num = (n: number) => localizeDigits(String(n), locale);
  const dateOptions = {
    format: org?.settings.date_format ?? "locale",
    locale,
    timeZone: org?.settings.time_zone ?? "UTC",
  } as const;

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
    apiGet<CustomerPage>(`/api/v1/customers?${params.toString()}`, email)
      .then(setPage)
      .catch((e: unknown) => setError(errorText(e, mRef.current)));
  }, [email, q, offset, mRef]);
  useEffect(load, [load]);

  async function create(draft: Draft) {
    if (!email) return;
    const body: CustomerCreateInput = { name: draft.name.trim(), ...fields(draft) };
    await apiPost<Customer>("/api/v1/customers", body, email);
    setCreating(false);
    setNotice(m.created);
    load();
  }

  async function beginEdit(id: string) {
    if (!email) return;
    setError(null);
    try {
      const customer = await apiGet<Customer>(`/api/v1/customers/${id}`, email);
      setEditing({
        id,
        draft: {
          name: customer.name,
          contact_name: customer.contact_name ?? "",
          email: customer.email ?? "",
          phone: customer.phone ?? "",
          country_code: customer.country_code ?? "",
          currency: customer.currency ?? "",
          notes: customer.notes ?? "",
        },
      });
    } catch (e) {
      setError(errorText(e, mRef.current));
    }
  }

  async function update(id: string, draft: Draft) {
    if (!email) return;
    await apiPut<Customer>(`/api/v1/customers/${id}`, fields(draft), email);
    setEditing(null);
    setNotice(m.updated);
    load();
  }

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
        {canManage && !creating && (
          <button
            type="button"
            onClick={() => {
              setEditing(null);
              setCreating(true);
            }}
            className="rounded bg-blue-700 px-4 py-2 text-sm font-medium text-white hover:bg-blue-800"
          >
            {m.newCustomer}
          </button>
        )}
      </div>
      {notice && (
        <p role="status" className="rounded border border-green-200 bg-green-50 p-3 text-sm text-green-900">
          {notice}
        </p>
      )}
      {error && page && (
        <p role="alert" className="rounded border border-red-200 bg-red-50 p-3 text-sm text-red-900">
          {error}
        </p>
      )}
      {creating && (
        <section aria-label={m.newTitle} className="space-y-2">
          <h2 className="text-lg font-semibold">{m.newTitle}</h2>
          <CustomerForm
            initial={EMPTY}
            nameEditable
            submitLabel={m.save}
            onSubmit={create}
            onCancel={() => setCreating(false)}
          />
        </section>
      )}
      {!page ? (
        <p role="status">{m.loading}</p>
      ) : page.items.length === 0 ? (
        <p className="text-sm text-slate-600">{m.listEmpty}</p>
      ) : (
        <>
          <div className="overflow-x-auto rounded-lg border border-slate-200 bg-white">
            <table className="w-full text-sm" data-testid="customer-list">
              <thead className="bg-slate-50 text-xs uppercase text-slate-600">
                <tr>
                  <th className="px-3 py-2 text-start">{m.colName}</th>
                  <th className="px-3 py-2 text-start">{m.colContact}</th>
                  <th className="px-3 py-2 text-start">{m.colEmail}</th>
                  <th className="px-3 py-2 text-start">{m.colCountry}</th>
                  <th className="px-3 py-2 text-start">{m.colCurrency}</th>
                  <th className="px-3 py-2 text-start">{m.colCreated}</th>
                  <th className="px-3 py-2" />
                </tr>
              </thead>
              <tbody>
                {page.items.map((c) => (
                  <tr key={c.id} className="border-t border-slate-100" data-testid={`customer-${c.name}`}>
                    <td className="px-3 py-2 font-medium">{c.name}</td>
                    <td className="px-3 py-2">{c.contact_name ?? "—"}</td>
                    <td className="px-3 py-2" dir="ltr">
                      {c.email ?? "—"}
                    </td>
                    <td className="px-3 py-2" dir="ltr">
                      {c.country_code ?? "—"}
                    </td>
                    <td className="px-3 py-2" dir="ltr">
                      {c.currency ?? "—"}
                    </td>
                    <td className="px-3 py-2">{formatDate(c.created_at, dateOptions)}</td>
                    <td className="px-3 py-2 text-end">
                      {canManage && (
                        <button
                          type="button"
                          onClick={() => void beginEdit(c.id)}
                          className="text-blue-700 underline"
                        >
                          {m.edit}
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="flex items-center gap-3 text-sm text-slate-600">
            <span data-testid="customer-total">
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
      {editing && (
        <section aria-label={m.editTitle} className="space-y-2">
          <h2 className="text-lg font-semibold">
            {m.editTitle}: {editing.draft.name}
          </h2>
          <CustomerForm
            key={editing.id}
            initial={editing.draft}
            nameEditable={false}
            submitLabel={m.save}
            onSubmit={(draft) => update(editing.id, draft)}
            onCancel={() => setEditing(null)}
          />
        </section>
      )}
    </div>
  );
}

