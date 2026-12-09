"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import {
  apiGet,
  apiPost,
  type CustomerListItem,
  type CustomerPage,
  type SalesRequest,
  type SalesRequestPage,
  type SalesRequestStatus,
} from "@/lib/api";
import { formatDate, localizeDigits } from "@/lib/format";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { useUser } from "@/lib/user";
import { Alert, errorText } from "@/components/ui";
import { SalesRequestStatusBadge } from "@/components/SalesStatusBadge";

const PAGE = 25;
const STATUSES: SalesRequestStatus[] = [
  "draft",
  "open",
  "sent",
  "accepted",
  "rejected",
  "closed",
  "cancelled",
];
const input = "mt-1 w-full rounded border border-slate-300 bg-white px-2 py-1.5";

function NewRequestForm({
  email,
  customers,
  onSaved,
  onCancel,
}: {
  email: string;
  customers: CustomerListItem[];
  onSaved: (request: SalesRequest) => void;
  onCancel: () => void;
}) {
  const { t } = useI18n();
  const f = t.salesRequests.form;
  const mRef = useMessagesRef();
  const [customerId, setCustomerId] = useState("");
  const [reference, setReference] = useState("");
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [currency, setCurrency] = useState("");
  const [isPrivate, setIsPrivate] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const saved = await apiPost<SalesRequest>(
        "/api/v1/sales-requests",
        {
          customer_id: customerId,
          reference: reference.trim() || undefined,
          title: title.trim() || undefined,
          description: description.trim() || undefined,
          currency: currency.trim() ? currency.trim().toUpperCase() : undefined,
          is_private: isPrivate,
        },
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
    <form
      onSubmit={(e) => void submit(e)}
      className="space-y-4 rounded-lg border border-slate-200 bg-white p-4"
      data-testid="sales-request-form"
    >
      {error && (
        <p role="alert" className="rounded border border-red-200 bg-red-50 p-3 text-sm text-red-900">
          {error}
        </p>
      )}
      <div className="grid gap-4 md:grid-cols-2">
        <label className="block text-sm">
          {f.customer}
          <select
            className={input}
            value={customerId}
            onChange={(e) => setCustomerId(e.target.value)}
            required
          >
            <option value="">{f.chooseCustomer}</option>
            {customers.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name}
              </option>
            ))}
          </select>
          {customers.length === 0 && <span className="text-xs text-slate-500">{f.noCustomers}</span>}
        </label>
        <label className="block text-sm">
          {f.reference}
          <input
            className={input}
            value={reference}
            maxLength={100}
            onChange={(e) => setReference(e.target.value)}
          />
          <span className="text-xs text-slate-500">{f.referenceHint}</span>
        </label>
        <label className="block text-sm md:col-span-2">
          {f.titleLabel}
          <input className={input} value={title} maxLength={300} onChange={(e) => setTitle(e.target.value)} />
        </label>
        <label className="block text-sm md:col-span-2">
          {f.description}
          <textarea
            className={input}
            rows={3}
            maxLength={4000}
            value={description}
            onChange={(e) => setDescription(e.target.value)}
          />
        </label>
        <label className="block text-sm">
          {f.currency}
          <input
            className={input}
            value={currency}
            maxLength={3}
            dir="ltr"
            onChange={(e) => setCurrency(e.target.value.toUpperCase())}
          />
          <span className="text-xs text-slate-500">{f.currencyHint}</span>
        </label>
        <label className="flex items-start gap-2 text-sm">
          <input
            type="checkbox"
            className="mt-1"
            checked={isPrivate}
            onChange={(e) => setIsPrivate(e.target.checked)}
          />
          <span>
            {f.privateLabel}
            <span className="mt-0.5 block text-xs text-slate-500">{f.privateHint}</span>
          </span>
        </label>
      </div>
      <div className="flex items-center gap-3">
        <button
          type="submit"
          disabled={busy || !customerId || (currency.trim() !== "" && currency.trim().length !== 3)}
          className="rounded bg-blue-700 px-4 py-2 text-sm font-medium text-white hover:bg-blue-800 disabled:opacity-50"
        >
          {busy ? f.saving : f.save}
        </button>
        <button type="button" onClick={onCancel} className="text-sm underline">
          {f.cancel}
        </button>
      </div>
    </form>
  );
}
export default function SalesRequestsPage() {
  const router = useRouter();
  const { current, permissions } = useUser();
  const email = current?.email;
  const { t, locale, org } = useI18n();
  const m = t.salesRequests;
  const mRef = useMessagesRef();
  const [page, setPage] = useState<SalesRequestPage | null>(null);
  const [term, setTerm] = useState("");
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("");
  const [offset, setOffset] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [customers, setCustomers] = useState<CustomerListItem[]>([]);
  const canManage = permissions.includes("customer_quote.manage");
  const canReadCustomers = permissions.includes("customer.read");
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
    if (status) params.set("status", status);
    apiGet<SalesRequestPage>(`/api/v1/sales-requests?${params.toString()}`, email)
      .then(setPage)
      .catch((e: unknown) => setError(errorText(e, mRef.current)));
  }, [email, q, status, offset, mRef]);
  useEffect(load, [load]);

  // The customer list is only needed to open a new request, so it is fetched on demand.
  useEffect(() => {
    if (!email || !creating || !canReadCustomers) return;
    let cancelled = false;
    apiGet<CustomerPage>("/api/v1/customers?limit=100&offset=0", email)
      .then((result) => {
        if (!cancelled) setCustomers(result.items);
      })
      .catch((e: unknown) => {
        if (!cancelled) setError(errorText(e, mRef.current));
      });
    return () => {
      cancelled = true;
    };
  }, [email, creating, canReadCustomers, mRef]);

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
        {canManage && !creating && (
          <button
            type="button"
            onClick={() => setCreating(true)}
            className="rounded bg-blue-700 px-4 py-2 text-sm font-medium text-white hover:bg-blue-800"
          >
            {m.newRequest}
          </button>
        )}
      </div>
      {error && page && (
        <p role="alert" className="rounded border border-red-200 bg-red-50 p-3 text-sm text-red-900">
          {error}
        </p>
      )}
      {creating && email && (
        <section aria-label={m.form.title} className="space-y-2">
          <h2 className="text-lg font-semibold">{m.form.title}</h2>
          {!canReadCustomers && <p className="text-sm text-slate-600">{m.form.needCustomers}</p>}
          <NewRequestForm
            email={email}
            customers={customers}
            onSaved={(saved) => router.push(`/sales/requests/${saved.id}`)}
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
            <table className="w-full text-sm" data-testid="sales-request-list">
              <thead className="bg-slate-50 text-xs uppercase text-slate-600">
                <tr>
                  <th className="px-3 py-2 text-start">{m.colReference}</th>
                  <th className="px-3 py-2 text-start">{m.colTitle}</th>
                  <th className="px-3 py-2 text-start">{m.colCustomer}</th>
                  <th className="px-3 py-2 text-start">{m.colStatus}</th>
                  <th className="px-3 py-2 text-start">{m.colOrigin}</th>
                  <th className="px-3 py-2 text-start">{m.colUpdated}</th>
                  <th className="px-3 py-2" />
                </tr>
              </thead>
              <tbody>
                {page.items.map((r) => (
                  <tr key={r.id} className="border-t border-slate-100" data-testid={`sales-request-${r.reference}`}>
                    <td className="px-3 py-2 font-medium" dir="ltr">
                      {r.reference}
                      {r.is_private && (
                        <span
                          data-testid={`sales-request-private-${r.reference}`}
                          className="ms-2 rounded border border-amber-300 bg-amber-50 px-1.5 py-0.5 text-xs font-normal text-amber-900"
                        >
                          {m.detail.privateLabel}
                        </span>
                      )}
                    </td>
                    <td className="px-3 py-2">{r.title ?? "—"}</td>
                    <td className="px-3 py-2">{r.customer_name}</td>
                    <td className="px-3 py-2">
                      <SalesRequestStatusBadge status={r.status} />
                    </td>
                    <td className="px-3 py-2">{m.origin[r.origin] ?? r.origin}</td>
                    <td className="px-3 py-2">{formatDate(r.updated_at, { ...dateOptions, withTime: true })}</td>
                    <td className="px-3 py-2 text-end">
                      <Link className="text-blue-700 underline" href={`/sales/requests/${r.id}`}>
                        {m.open}
                      </Link>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="flex items-center gap-3 text-sm text-slate-600">
            <span data-testid="sales-request-total">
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

