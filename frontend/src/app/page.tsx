"use client";

import { useCallback, useEffect, useState } from "react";
import { ApiError, apiGet, type Dashboard } from "@/lib/api";
import { messages as m } from "@/lib/messages";
import { useUser } from "@/lib/user";

type State =
  | { kind: "loading" }
  | { kind: "error"; message: string }
  | { kind: "ready"; data: Dashboard };

function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.code === "UNREACHABLE") return m.errors.unreachable;
    if (error.status === 403) return m.errors.forbidden;
    if (error.status === 401) return m.errors.unauthenticated;
  }
  return m.errors.generic;
}

function Stat({ label, value }: { label: string; value: number }) {
  return (
    <div className="rounded-lg border border-slate-200 bg-white p-4">
      <dt className="text-sm text-slate-600">{label}</dt>
      <dd className="mt-1 text-3xl font-semibold tabular-nums">{value}</dd>
    </div>
  );
}

export default function DashboardPage() {
  const { current, ready } = useUser();
  const [state, setState] = useState<State>({ kind: "loading" });
  const email = current?.email;

  const load = useCallback(() => {
    if (!email) return;
    setState({ kind: "loading" });
    apiGet<Dashboard>("/api/v1/dashboard", email)
      .then((data) => setState({ kind: "ready", data }))
      .catch((e: unknown) =>
        setState({ kind: "error", message: errorMessage(e) }),
      );
  }, [email]);

  useEffect(load, [load]);

  if (ready && !email) {
    return <Alert message={m.errors.unreachable} onRetry={() => location.reload()} />;
  }
  if (state.kind === "loading") {
    return <p role="status">{m.dashboard.loading}</p>;
  }
  if (state.kind === "error") {
    return <Alert message={state.message} onRetry={load} />;
  }
  const d = state.data;
  return (
    <div className="space-y-8">
      <h1 className="text-2xl font-semibold">{m.dashboard.title}</h1>

      <dl className="grid grid-cols-2 gap-3 lg:grid-cols-5">
        <Stat label={m.dashboard.totalRequests} value={d.total_requests} />
        <Stat label={m.dashboard.awaitingReview} value={d.awaiting_review} />
        <Stat label={m.dashboard.pendingApprovals} value={d.pending_approvals} />
        <Stat label={m.dashboard.supplierCandidates} value={d.supplier_candidates} />
        <Stat label={m.dashboard.products} value={d.products} />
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
            <table className="w-full min-w-[32rem] text-left text-sm">
              <thead className="bg-slate-50 text-slate-600">
                <tr>
                  <th scope="col" className="px-3 py-2">Product</th>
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
                        {s.supplier_count} {m.dashboard.suppliers}
                      </span>
                    </td>
                    <td className="px-3 py-2 tabular-nums">{s.lowest} {s.currency}</td>
                    <td className="px-3 py-2 tabular-nums">{s.highest} {s.currency}</td>
                    <td className="px-3 py-2 font-medium tabular-nums">{s.spread_percent}%</td>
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
                  <span className="font-medium capitalize">{a.summary}</span>
                  {a.actor_name && (
                    <span className="text-slate-600"> — {a.actor_name}</span>
                  )}
                </span>
                <time className="text-slate-500" dateTime={a.created_at}>
                  {new Date(a.created_at).toLocaleString()}
                </time>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}

function Alert({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <div role="alert" className="rounded-lg border border-red-200 bg-red-50 p-4">
      <p className="font-medium text-red-900">{m.dashboard.errorTitle}</p>
      <p className="mt-1 text-sm text-red-800">{message}</p>
      <button
        type="button"
        onClick={onRetry}
        className="mt-3 rounded bg-red-700 px-3 py-1.5 text-sm text-white"
      >
        {m.dashboard.retry}
      </button>
    </div>
  );
}
