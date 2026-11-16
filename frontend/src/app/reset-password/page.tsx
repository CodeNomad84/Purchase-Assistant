"use client";

import { Suspense, useEffect, useState } from "react";
import { useSearchParams } from "next/navigation";
import { apiGet, apiPostNoUser, type ResetTokenInfo } from "@/lib/api";
import { passwordIssues } from "@/lib/password";
import { loginUrl } from "@/lib/user";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { PasswordHints, errorText } from "@/components/ui";

const input = "mt-1 w-full rounded border border-slate-300 bg-white px-2 py-1.5";

/**
 * Public page for a single-use reset link. The token is the credential, so the request is made
 * without a session; the API deletes every session of the account when the token is redeemed.
 */
function ResetForm() {
  const params = useSearchParams();
  const token = params.get("token") ?? "";
  const { t: m } = useI18n();
  const mRef = useMessagesRef();
  const [info, setInfo] = useState<ResetTokenInfo | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);

  useEffect(() => {
    if (token.length < 20) {
      setInfo({ valid: false, email: null, expires_at: null });
      return;
    }
    apiGet<ResetTokenInfo>(`/api/v1/auth/password-reset?token=${encodeURIComponent(token)}`)
      .then(setInfo)
      .catch((e: unknown) => setLoadError(errorText(e, mRef.current)));
  }, [token, mRef]);

  const mismatch = confirm !== "" && confirm !== password;
  const policyFailed = password !== "" && passwordIssues(password).length > 0;

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (mismatch || busy) return;
    setBusy(true);
    setError(null);
    try {
      await apiPostNoUser("/api/v1/auth/password-reset", { token, password });
      setDone(true);
      setPassword("");
      setConfirm("");
    } catch (e) {
      setError(errorText(e, mRef.current));
    } finally {
      setBusy(false);
    }
  }

  if (loadError) return <p role="alert" className="text-sm text-red-800">{loadError}</p>;
  if (!info) return <p role="status">{m.passwordReset.checking}</p>;
  if (done) {
    return (
      <div className="space-y-3">
        <h1 className="text-xl font-semibold">{m.passwordReset.successTitle}</h1>
        <p className="text-sm text-slate-700">{m.passwordReset.success}</p>
        <a href={loginUrl("/")} className="inline-block rounded bg-blue-700 px-4 py-2 text-sm text-white">
          {m.passwordReset.signIn}
        </a>
      </div>
    );
  }
  if (!info.valid) {
    return (
      <div className="space-y-2">
        <h1 className="text-xl font-semibold">{m.passwordReset.invalidTitle}</h1>
        <p className="text-sm text-slate-700">{m.passwordReset.invalid}</p>
      </div>
    );
  }

  return (
    <form className="space-y-4" onSubmit={(e) => void submit(e)}>
      <div>
        <h1 className="text-xl font-semibold">{m.passwordReset.title}</h1>
        <p className="mt-1 text-sm text-slate-700">
          {info.email
            ? m.passwordReset.introFor.replace("{email}", info.email)
            : m.passwordReset.intro}
        </p>
        {info.expires_at && (
          <p className="mt-1 text-xs text-slate-500">
            {m.passwordReset.expiresAt}: <span dir="ltr">{info.expires_at}</span>
          </p>
        )}
      </div>
      {error && (
        <p role="alert" className="rounded border border-red-200 bg-red-50 p-2 text-sm text-red-900">
          {error}
        </p>
      )}
      <div>
        <label className="block text-sm">
          {m.passwordReset.newPassword}
          <input
            type="password"
            dir="ltr"
            required
            autoComplete="new-password"
            className={input}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        </label>
        <PasswordHints value={password} />
      </div>
      <div>
        <label className="block text-sm">
          {m.passwordReset.confirmPassword}
          <input
            type="password"
            dir="ltr"
            required
            autoComplete="new-password"
            className={input}
            value={confirm}
            onChange={(e) => setConfirm(e.target.value)}
          />
        </label>
        {mismatch && <p className="mt-1 text-xs text-red-700">{m.passwordReset.mismatch}</p>}
      </div>
      {policyFailed && (
        <p className="text-xs text-red-700">{m.passwordReset.policyViolated}</p>
      )}
      <button
        type="submit"
        disabled={busy || mismatch}
        className="rounded bg-blue-700 px-4 py-2 text-sm font-medium text-white hover:bg-blue-800 disabled:opacity-50"
      >
        {busy ? m.passwordReset.working : m.passwordReset.submit}
      </button>
    </form>
  );
}

export default function ResetPasswordPage() {
  const { t: m } = useI18n();
  return (
    <main className="mx-auto flex min-h-screen max-w-md flex-col justify-center p-6">
      <Suspense fallback={<p role="status">{m.passwordReset.checking}</p>}>
        <ResetForm />
      </Suspense>
    </main>
  );
}
