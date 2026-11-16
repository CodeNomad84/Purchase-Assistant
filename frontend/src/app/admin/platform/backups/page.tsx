"use client";

import { useCallback, useEffect, useState } from "react";
import { ApiError, apiGet, apiPost, type PlatformBackup } from "@/lib/api";
import { formatBytes, formatDate } from "@/lib/format";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { useUser } from "@/lib/user";
import { Alert, errorText } from "@/components/ui";

const BASE = "/api/v1/platform";

/**
 * Platform backups are written to the server's private volume and never streamed over HTTP, so
 * this page only lists and triggers them. The archive leaves the host through the operator's
 * infrastructure, not through the browser.
 */
export default function BackupsPage() {
  const { current, isPlatformAdmin } = useUser();
  const email = current?.email;
  const { t: m, locale, org } = useI18n();
  const mRef = useMessagesRef();
  const [rows, setRows] = useState<PlatformBackup[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [disabled, setDisabled] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const dateOptions = {
    format: org?.settings.date_format ?? "locale",
    locale,
    timeZone: org?.settings.time_zone ?? "UTC",
  } as const;

  const load = useCallback(() => {
    if (!email || !isPlatformAdmin) return;
    setError(null);
    apiGet<PlatformBackup[]>(`${BASE}/backups`, email)
      .then(setRows)
      .catch((e: unknown) => {
        setDisabled(e instanceof ApiError && e.code === "CAPABILITY_DISABLED");
        setError(errorText(e, mRef.current));
      });
  }, [email, isPlatformAdmin, mRef]);
  useEffect(load, [load]);

  async function trigger() {
    if (!email) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await apiPost<PlatformBackup>(`${BASE}/backups/trigger`, {}, email);
      setNotice(m.platform.backupCreated);
      load();
    } catch (e) {
      setDisabled(e instanceof ApiError && e.code === "CAPABILITY_DISABLED");
      setError(errorText(e, mRef.current));
    } finally {
      setBusy(false);
    }
  }

  if (!isPlatformAdmin) {
    return <Alert title={m.app.permissionDeniedTitle} message={m.app.permissionDeniedBody} />;
  }
  if (!email) return null;
  if (error && !rows) return <Alert title={m.platform.backupsLoadFailed} message={error} onRetry={load} />;
  if (!rows) return <p role="status">{m.platform.backupsLoading}</p>;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold">{m.platform.backupsTitle}</h1>
        <p className="mt-1 max-w-3xl text-sm text-slate-600">{m.platform.backupsIntro}</p>
      </div>
      {notice && (
        <p role="status" className="rounded border border-green-200 bg-green-50 p-3 text-sm text-green-900">
          {notice}
        </p>
      )}
      {error && (
        <p role="alert" data-testid="backups-error" className="rounded border border-red-200 bg-red-50 p-3 text-sm text-red-900">
          {error}
        </p>
      )}
      {disabled ? (
        <p className="rounded border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
          {m.platform.backupsDisabled}
        </p>
      ) : (
        <button
          type="button"
          disabled={busy}
          onClick={() => void trigger()}
          className="rounded bg-blue-700 px-4 py-2 text-sm font-medium text-white hover:bg-blue-800 disabled:opacity-50"
        >
          {busy ? m.platform.working : m.platform.triggerBackup}
        </button>
      )}
      <div className="overflow-x-auto rounded-lg border border-slate-200 bg-white">
        <table className="w-full text-sm" data-testid="backups-table">
          <thead className="bg-slate-50 text-xs uppercase text-slate-600">
            <tr>
              <th className="px-3 py-2 text-start">{m.platform.colFile}</th>
              <th className="px-3 py-2 text-start">{m.platform.colSize}</th>
              <th className="px-3 py-2 text-start">{m.platform.colCreated}</th>
            </tr>
          </thead>
          <tbody>
            {rows.length === 0 ? (
              <tr>
                <td colSpan={3} className="px-3 py-3 text-slate-600">
                  {m.platform.noBackups}
                </td>
              </tr>
            ) : (
              rows.map((row) => (
                <tr key={row.filename} className="border-t border-slate-100">
                  <td dir="ltr" className="px-3 py-2 text-start font-mono text-xs">
                    {row.filename}
                  </td>
                  <td className="px-3 py-2 tabular-nums">
                    {formatBytes(row.size_bytes, locale)}
                  </td>
                  <td className="px-3 py-2">
                    {formatDate(row.created_at, { ...dateOptions, withTime: true })}
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
