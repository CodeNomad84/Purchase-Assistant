"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { apiGet, type Dashboard } from "@/lib/api";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { formatAmount, formatDate, localizeDigits } from "@/lib/format";
import { useUser } from "@/lib/user";
import { Alert, errorText } from "@/components/ui";

type State =
  | { kind: "loading" }
  | { kind: "error"; message: string }
  | { kind: "ready"; data: Dashboard };

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-lg border border-slate-200 bg-white p-4">
      <dt className="text-sm text-slate-600">{label}</dt>
      <dd className="mt-1 text-3xl font-semibold tabular-nums">{value}</dd>
    </div>
  );
}

export default function DashboardPage() {
  const { current, ready } = useUser();
  const { t: m, locale, org } = useI18n();
  const messagesRef = useMessagesRef();
  const [state, setState] = useState<State>({ kind: "loading" });
  const email = current?.email;
  const numberFormat = org?.settings.number_format ?? "locale";
  const dateOptions = {
    format: org?.settings.date_format ?? "locale",
    locale,
    timeZone: org?.settings.time_zone ?? "UTC",
    withTime: true,
  } as const;
  const num = (value: number | string) => localizeDigits(String(value), locale);
  const amount = (value: string) => formatAmount(value, locale, numberFormat);

  const load = useCallback(() => {
    if (!email) return;
    setState({ kind: "loading" });
    apiGet<Dashboard>("/api/v1/dashboard", email)
      .then((data) => setState({ kind: "ready", data }))
      .catch((e: unknown) =>
        setState({ kind: "error", message: errorText(e, messagesRef.current) }),
      );
  }, [email, messagesRef]);

  useEffect(load, [load]);

  if (ready && !email) {
    return (
      <Alert
        title={m.dashboard.errorTitle}
        message={m.errors.unreachable}
        onRetry={() => location.reload()}
      />
    );
  }
  if (state.kind === "loading") {
    return <p role="status">{m.dashboard.loading}</p>;
  }
  if (state.kind === "error") {
    return (
      <Alert title={m.dashboard.errorTitle} message={state.message} onRetry={load} />
    );
  }
  const d = state.data;
  return (
    <div className="space-y-8">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h1 className="text-2xl font-semibold">{m.dashboard.title}</h1>
        <Link
          href="/"
          data-testid="open-assistant"
          className="rounded border border-slate-300 bg-white px-3 py-1.5 text-sm hover:bg-slate-50"
        >
          {m.nav.assistant}
        </Link>
      </div>

      <dl className="grid grid-cols-2 gap-3 lg:grid-cols-5">
        <Stat label={m.dashboard.totalRequests} value={num(d.total_requests)} />
        <Stat label={m.dashboard.awaitingReview} value={num(d.awaiting_review)} />
        <Stat label={m.dashboard.pendingApprovals} value={num(d.pending_approvals)} />
        <Stat label={m.dashboard.supplierCandidates} value={num(d.supplier_candidates)} />
        <Stat label={m.dashboard.products} value={num(d.products)} />
      </dl>

      <section aria-labelledby="spreads">
        <h2 id="spreads" className="text-lg font-semibold">
          {m.dashboard.priceDifferences}
        </h2>
        <p className="mt-1 text-sm text-slate-600">
          {m.dashboard.priceDifferencesNote}
        </p>
        {d.price_spreads.length === 0 ? (
          <p className="mt-3 text-sm">{m.dashboard.priceDifferencesEmpty}</p>
        ) : (
          <div className="mt-3 overflow-x-auto rounded-lg border border-slate-200 bg-white">
            <table className="w-full min-w-[32rem] text-start text-sm">
              <thead className="bg-slate-50 text-slate-600">
                <tr>
                  <th scope="col" className="px-3 py-2">{m.dashboard.product}</th>
                  <th scope="col" className="px-3 py-2">{m.dashboard.lowest}</th>
                  <th scope="col" className="px-3 py-2">{m.dashboard.highest}</th>
                  <th scope="col" className="px-3 py-2">{m.dashboard.spread}</th>
                </tr>
              </thead>
              <tbody>
                {d.price_spreads.map((s) => (
                  <tr key={`${s.product_id}-${s.currency}`} className="border-t border-slate-100">
                    <td className="px-3 py-2">
                      {s.product_name}
                      <span className="block text-xs text-slate-500">
                        {num(s.supplier_count)} {m.dashboard.suppliers}
                      </span>
                    </td>
                    <td className="px-3 py-2 tabular-nums">{amount(s.lowest)} {s.currency}</td>
                    <td className="px-3 py-2 tabular-nums">{amount(s.highest)} {s.currency}</td>
                    <td className="px-3 py-2 font-medium tabular-nums">{amount(s.spread_percent)}%</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section aria-labelledby="activity">
        <h2 id="activity" className="text-lg font-semibold">
          {m.dashboard.recentActivity}
        </h2>
        {d.recent_activity.length === 0 ? (
          <p className="mt-3 text-sm">{m.dashboard.activityEmpty}</p>
        ) : (
          <ul className="mt-3 divide-y divide-slate-100 rounded-lg border border-slate-200 bg-white">
            {d.recent_activity.map((a) => (
              <li key={a.id} className="flex flex-wrap justify-between gap-2 px-3 py-2 text-sm">
                <span>
                  <span className="font-medium">{a.summary}</span>
                  {a.actor_name && (
                    <span className="text-slate-600"> — {a.actor_name}</span>
                  )}
                </span>
                <time className="text-slate-500" dateTime={a.created_at}>
                  {formatDate(a.created_at, dateOptions)}
                </time>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
