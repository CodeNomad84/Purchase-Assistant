"use client";

import { useCallback, useEffect, useState } from "react";
import { apiDelete, apiGet, apiPost, type Passkey } from "@/lib/api";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { errorText } from "@/components/ui";
import {
  createPasskey,
  PasskeyError,
  passkeysSupported,
  type PasskeyOptions,
  type RegistrationOptions,
} from "@/lib/webauthn";

/**
 * The caller's own passkeys. A credential is created by the browser (never by this application)
 * and the server stores only the public key, so nothing secret crosses this screen.
 */
export function PasskeyPanel({ email }: { email: string }) {
  const { t, locale } = useI18n();
  const m = t.settings.passkeys;
  const messagesRef = useMessagesRef();
  const [rows, setRows] = useState<Passkey[] | null>(null);
  const [label, setLabel] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [status, setStatus] = useState<string | null>(null);
  const supported = passkeysSupported();

  const load = useCallback(() => {
    setError(null);
    apiGet<Passkey[]>("/api/v1/auth/passkeys", email)
      .then(setRows)
      .catch((e: unknown) => setError(errorText(e, messagesRef.current)));
  }, [email, messagesRef]);
  useEffect(load, [load]);

  function describe(e: unknown): string {
    if (e instanceof PasskeyError) {
      return e.kind === "cancelled"
        ? m.errors.cancelled
        : e.kind === "unsupported"
          ? m.errors.unsupported
          : m.errors.failed;
    }
    return errorText(e, messagesRef.current);
  }

  async function add() {
    setBusy(true);
    setError(null);
    setStatus(null);
    try {
      const start = await apiPost<PasskeyOptions>("/api/v1/auth/passkeys/register/options", {}, email);
      const credential = await createPasskey(start.options as unknown as RegistrationOptions);
      const row = await apiPost<Passkey>(
        "/api/v1/auth/passkeys/register",
        {
          challenge_id: start.challenge_id,
          credential,
          ...(label.trim() ? { label: label.trim() } : {}),
        },
        email,
      );
      setRows((prev) => [row, ...(prev ?? [])]);
      setLabel("");
      setStatus(m.added);
    } catch (e) {
      setError(describe(e));
    } finally {
      setBusy(false);
    }
  }

  async function remove(row: Passkey) {
    if (!window.confirm(m.deleteConfirm(row.label))) return;
    setBusy(true);
    setError(null);
    setStatus(null);
    try {
      await apiDelete(`/api/v1/auth/passkeys/${row.id}`, email);
      setRows((prev) => (prev ?? []).filter((item) => item.id !== row.id));
      setStatus(m.removed);
    } catch (e) {
      setError(errorText(e, messagesRef.current));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section aria-labelledby="passkeys" className="space-y-3 rounded-lg border border-slate-200 bg-white p-4 text-sm">
      <div>
        <h2 id="passkeys" className="font-semibold">{m.title}</h2>
        <p className="mt-1 max-w-3xl text-xs text-slate-600">{m.intro}</p>
      </div>
      {!supported && (
        <p role="note" className="rounded border border-amber-200 bg-amber-50 p-2 text-xs text-amber-900">
          {m.unsupported}
        </p>
      )}
      {status && <p role="status" className="text-xs text-green-800">{status}</p>}
      {error && <p role="alert" className="rounded border border-red-200 bg-red-50 p-2 text-xs text-red-800">{error}</p>}
      {rows === null ? (
        <p role="status">{m.loading}</p>
      ) : rows.length === 0 ? (
        <p className="text-xs text-slate-600">{m.none}</p>
      ) : (
        <ul className="divide-y divide-slate-100 rounded border border-slate-200">
          {rows.map((row) => (
            <li key={row.id} className="flex flex-wrap items-center justify-between gap-2 px-3 py-2">
              <div>
                <div className="font-medium">{row.label}</div>
                <div className="text-xs text-slate-600">
                  {m.created(new Date(row.created_at).toLocaleDateString(locale))}
                  {" · "}
                  {row.last_used_at
                    ? m.lastUsed(new Date(row.last_used_at).toLocaleDateString(locale))
                    : m.neverUsed}
                </div>
              </div>
              <button
                type="button"
                disabled={busy}
                onClick={() => void remove(row)}
                className="rounded border border-red-700 px-3 py-1 text-xs text-red-800 disabled:opacity-50"
              >
                {m.remove}
              </button>
            </li>
          ))}
        </ul>
      )}
      {supported && (
        <form
          className="flex flex-wrap items-end gap-3 border-t border-slate-200 pt-3"
          onSubmit={(e) => {
            e.preventDefault();
            void add();
          }}
        >
          <label className="block text-sm">
            {m.label}
            <input
              className="mt-1 rounded border border-slate-300 px-2 py-1.5"
              value={label}
              maxLength={100}
              placeholder={m.labelPlaceholder}
              onChange={(e) => setLabel(e.target.value)}
            />
          </label>
          <button
            type="submit"
            disabled={busy}
            className="rounded bg-blue-700 px-4 py-2 text-sm font-medium text-white disabled:opacity-50"
          >
            {busy ? m.adding : m.add}
          </button>
        </form>
      )}
    </section>
  );
}
