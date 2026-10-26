"use client";

import { useCallback, useEffect, useState } from "react";
import {
  apiGet,
  apiPost,
  apiPut,
  type Member,
  type RoleInfo,
  type RolesOverview,
} from "@/lib/api";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { useUser } from "@/lib/user";
import { Alert, Badge, errorText } from "@/components/ui";

const READ = "organization.members.read";
const MANAGE = "organization.members.manage";
const ASSIGN = "organization.roles.assign";
const BASE = "/api/v1/organization";
const input = "mt-1 w-full rounded border border-slate-300 bg-white px-2 py-1.5";
const button = "rounded border border-slate-300 px-2 py-1 text-sm hover:bg-slate-50 disabled:opacity-50";

export default function MembersPage() {
  const { current, permissions } = useUser();
  const email = current?.email;
  const { t } = useI18n();
  const mRef = useMessagesRef();
  const [members, setMembers] = useState<Member[] | null>(null);
  const [overview, setOverview] = useState<RolesOverview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const canRead = permissions.includes(READ);
  const canManage = permissions.includes(MANAGE);
  const canAssign = permissions.includes(ASSIGN);

  const load = useCallback(() => {
    if (!email || !canRead) return;
    setError(null);
    Promise.all([
      apiGet<Member[]>(`${BASE}/members`, email),
      apiGet<RolesOverview>(`${BASE}/roles`, email),
    ])
      .then(([ms, ov]) => {
        setMembers(ms);
        setOverview(ov);
      })
      .catch((e: unknown) => setError(errorText(e, mRef.current)));
  }, [email, canRead, mRef]);
  useEffect(load, [load]);

  async function act(run: () => Promise<unknown>, done: string) {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await run();
      setNotice(done);
      load();
    } catch (e) {
      setError(errorText(e, mRef.current));
    } finally {
      setBusy(false);
    }
  }

  if (!email) return null;
  if (!canRead) {
    return permissions.length === 0 && !error ? (
      <p role="status">{t.admin.loading}</p>
    ) : (
      <p role="note" className="rounded border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
        {t.admin.noAccess}
      </p>
    );
  }
  if (error && !members) return <Alert title={t.admin.loadFailed} message={error} onRetry={load} />;
  if (!members || !overview) return <p role="status">{t.admin.loading}</p>;

  return (
    <div className="space-y-8">
      <div>
        <h1 className="text-2xl font-semibold">{t.admin.title}</h1>
        <p className="mt-1 max-w-3xl text-sm text-slate-600">{t.admin.intro}</p>
      </div>
      {!canManage && !canAssign && (
        <p role="note" className="rounded border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
          {t.admin.readOnly}
        </p>
      )}
      {notice && (
        <p role="status" className="rounded border border-green-200 bg-green-50 p-3 text-sm text-green-900">
          {notice}
        </p>
      )}
      {error && (
        <p role="alert" data-testid="admin-error" className="rounded border border-red-200 bg-red-50 p-3 text-sm text-red-900">
          {error}
        </p>
      )}

      <section aria-labelledby="members-h">
        <h2 id="members-h" className="text-lg font-semibold">
          {t.admin.members}
        </h2>
        <div className="mt-3 overflow-x-auto rounded-lg border border-slate-200 bg-white">
          <table className="w-full text-sm" data-testid="members-table">
            <thead className="bg-slate-50 text-start text-xs uppercase text-slate-600">
              <tr>
                <th className="px-3 py-2 text-start">{t.admin.colName}</th>
                <th className="px-3 py-2 text-start">{t.admin.colStatus}</th>
                <th className="px-3 py-2 text-start">{t.admin.colRoles}</th>
                <th className="px-3 py-2 text-start">{t.admin.colActions}</th>
              </tr>
            </thead>
            <tbody>
              {members.map((m) => (
                <MemberRow
                  key={m.user_id}
                  member={m}
                  roles={overview.roles}
                  self={m.email === email}
                  canManage={canManage}
                  canAssign={canAssign}
                  busy={busy}
                  act={act}
                  email={email}
                />
              ))}
            </tbody>
          </table>
        </div>
      </section>

      {canManage && (
        <InviteForm roles={overview.roles} canAssign={canAssign} busy={busy} act={act} email={email} />
      )}

      <section aria-labelledby="roles-h">
        <h2 id="roles-h" className="text-lg font-semibold">
          {t.admin.rolesTitle}
        </h2>
        <p className="text-sm text-slate-600">{t.admin.rolesIntro}</p>
        <ul className="mt-3 grid gap-3 md:grid-cols-2">
          {overview.roles.map((r) => (
            <li key={r.id} className="rounded-lg border border-slate-200 bg-white p-3">
              <p className="font-medium">
                {r.name}{" "}
                <span className="text-xs text-slate-500">
                  ({r.member_count} {t.admin.membersCount})
                </span>
              </p>
              {r.description && <p className="text-sm text-slate-600">{r.description}</p>}
              <details className="mt-1 text-xs text-slate-600">
                <summary className="cursor-pointer">{t.admin.permissions}</summary>
                <ul dir="ltr" className="mt-1 list-disc ps-5 text-start font-mono">
                  {r.permissions.map((p) => (
                    <li key={p}>{p}</li>
                  ))}
                </ul>
              </details>
            </li>
          ))}
        </ul>
      </section>
    </div>
  );
}

