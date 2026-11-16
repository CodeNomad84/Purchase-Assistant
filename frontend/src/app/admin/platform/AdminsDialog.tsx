"use client";

import { useCallback, useEffect, useState } from "react";
import {
  apiGet,
  apiPost,
  type AdminPasswordReset,
  type PlatformAdministrator,
  type PlatformOrganization,
  type ProvisionedOrganization,
} from "@/lib/api";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { passwordIssues } from "@/lib/password";
import { PasswordHints, SecretOnce, errorText } from "@/components/ui";

const input = "mt-1 w-full rounded border border-slate-300 bg-white px-2 py-1.5";

/**
 * Administrator management for one tenant: list admins, set a temporary password or issue a
 * single-use link, and add an admin. The server decides whether password operations are possible;
 * a deployment without the identity provider's password database answers CAPABILITY_DISABLED.
 */
export function AdminsDialog({
  organization,
  actor,
  onClose,
  onChanged,
}: {
  organization: PlatformOrganization;
  actor: string;
  onClose: () => void;
  onChanged: () => void;
}) {
  const { t } = useI18n();
  const mRef = useMessagesRef();
  const base = `/api/v1/platform/organizations/${organization.id}`;
  const [admins, setAdmins] = useState<PlatformAdministrator[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [mode, setMode] = useState<"temporary" | "link">("temporary");
  const [resetEmail, setResetEmail] = useState("");
  const [password, setPassword] = useState("");
  const [reset, setReset] = useState<AdminPasswordReset | null>(null);
  const [add, setAdd] = useState({ email: "", name: "", password: "" });
  const [added, setAdded] = useState<ProvisionedOrganization | null>(null);

  const load = useCallback(() => {
    setError(null);
    apiGet<PlatformAdministrator[]>(`${base}/admins`, actor)
      .then((rows) => {
        setAdmins(rows);
        setResetEmail((current) => current || rows[0]?.email || "");
      })
      .catch((e: unknown) => setError(errorText(e, mRef.current)));
  }, [actor, base, mRef]);
  useEffect(load, [load]);

  const invalidPassword = password !== "" && passwordIssues(password).length > 0;
  const invalidNewPassword = add.password !== "" && passwordIssues(add.password).length > 0;

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await action();
      load();
      onChanged();
    } catch (e) {
      setError(errorText(e, mRef.current));
    } finally {
      setBusy(false);
    }
  }

  function submitReset(event: React.FormEvent) {
    event.preventDefault();
    if (mode === "temporary" && invalidPassword) return;
    void run(async () => {
      const result = await apiPost<AdminPasswordReset>(
        `${base}/reset-admin-password`,
        {
          email: resetEmail || undefined,
          mode,
          password: mode === "temporary" && password ? password : undefined,
        },
        actor,
      );
      setReset(result);
      setPassword("");
      setNotice(mode === "link" ? t.platform.resetDoneLink : t.platform.resetDoneTemporary);
    });
  }

  function submitAdd(event: React.FormEvent) {
    event.preventDefault();
    if (invalidNewPassword) return;
    void run(async () => {
      const result = await apiPost<ProvisionedOrganization>(
        `${base}/admins`,
        {
          email: add.email.trim(),
          display_name: add.name.trim() || add.email.trim().split("@")[0],
          password: add.password || undefined,
        },
        actor,
      );
      setAdded(result);
      setAdd({ email: "", name: "", password: "" });
      setNotice(t.platform.adminAdded);
    });
  }

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="admins-h"
      className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-slate-900/40 p-4"
    >
      <div className="my-8 w-full max-w-3xl space-y-6 rounded-lg bg-white p-5 shadow-xl">
        <div className="flex items-start justify-between gap-3">
          <div>
            <h2 id="admins-h" className="text-lg font-semibold">
              {t.platform.adminsTitle} — {organization.name}
            </h2>
            <p className="mt-1 text-sm text-slate-600">{t.platform.adminsIntro}</p>
          </div>
          <button type="button" className="rounded border border-slate-300 px-2 py-1 text-sm" onClick={onClose} aria-label={t.app.close}>
            ✕
          </button>
        </div>

        {notice && (
          <p role="status" className="rounded border border-green-200 bg-green-50 p-2 text-sm text-green-900">
            {notice}
          </p>
        )}
        {error && (
          <p role="alert" data-testid="admins-error" className="rounded border border-red-200 bg-red-50 p-2 text-sm text-red-900">
            {error}
          </p>
        )}

        {admins === null ? (
          <p role="status">{t.platform.adminsLoading}</p>
        ) : admins.length === 0 ? (
          <p className="text-sm text-slate-600">{t.platform.noAdmins}</p>
        ) : (
          <div className="overflow-x-auto rounded border border-slate-200">
            <table className="w-full text-sm" data-testid="admins-table">
              <thead className="bg-slate-50 text-xs uppercase text-slate-600">
                <tr>
                  <th className="px-3 py-2 text-start">{t.platform.colEmail}</th>
                  <th className="px-3 py-2 text-start">{t.platform.adminName}</th>
                  <th className="px-3 py-2 text-start">{t.platform.colSignedIn}</th>
                </tr>
              </thead>
              <tbody>
                {admins.map((admin) => (
                  <tr key={admin.user_id} className="border-t border-slate-100">
                    <td dir="ltr" className="px-3 py-2 text-start">
                      {admin.email}
                    </td>
                    <td className="px-3 py-2">{admin.display_name}</td>
                    <td className="px-3 py-2">
                      {admin.signed_in_before ? t.platform.signedInYes : t.platform.signedInNo}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        <section aria-labelledby="reset-h" className="rounded border border-slate-200 p-3">
          <h3 id="reset-h" className="font-medium">
            {t.platform.resetTitle}
          </h3>
          <form className="mt-2 space-y-3" onSubmit={submitReset}>
            <label className="block text-sm">
              {t.platform.colEmail}
              <select
                className={input}
                dir="ltr"
                value={resetEmail}
                onChange={(e) => setResetEmail(e.target.value)}
                required
              >
                {(admins ?? []).map((admin) => (
                  <option key={admin.user_id} value={admin.email}>
                    {admin.email}
                  </option>
                ))}
              </select>
            </label>
            <fieldset className="text-sm">
              <legend>{t.platform.resetMode}</legend>
              <label className="me-4 inline-flex items-center gap-1">
                <input
                  type="radio"
                  name="reset-mode"
                  checked={mode === "temporary"}
                  onChange={() => setMode("temporary")}
                />
                {t.platform.modeTemporary}
              </label>
              <label className="inline-flex items-center gap-1">
                <input
                  type="radio"
                  name="reset-mode"
                  checked={mode === "link"}
                  onChange={() => {
                    setMode("link");
                    setPassword("");
                  }}
                />
                {t.platform.modeLink}
              </label>
            </fieldset>
            {mode === "temporary" && (
              <div>
                <label className="block text-sm">
                  {t.platform.temporaryPassword}
                  <input
                    type="password"
                    dir="ltr"
                    autoComplete="new-password"
                    className={input}
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                  />
                </label>
                <p className="mt-1 text-xs text-slate-500">{t.platform.temporaryPasswordHelp}</p>
                <PasswordHints value={password} />
              </div>
            )}
            <button
              type="submit"
              disabled={busy || admins === null || admins.length === 0 || invalidPassword}
              className="rounded bg-blue-700 px-3 py-1.5 text-sm font-medium text-white hover:bg-blue-800 disabled:opacity-50"
            >
              {mode === "link" ? t.platform.issueLink : t.platform.setTemporary}
            </button>
          </form>
          {reset?.temporary_password && (
            <SecretOnce
              title={t.platform.generatedPasswordTitle}
              help={t.platform.generatedPasswordHelp}
              secret={reset.temporary_password}
            />
          )}
          {reset?.reset_url && (
            <SecretOnce
              title={t.platform.resetLinkTitle}
              help={`${t.platform.resetLinkHelp} ${
                reset.expires_at ? `${t.platform.expiresAt}: ${reset.expires_at}` : ""
              }`}
              secret={reset.reset_url}
            />
          )}
        </section>

        <section aria-labelledby="add-admin-h" className="rounded border border-slate-200 p-3">
          <h3 id="add-admin-h" className="font-medium">
            {t.platform.addAdminTitle}
          </h3>
          <p className="mt-1 text-sm text-slate-600">{t.platform.addAdminIntro}</p>
          <form className="mt-2 grid gap-3 md:grid-cols-2" onSubmit={submitAdd}>
            <label className="text-sm">
              {t.platform.colEmail}
              <input
                dir="ltr"
                type="email"
                required
                className={input}
                value={add.email}
                onChange={(e) => setAdd({ ...add, email: e.target.value })}
              />
            </label>
            <label className="text-sm">
              {t.platform.adminName}
              <input
                required
                maxLength={200}
                className={input}
                value={add.name}
                onChange={(e) => setAdd({ ...add, name: e.target.value })}
              />
            </label>
            <div className="md:col-span-2">
              <label className="block text-sm">
                {t.platform.adminPassword}
                <input
                  type="password"
                  dir="ltr"
                  autoComplete="new-password"
                  className={input}
                  value={add.password}
                  onChange={(e) => setAdd({ ...add, password: e.target.value })}
                />
              </label>
              <p className="mt-1 text-xs text-slate-500">{t.platform.adminPasswordHelp}</p>
              <PasswordHints value={add.password} />
            </div>
            <div className="md:col-span-2">
              <button
                type="submit"
                disabled={busy || invalidNewPassword}
                className="rounded bg-blue-700 px-3 py-1.5 text-sm font-medium text-white hover:bg-blue-800 disabled:opacity-50"
              >
                {t.platform.addAdmin}
              </button>
            </div>
          </form>
          {added?.initial_admin_password && (
            <SecretOnce
              title={t.platform.generatedPasswordTitle}
              help={t.platform.generatedPasswordHelp}
              secret={added.initial_admin_password}
            />
          )}
        </section>
      </div>
    </div>
  );
}

