"use client";

import { useCallback, useEffect, useState } from "react";
import {
  apiGet,
  apiPost,
  type PlatformOrganization,
  type ProvisionedOrganization,
} from "@/lib/api";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { useUser } from "@/lib/user";
import { passwordIssues } from "@/lib/password";
import { Alert, Badge, PasswordHints, SecretOnce, errorText } from "@/components/ui";
import { AdminsDialog } from "./AdminsDialog";

const BASE = "/api/v1/platform/organizations";
const input = "mt-1 w-full rounded border border-slate-300 bg-white px-2 py-1.5";
const button = "rounded border border-slate-300 px-2 py-1 text-sm hover:bg-slate-50 disabled:opacity-50";

export default function PlatformPage() {
  const { current, isPlatformAdmin } = useUser();
  const email = current?.email;
  const { t } = useI18n();
  const mRef = useMessagesRef();
  const [orgs, setOrgs] = useState<PlatformOrganization[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [form, setForm] = useState({
    name: "",
    slug: "",
    adminEmail: "",
    adminName: "",
    adminPassword: "",
  });
  const [provisioned, setProvisioned] = useState<ProvisionedOrganization | null>(null);
  const [adminOrg, setAdminOrg] = useState<PlatformOrganization | null>(null);

  const load = useCallback(() => {
    if (!email) return;
    setError(null);
    apiGet<PlatformOrganization[]>(BASE, email)
      .then(setOrgs)
      .catch((e: unknown) => setError(errorText(e, mRef.current)));
  }, [email, mRef]);
  useEffect(load, [load]);

  async function act(run: () => Promise<unknown>, done: string): Promise<boolean> {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await run();
      setNotice(done);
      load();
      return true;
    } catch (e) {
      setError(errorText(e, mRef.current));
      return false;
    } finally {
      setBusy(false);
    }
  }

  if (!email) return null;
  if (!isPlatformAdmin && error) return <Alert title={t.platform.loadFailed} message={error} onRetry={load} />;
  if (error && !orgs) return <Alert title={t.platform.loadFailed} message={error} onRetry={load} />;
  if (!orgs) return <p role="status">{t.platform.loading}</p>;

  return (
    <div className="space-y-8">
      <div>
        <h1 className="text-2xl font-semibold">{t.platform.title}</h1>
        <p className="mt-1 max-w-3xl text-sm text-slate-600">{t.platform.intro}</p>
      </div>
      {notice && (
        <p role="status" className="rounded border border-green-200 bg-green-50 p-3 text-sm text-green-900">
          {notice}
        </p>
      )}
      {error && (
        <p role="alert" data-testid="platform-error" className="rounded border border-red-200 bg-red-50 p-3 text-sm text-red-900">
          {error}
        </p>
      )}
      <div className="overflow-x-auto rounded-lg border border-slate-200 bg-white">
        <table className="w-full text-sm" data-testid="orgs-table">
          <thead className="bg-slate-50 text-xs uppercase text-slate-600">
            <tr>
              <th className="px-3 py-2 text-start">{t.platform.colOrg}</th>
              <th className="px-3 py-2 text-start">{t.platform.colStatus}</th>
              <th className="px-3 py-2 text-start">{t.platform.colMembers}</th>
              <th className="px-3 py-2 text-start">{t.platform.colAdmins}</th>
              <th className="px-3 py-2 text-start">{t.platform.colActions}</th>
            </tr>
          </thead>
          <tbody>
            {orgs.map((o) => (
              <tr key={o.id} className="border-t border-slate-100" data-testid={`org-${o.slug}`}>
                <td className="px-3 py-2">
                  <div className="font-medium">{o.name}</div>
                  <div dir="ltr" className="text-start text-xs text-slate-500">
                    {o.slug}
                  </div>
                </td>
                <td className="px-3 py-2">
                  <Badge tone={o.status === "active" ? "green" : "red"}>
                    {o.status === "active" ? t.platform.active : t.platform.suspended}
                  </Badge>
                </td>
                <td className="px-3 py-2">{o.active_members}</td>
                <td className="px-3 py-2">{o.active_admins}</td>
                <td className="px-3 py-2">
                  <div className="flex flex-wrap gap-1">
                    {o.status === "active" ? (
                      <button
                        type="button"
                        className={button}
                        disabled={busy}
                        onClick={() => {
                          if (window.confirm(t.platform.suspendConfirm))
                            void act(() => apiPost(`${BASE}/${o.id}/suspend`, {}, email), "✓");
                        }}
                      >
                        {t.platform.suspend}
                      </button>
                    ) : (
                      <button
                        type="button"
                        className={button}
                        disabled={busy}
                        onClick={() => void act(() => apiPost(`${BASE}/${o.id}/activate`, {}, email), "✓")}
                      >
                        {t.platform.activate}
                      </button>
                    )}
                    <button
                      type="button"
                      className={button}
                      disabled={busy}
                      onClick={() => setAdminOrg(o)}
                    >
                      {t.platform.manageAdmins}
                    </button>
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <section aria-labelledby="prov-h" className="rounded-lg border border-slate-200 bg-white p-4">
        <h2 id="prov-h" className="text-lg font-semibold">
          {t.platform.provisionTitle}
        </h2>
        <p className="text-sm text-slate-600">{t.platform.provisionIntro}</p>
        <form
          className="mt-3 grid gap-3 md:grid-cols-2"
          onSubmit={(e) => {
            e.preventDefault();
            if (form.adminPassword !== "" && passwordIssues(form.adminPassword).length > 0) return;
            void act(
              () =>
                apiPost<ProvisionedOrganization>(
                  BASE,
                  {
                    name: form.name.trim(),
                    slug: form.slug.trim(),
                    first_admin_email: form.adminEmail.trim(),
                    first_admin_name: form.adminName.trim(),
                    first_admin_password: form.adminPassword || undefined,
                  },
                  email,
                ).then((created) => {
                  setProvisioned(created);
                  return created;
                }),
              t.platform.provisioned,
            ).then(
              (ok) =>
                ok &&
                setForm({
                  name: "",
                  slug: "",
                  adminEmail: "",
                  adminName: "",
                  adminPassword: "",
                }),
            );
          }}
        >
          <label className="text-sm">
            {t.platform.orgName}
            <input required maxLength={200} className={input} value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} />
          </label>
          <label className="text-sm">
            {t.platform.slug}
            <input dir="ltr" required pattern="[a-z0-9][a-z0-9-]*" maxLength={63} className={input} value={form.slug} onChange={(e) => setForm({ ...form, slug: e.target.value })} />
          </label>
          <label className="text-sm">
            {t.platform.adminEmail}
            <input dir="ltr" type="email" required className={input} value={form.adminEmail} onChange={(e) => setForm({ ...form, adminEmail: e.target.value })} />
          </label>
          <label className="text-sm">
            {t.platform.adminName}
            <input required maxLength={200} className={input} value={form.adminName} onChange={(e) => setForm({ ...form, adminName: e.target.value })} />
          </label>
          <div className="md:col-span-2">
            <label className="block text-sm">
              {t.platform.adminPassword}
              <input
                type="password"
                dir="ltr"
                autoComplete="new-password"
                className={input}
                value={form.adminPassword}
                onChange={(e) => setForm({ ...form, adminPassword: e.target.value })}
              />
            </label>
            <p className="mt-1 text-xs text-slate-500">{t.platform.adminPasswordHelp}</p>
            <PasswordHints value={form.adminPassword} />
          </div>
          <div className="md:col-span-2">
            <button
              type="submit"
              disabled={busy || (form.adminPassword !== "" && passwordIssues(form.adminPassword).length > 0)}
              className="rounded bg-blue-700 px-4 py-2 text-sm font-medium text-white hover:bg-blue-800 disabled:opacity-50"
            >
              {busy ? t.platform.working : t.platform.provision}
            </button>
          </div>
        </form>
        {provisioned?.initial_admin_password && (
          <SecretOnce
            title={t.platform.generatedPasswordTitle}
            help={t.platform.generatedPasswordHelp}
            secret={provisioned.initial_admin_password}
          />
        )}
      </section>

      {adminOrg && email && (
        <AdminsDialog
          organization={adminOrg}
          actor={email}
          onClose={() => setAdminOrg(null)}
          onChanged={load}
        />
      )}
    </div>
  );
}