type Act = (run: () => Promise<unknown>, done: string) => Promise<void>;

function MemberRow({
  member: m,
  roles,
  self,
  canManage,
  canAssign,
  busy,
  act,
  email,
}: {
  member: Member;
  roles: RoleInfo[];
  self: boolean;
  canManage: boolean;
  canAssign: boolean;
  busy: boolean;
  act: Act;
  email: string;
}) {
  const { t } = useI18n();
  const [pick, setPick] = useState("");
  const [editing, setEditing] = useState(false);
  const [title, setTitle] = useState(m.job_title ?? "");
  const [dept, setDept] = useState(m.department ?? "");
  const held = new Set(m.roles.map((r) => r.id));
  const active = m.status === "active";
  return (
    <tr className="border-t border-slate-100 align-top" data-testid={`member-${m.email}`}>
      <td className="px-3 py-2">
        <div className="font-medium">{m.display_name}</div>
        <div dir="ltr" className="text-start text-xs text-slate-500">
          {m.email}
        </div>
        {(m.job_title || m.department) && (
          <div className="text-xs text-slate-600">
            {[m.job_title, m.department].filter(Boolean).join(" · ")}
          </div>
        )}
        {!m.signed_in_before && <div className="text-xs text-slate-500">{t.admin.notSignedIn}</div>}
        {editing && (
          <div className="mt-2 space-y-1">
            <input
              aria-label={t.admin.jobTitle}
              placeholder={t.admin.jobTitle}
              className={input}
              value={title}
              maxLength={200}
              onChange={(e) => setTitle(e.target.value)}
            />
            <input
              aria-label={t.admin.department}
              placeholder={t.admin.department}
              className={input}
              value={dept}
              maxLength={200}
              onChange={(e) => setDept(e.target.value)}
            />
            <button
              type="button"
              className={button}
              disabled={busy}
              onClick={() =>
                void act(
                  () =>
                    apiPut(
                      `${BASE}/members/${m.user_id}`,
                      { job_title: title.trim() || null, department: dept.trim() || null },
                      email,
                    ),
                  t.admin.updated,
                ).then(() => setEditing(false))
              }
            >
              {t.admin.saveProfile}
            </button>
          </div>
        )}
      </td>
      <td className="px-3 py-2">
        <Badge tone={active ? "green" : "red"}>
          {active ? t.admin.statusActive : t.admin.statusDeactivated}
        </Badge>
      </td>
      <td className="px-3 py-2">
        {m.roles.length === 0 && <span className="text-xs text-slate-500">{t.admin.noRoles}</span>}
        <ul className="flex flex-wrap gap-1">
          {m.roles.map((r) => (
            <li key={r.id} className="inline-flex items-center gap-1 rounded bg-slate-100 px-2 py-0.5 text-xs">
              {r.name}
              {canAssign && !self && (
                <button
                  type="button"
                  aria-label={`${t.admin.revokeAria}: ${r.name}`}
                  disabled={busy}
                  className="text-slate-500 hover:text-red-700"
                  onClick={() =>
                    void act(
                      () => apiPost(`${BASE}/members/${m.user_id}/roles/${r.id}/revoke`, {}, email),
                      t.admin.updated,
                    )
                  }
                >
                  ×
                </button>
              )}
            </li>
          ))}
        </ul>
        {canAssign && !self && active && (
          <div className="mt-2 flex gap-1">
            <select
              aria-label={`${t.admin.addRole}: ${m.display_name}`}
              className="min-w-0 rounded border border-slate-300 bg-white px-1 py-1 text-xs"
              value={pick}
              onChange={(e) => setPick(e.target.value)}
            >
              <option value="">{t.admin.chooseRole}</option>
              {roles
                .filter((r) => !held.has(r.id))
                .map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.name}
                  </option>
                ))}
            </select>
            <button
              type="button"
              className={button}
              disabled={busy || !pick}
              onClick={() =>
                void act(
                  () => apiPost(`${BASE}/members/${m.user_id}/roles`, { role_id: pick }, email),
                  t.admin.updated,
                ).then(() => setPick(""))
              }
            >
              {t.admin.assign}
            </button>
          </div>
        )}
      </td>
      <td className="px-3 py-2">
        <div className="flex flex-wrap gap-1">
          {canManage && (
            <button type="button" className={button} onClick={() => setEditing((v) => !v)}>
              {t.admin.edit}
            </button>
          )}
          {canManage && !self && active && (
            <button
              type="button"
              className={button}
              disabled={busy}
              onClick={() => {
                if (window.confirm(t.admin.deactivateConfirm))
                  void act(
                    () => apiPost(`${BASE}/members/${m.user_id}/deactivate`, {}, email),
                    t.admin.updated,
                  );
              }}
            >
              {t.admin.deactivate}
            </button>
          )}
          {canManage && !active && (
            <button
              type="button"
              className={button}
              disabled={busy}
              onClick={() =>
                void act(
                  () => apiPost(`${BASE}/members/${m.user_id}/reactivate`, {}, email),
                  t.admin.updated,
                )
              }
            >
              {t.admin.reactivate}
            </button>
          )}
        </div>
      </td>
    </tr>
  );
}

