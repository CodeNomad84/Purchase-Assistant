"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import {
  apiGet,
  apiPut,
  type ApprovalListItem,
  type ApprovalPolicy,
} from "@/lib/api";
import { formatDate } from "@/lib/format";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { useUser } from "@/lib/user";
import { Alert, Badge, errorText } from "@/components/ui";

const input = "mt-1 w-full rounded border border-slate-300 bg-white px-2 py-1.5";

interface DraftStep {
  name: string;
  stage: number;
  role_id: string;
  department: string;
  required_approvals: number;
}

export default function ReviewPage() {
  const { current, permissions } = useUser();
  const email = current?.email;
  const { t, locale, org } = useI18n();
  const m = t.review;
  const mRef = useMessagesRef();
  const [pending, setPending] = useState<ApprovalListItem[] | null>(null);
  const [mine, setMine] = useState<ApprovalListItem[]>([]);
  const [all, setAll] = useState<ApprovalListItem[] | null>(null);
  const [policy, setPolicy] = useState<ApprovalPolicy | null>(null);
  const [draft, setDraft] = useState<DraftStep[]>([]);
  const [blockSelf, setBlockSelf] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const canReadAll = permissions.includes("approval.read_all");
  const canConfigure = permissions.includes("organization.configure");
  const canSeePolicy = canReadAll || canConfigure;
  const dateOptions = {
    format: org?.settings.date_format ?? "locale",
    locale,
    timeZone: org?.settings.time_zone ?? "UTC",
  } as const;

  const load = useCallback(() => {
    if (!email) return;
    setError(null);
    const calls: Promise<unknown>[] = [
      apiGet<ApprovalListItem[]>("/api/v1/approvals?scope=pending_for_me", email).then(setPending),
      apiGet<ApprovalListItem[]>("/api/v1/approvals?scope=requested_by_me", email).then(setMine),
    ];
    if (canReadAll) calls.push(apiGet<ApprovalListItem[]>("/api/v1/approvals?scope=all", email).then(setAll));
    if (canSeePolicy)
      calls.push(
        apiGet<ApprovalPolicy>("/api/v1/approvals/policy", email).then((p) => {
          setPolicy(p);
          setBlockSelf(p.block_self_approval);
          setDraft(
            p.steps.map((s) => ({
              name: s.name,
              stage: s.stage,
              role_id: s.role_id,
              department: s.department ?? "",
              required_approvals: s.required_approvals,
            })),
          );
        }),
      );
    Promise.all(calls).catch((e: unknown) => setError(errorText(e, mRef.current)));
  }, [email, canReadAll, canSeePolicy, mRef]);
  useEffect(load, [load]);

  async function savePolicy() {
    if (!email || !policy) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await apiPut(
        "/api/v1/approvals/policy",
        {
          name: policy.name,
          block_self_approval: blockSelf,
          expected_version: policy.version,
          steps: draft.map((s) => ({
            name: s.name.trim() || policy.reviewer_roles.find((r) => r.id === s.role_id)?.name || "Step",
            stage: s.stage,
            role_id: s.role_id,
            department: s.department.trim() || null,
            required_approvals: s.required_approvals,
          })),
        },
        email,
      );
      setNotice(m.policySaved);
      load();
    } catch (e) {
      setError(errorText(e, mRef.current));
    } finally {
      setBusy(false);
    }
  }

  if (error && !pending) return <Alert title={m.loadFailed} message={error} onRetry={load} />;
  if (!pending) return <p role="status">{m.loading}</p>;

  const table = (rows: ApprovalListItem[], testid: string) =>
    rows.length === 0 ? (
      <p className="text-sm text-slate-600">{m.empty}</p>
    ) : (
      <div className="overflow-x-auto rounded-lg border border-slate-200 bg-white">
        <table className="w-full text-sm" data-testid={testid}>
          <thead className="bg-slate-50 text-xs uppercase text-slate-600">
            <tr>
              <th className="px-3 py-2 text-start">{m.colRequest}</th>
              <th className="px-3 py-2 text-start">{m.colSupplier}</th>
              <th className="px-3 py-2 text-start">{m.colStatus}</th>
              <th className="px-3 py-2 text-start">{m.colWaiting}</th>
              <th className="px-3 py-2 text-start">{m.colBy}</th>
              <th className="px-3 py-2 text-start">{m.colDate}</th>
              <th className="px-3 py-2" />
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id} className="border-t border-slate-100" data-testid={`approval-${r.id}`}>
                <td className="px-3 py-2 font-medium">{r.inquiry_reference}</td>
                <td className="px-3 py-2">{r.supplier_name ?? "—"}</td>
                <td className="px-3 py-2">
                  <Badge tone={r.status === "approved" ? "green" : r.status === "pending" ? "amber" : r.status === "rejected" ? "red" : "slate"}>
                    {t.comparison.approvalStatus[r.status] ?? r.status}
                  </Badge>
                </td>
                <td className="px-3 py-2">{r.active_steps.join(", ") || "—"}</td>
                <td className="px-3 py-2">{r.requested_by_name}</td>
                <td className="px-3 py-2">{formatDate(r.created_at, { ...dateOptions, withTime: true })}</td>
                <td className="px-3 py-2 text-end">
                  <Link className="text-blue-700 underline" href={`/review/${r.id}`}>
                    {m.open}
                  </Link>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );

  return (
    <div className="space-y-8">
      <div>
        <h1 className="text-2xl font-semibold">{m.title}</h1>
        <p className="mt-1 max-w-3xl text-sm text-slate-600">{m.intro}</p>
      </div>
      {error && (
        <p role="alert" data-testid="review-error" className="rounded border border-red-200 bg-red-50 p-3 text-sm text-red-900">
          {error}
        </p>
      )}
      {notice && (
        <p role="status" className="rounded border border-green-200 bg-green-50 p-3 text-sm text-green-900">{notice}</p>
      )}
      <section aria-labelledby="pend-h">
        <h2 id="pend-h" className="mb-2 text-lg font-semibold">{m.pendingForMe}</h2>
        {table(pending, "pending-table")}
      </section>
      <section aria-labelledby="mine-h">
        <h2 id="mine-h" className="mb-2 text-lg font-semibold">{m.requestedByMe}</h2>
        {table(mine, "mine-table")}
      </section>
      {all && (
        <section aria-labelledby="all-h">
          <h2 id="all-h" className="mb-2 text-lg font-semibold">{m.allRequests}</h2>
          {table(all, "all-table")}
        </section>
      )}
      {policy && (
        <section aria-labelledby="pol-h" className="rounded-lg border border-slate-200 bg-white p-4" data-testid="policy">
          <h2 id="pol-h" className="text-lg font-semibold">{m.policyTitle}</h2>
          <p className="text-sm text-slate-600">{m.policyIntro}</p>
          {!policy.configured && <p className="mt-1 text-sm text-amber-800">{m.policyDefault}</p>}
          <ul className="mt-3 space-y-2">
            {draft.map((s, i) => (
              <li key={i} className="grid gap-2 rounded border border-slate-100 p-2 md:grid-cols-[5rem_1fr_1fr_6rem_auto]">
                <label className="text-xs">
                  {m.stage}
                  <input type="number" min={1} max={10} className={input} value={s.stage} disabled={!canConfigure}
                    onChange={(e) => setDraft(draft.map((d, j) => (j === i ? { ...d, stage: Number(e.target.value) } : d)))} />
                </label>
                <label className="text-xs">
                  {m.role}
                  <select className={input} value={s.role_id} disabled={!canConfigure}
                    onChange={(e) => setDraft(draft.map((d, j) => (j === i ? { ...d, role_id: e.target.value } : d)))}>
                    {policy.reviewer_roles.map((r) => (
                      <option key={r.id} value={r.id}>{r.name}</option>
                    ))}
                  </select>
                </label>
                <label className="text-xs">
                  {m.department}
                  <input className={input} maxLength={200} value={s.department} disabled={!canConfigure}
                    onChange={(e) => setDraft(draft.map((d, j) => (j === i ? { ...d, department: e.target.value } : d)))} />
                </label>
                <label className="text-xs">
                  {m.required}
                  <input type="number" min={1} max={20} className={input} value={s.required_approvals} disabled={!canConfigure}
                    onChange={(e) => setDraft(draft.map((d, j) => (j === i ? { ...d, required_approvals: Number(e.target.value) } : d)))} />
                </label>
                <div className="flex items-end text-xs text-slate-600">
                  {policy.steps[i] ? `${policy.steps[i].eligible_reviewers} ${m.eligible}` : ""}
                  {canConfigure && draft.length > 1 && (
                    <button type="button" className="ms-2 underline" onClick={() => setDraft(draft.filter((_, j) => j !== i))}>
                      {m.removeStep}
                    </button>
                  )}
                </div>
              </li>
            ))}
          </ul>
          <label className="mt-3 flex items-center gap-2 text-sm">
            <input type="checkbox" checked={blockSelf} disabled={!canConfigure} onChange={(e) => setBlockSelf(e.target.checked)} />
            {m.blockSelf}
          </label>
          {canConfigure ? (
            <div className="mt-3 flex gap-2">
              <button type="button" className="rounded border border-slate-300 px-3 py-2 text-sm"
                onClick={() => policy.reviewer_roles[0] && setDraft([...draft, { name: "", stage: Math.max(1, ...draft.map((d) => d.stage)), role_id: policy.reviewer_roles[0].id, department: "", required_approvals: 1 }])}>
                {m.addStep}
              </button>
              <button type="button" disabled={busy} onClick={() => void savePolicy()}
                className="rounded bg-blue-700 px-4 py-2 text-sm font-medium text-white disabled:opacity-50">
                {busy ? m.working : m.savePolicy}
              </button>
            </div>
          ) : (
            <p className="mt-2 text-xs text-slate-500">{m.readOnlyPolicy}</p>
          )}
        </section>
      )}
    </div>
  );
}
