"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import {
  apiGet,
  apiPost,
  apiPut,
  type SalesRequest,
} from "@/lib/api";
import { currencyLabel, formatAmount, formatDate, localizeDigits } from "@/lib/format";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { useUser } from "@/lib/user";
import { Alert, errorText } from "@/components/ui";
import { SalesRequestStatusBadge, CustomerQuoteStatusBadge } from "@/components/SalesStatusBadge";
import { CustomerQuoteForm } from "@/components/CustomerQuoteForm";
import { RequestItemsSection } from "@/components/RequestItemsSection";

const input = "mt-1 w-full rounded border border-slate-300 bg-white px-2 py-1.5";

function EditRequestForm({
  request,
  email,
  onSaved,
  onCancel,
}: {
  request: SalesRequest;
  email: string;
  onSaved: (request: SalesRequest) => void;
  onCancel: () => void;
}) {
  const { t } = useI18n();
  const d = t.salesRequests.detail;
  const mRef = useMessagesRef();
  const [title, setTitle] = useState(request.title ?? "");
  const [description, setDescription] = useState(request.description ?? "");
  const [currency, setCurrency] = useState(request.currency ?? "");
  const [isPrivate, setIsPrivate] = useState(request.is_private);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const saved = await apiPut<SalesRequest>(
        `/api/v1/sales-requests/${request.id}`,
        {
          title: title.trim() || null,
          description: description.trim() || null,
          currency: currency.trim() ? currency.trim().toUpperCase() : null,
          is_private: isPrivate,
          expected_version: request.version,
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
      data-testid="sales-request-edit"
    >
      {error && (
        <p role="alert" className="rounded border border-red-200 bg-red-50 p-3 text-sm text-red-900">
          {error}
        </p>
      )}
      <label className="block text-sm">
        {d.titleLabel}
        <input className={input} value={title} maxLength={300} onChange={(e) => setTitle(e.target.value)} />
      </label>
      <label className="block text-sm">
        {d.description}
        <textarea
          className={input}
          rows={3}
          maxLength={4000}
          value={description}
          onChange={(e) => setDescription(e.target.value)}
        />
      </label>
      <label className="block max-w-xs text-sm">
        {d.currency}
        <input
          className={input}
          value={currency}
          maxLength={3}
          dir="ltr"
          onChange={(e) => setCurrency(e.target.value.toUpperCase())}
        />
      </label>
      <label className="flex items-start gap-2 text-sm">
        <input
          type="checkbox"
          className="mt-1"
          checked={isPrivate}
          onChange={(e) => setIsPrivate(e.target.checked)}
        />
        <span>
          {d.privateToggle}
          <span className="mt-0.5 block text-xs text-slate-600">{d.privateHint}</span>
        </span>
      </label>
      <div className="flex items-center gap-3">
        <button
          type="submit"
          disabled={busy || (currency.trim() !== "" && currency.trim().length !== 3)}
          className="rounded bg-blue-700 px-4 py-2 text-sm font-medium text-white hover:bg-blue-800 disabled:opacity-50"
        >
          {busy ? d.saving : d.save}
        </button>
        <button type="button" onClick={onCancel} className="text-sm underline">
          {d.cancel}
        </button>
      </div>
    </form>
  );
}
export default function SalesRequestDetailPage() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const { current, permissions } = useUser();
  const email = current?.email;
  const { t, locale, org } = useI18n();
  const m = t.salesRequests;
  const d = m.detail;
  const mRef = useMessagesRef();
  const [request, setRequest] = useState<SalesRequest | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [pending, setPending] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  const [editing, setEditing] = useState(false);
  const [creatingQuote, setCreatingQuote] = useState(false);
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
    apiGet<SalesRequest>(`/api/v1/sales-requests/${id}`, email)
      .then(setRequest)
      .catch((e: unknown) => setError(errorText(e, mRef.current)));
  }, [email, id, mRef]);
  useEffect(load, [load]);

  async function act(action: string) {
    if (!email || !request) return;
    setBusy(true);
    setError(null);
    try {
      const next = await apiPost<SalesRequest>(
        `/api/v1/sales-requests/${request.id}/${action}`,
        { expected_version: request.version, reason: reason.trim() || null },
        email,
      );
      setRequest(next);
      setPending(null);
      setReason("");
    } catch (e) {
      setError(errorText(e, mRef.current));
      load();
    } finally {
      setBusy(false);
    }
  }

  if (error && !request) return <Alert title={m.loadFailed} message={error} onRetry={load} />;
  if (!request || !email) return <p role="status">{m.loading}</p>;

  const hasReadyQuote = request.quotes.some((q) => q.status === "ready");
  const canAddQuote = canManage && (request.status === "draft" || request.status === "open");

  return (
    <div className="space-y-8">
      <div>
        <Link href="/sales/requests" className="text-sm text-blue-700 underline">
          ← {d.back}
        </Link>
        <h1 className="mt-1 text-2xl font-semibold">
          <span dir="ltr">{request.reference}</span>
          {request.title ? <span className="font-normal text-slate-600"> — {request.title}</span> : null}
        </h1>
        <p className="mt-1 flex flex-wrap items-center gap-2 text-sm text-slate-600">
          <SalesRequestStatusBadge status={request.status} />· {d.customer}: {request.customer_name} ·{" "}
          {d.version} {num(request.version)} · {d.created}:{" "}
          {formatDate(request.created_at, { ...dateOptions, withTime: true })}
        </p>
        {request.is_private && (
          <p
            role="note"
            data-testid="sales-request-private"
            className="mt-2 inline-block rounded border border-amber-300 bg-amber-50 px-2 py-1 text-xs text-amber-900"
          >
            {d.privateBadge}
          </p>
        )}
        <p className="mt-1 text-sm text-slate-600" data-testid="sales-request-status-help">
          {m.statusHelp[request.status] ?? ""}
        </p>
      </div>

      {error && (
        <p role="alert" data-testid="sales-request-error" className="rounded border border-red-200 bg-red-50 p-3 text-sm text-red-900">
          {error}
        </p>
      )}

      {!canManage && (
        <p role="note" className="rounded border border-slate-200 bg-slate-50 p-3 text-sm">
          {d.readOnly}
        </p>
      )}
      {(request.can_edit || request.allowed_actions.length > 0) && (
        <div className="space-y-3" data-testid="sales-request-actions">
          <div className="flex flex-wrap items-start gap-3">
            {request.can_edit && (
              <button
                type="button"
                onClick={() => setEditing((v) => !v)}
                className="rounded border border-blue-700 px-4 py-2 text-sm font-medium text-blue-800"
              >
                {d.edit}
              </button>
            )}
            {request.allowed_actions.map((action) => (
              <button
                key={action}
                type="button"
                disabled={busy}
                onClick={() => {
                  setReason("");
                  setPending(action);
                }}
                className={
                  action === "send"
                    ? "rounded bg-blue-700 px-4 py-2 text-sm font-medium text-white hover:bg-blue-800 disabled:opacity-50"
                    : "rounded border border-slate-300 px-4 py-2 text-sm hover:bg-slate-50 disabled:opacity-50"
                }
              >
                {d.action[action] ?? action}
              </button>
            ))}
          </div>
          {request.allowed_actions.includes("send") && !hasReadyQuote && (
            <p className="text-sm text-amber-900">{d.sendNeedsReady}</p>
          )}
          {pending && (
            <div className="space-y-2 rounded border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900">
              <p>{d.confirm[pending] ?? d.confirmFallback}</p>
              <label className="block max-w-md">
                {d.reasonLabel}
                <input
                  className={input}
                  value={reason}
                  maxLength={1000}
                  onChange={(e) => setReason(e.target.value)}
                />
              </label>
              <div className="flex items-center gap-3">
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void act(pending)}
                  className="rounded bg-amber-700 px-3 py-1.5 font-medium text-white disabled:opacity-50"
                >
                  {busy ? d.working : d.confirmButton}
                </button>
                <button type="button" onClick={() => setPending(null)} className="underline">
                  {d.cancel}
                </button>
              </div>
            </div>
          )}
        </div>
      )}

      {editing && request.can_edit && (
        <section aria-label={d.editTitle} className="space-y-2">
          <h2 className="text-lg font-semibold">{d.editTitle}</h2>
          <EditRequestForm
            request={request}
            email={email}
            onSaved={(next) => {
              setRequest(next);
              setEditing(false);
            }}
            onCancel={() => setEditing(false)}
          />
        </section>
      )}

      {request.description && (
        <section>
          <h2 className="font-semibold">{d.description}</h2>
          <p className="mt-1 whitespace-pre-wrap text-sm">{request.description}</p>
        </section>
      )}

      <RequestItemsSection
        requestId={request.id}
        email={email}
        canUpload={canManage && request.status === "draft"}
        numberFormat={numberFormat}
      />

      <section aria-labelledby="quotes-h" className="space-y-3">
        <h2 id="quotes-h" className="text-lg font-semibold">
          {d.quotes}
        </h2>
        {request.quotes.length === 0 ? (
          <p className="text-sm text-slate-600">{d.quotesNone}</p>
        ) : (
          <ul
            className="divide-y divide-slate-100 rounded-lg border border-slate-200 bg-white text-sm"
            data-testid="sales-request-quotes"
          >
            {request.quotes.map((q) => (
              <li key={q.id} className="flex flex-wrap items-center justify-between gap-2 px-3 py-2">
                <Link className="text-blue-700 underline" href={`/customer-quotes/${q.id}`}>
                  {q.reference ?? d.untitledQuote}
                </Link>
                <span className="flex flex-wrap items-center gap-2">
                  <CustomerQuoteStatusBadge status={q.status} />
                  <span className="whitespace-nowrap">
                    {formatAmount(q.total_amount, locale, numberFormat)}{" "}
                    {currencyLabel(q.currency, t)} · {d.revisions}: {num(q.revision_count)}
                  </span>
                </span>
              </li>
            ))}
          </ul>
        )}
        {canAddQuote && !creatingQuote && (
          <button
            type="button"
            onClick={() => setCreatingQuote(true)}
            className="rounded border border-blue-700 px-3 py-1.5 text-sm text-blue-800"
          >
            {d.newQuote}
          </button>
        )}
        {canAddQuote && creatingQuote && (
          <div className="space-y-3 rounded-lg border border-slate-200 bg-white p-4">
            <h3 className="text-lg font-semibold">{d.newQuote}</h3>
            <CustomerQuoteForm
              mode="create"
              email={email}
              requestId={request.id}
              defaultCurrency={request.currency}
              onSaved={(quote) => router.push(`/customer-quotes/${quote.id}`)}
            />
            <button type="button" onClick={() => setCreatingQuote(false)} className="text-sm underline">
              {d.cancel}
            </button>
          </div>
        )}
      </section>
    </div>
  );
}