function InviteForm({
  roles,
  canAssign,
  busy,
  act,
  email,
}: {
  roles: RoleInfo[];
  canAssign: boolean;
  busy: boolean;
  act: Act;
  email: string;
}) {
  const { t } = useI18n();
  const [addr, setAddr] = useState("");
  const [name, setName] = useState("");
  const [title, setTitle] = useState("");
  const [dept, setDept] = useState("");
  const [chosen, setChosen] = useState<string[]>([]);
  return (
    <section aria-labelledby="invite-h" className="rounded-lg border border-slate-200 bg-white p-4">
      <h2 id="invite-h" className="text-lg font-semibold">
        {t.admin.inviteTitle}
      </h2>
      <p className="text-sm text-slate-600">{t.admin.inviteIntro}</p>
      <form
        className="mt-3 grid gap-3 md:grid-cols-2"
        onSubmit={(e) => {
          e.preventDefault();
          void act(
            () =>
              apiPost(
                `${BASE}/members`,
                {
                  email: addr.trim(),
                  display_name: name.trim(),
                  job_title: title.trim() || null,
                  department: dept.trim() || null,
                  role_ids: chosen,
                },
                email,
              ),
            t.admin.invited,
          ).then(() => {
            setAddr("");
            setName("");
            setTitle("");
            setDept("");
            setChosen([]);
          });
        }}
      >
        <label className="text-sm">
          {t.admin.email}
          <input dir="ltr" type="email" required className={input} value={addr} onChange={(e) => setAddr(e.target.value)} />
        </label>
        <label className="text-sm">
          {t.admin.displayName}
          <input required maxLength={200} className={input} value={name} onChange={(e) => setName(e.target.value)} />
        </label>
        <label className="text-sm">
          {t.admin.jobTitle}
          <input maxLength={200} className={input} value={title} onChange={(e) => setTitle(e.target.value)} />
        </label>
        <label className="text-sm">
          {t.admin.department}
          <input maxLength={200} className={input} value={dept} onChange={(e) => setDept(e.target.value)} />
        </label>
        {canAssign && (
          <fieldset className="text-sm md:col-span-2">
            <legend>{t.admin.initialRoles}</legend>
            <div className="mt-1 flex flex-wrap gap-x-4 gap-y-1">
              {roles.map((r) => (
                <label key={r.id} className="inline-flex items-center gap-1">
                  <input
                    type="checkbox"
                    checked={chosen.includes(r.id)}
                    onChange={(e) =>
                      setChosen((cur) => (e.target.checked ? [...cur, r.id] : cur.filter((x) => x !== r.id)))
                    }
                  />
                  {r.name}
                </label>
              ))}
            </div>
          </fieldset>
        )}
        <div className="md:col-span-2">
          <button
            type="submit"
            disabled={busy}
            className="rounded bg-blue-700 px-4 py-2 text-sm font-medium text-white hover:bg-blue-800 disabled:opacity-50"
          >
            {busy ? t.admin.working : t.admin.invite}
          </button>
        </div>
      </form>
    </section>
  );
}
