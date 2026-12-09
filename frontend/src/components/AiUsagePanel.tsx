"use client";

import { useCallback, useEffect, useState } from "react";
import { apiGet, apiPut, type AiByokUpdate, type AiUsage } from "@/lib/api";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { localizeDigits } from "@/lib/format";
import { Alert, errorText } from "@/components/ui";

const URL = "/api/v1/organization/ai";

/**
 * Token meter plus the write-only BYOK form. The API never returns a key, so the field is always
 * empty: leaving it blank keeps the stored one and "remove" explicitly deletes it.
 */
export function AiUsagePanel({ email, canEdit }: { email: string; canEdit: boolean }) {
  const { t, locale } = useI18n();
  const m = t.settings.ai;
  const messagesRef = useMessagesRef();
  const num = (value: number | null) =>
    value === null ? "—" : localizeDigits(value.toLocaleString(locale), locale);
  const [usage, setUsage] = useState<AiUsage | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  const [enabled, setEnabled] = useState(false);
  const [apiBase, setApiBase] = useState("");
  const [model, setModel] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [removeKey, setRemoveKey] = useState(false);

  const load = useCallback(() => {
    setError(null);
    apiGet<AiUsage>(URL, email)
      .then((out) => {
        setUsage(out);
        setEnabled(out.byok_enabled);
        setApiBase(out.byok_api_base ?? "");
        setModel(out.byok_model ?? "");
        setApiKey("");
        setRemoveKey(false);
      })
      .catch((e: unknown) => setError(errorText(e, messagesRef.current)));
  }, [email, messagesRef]);
  useEffect(load, [load]);

  async function save() {
    setBusy(true);
    setError(null);
    setSaved(false);
    try {
      const body: AiByokUpdate = {
        enabled,
        api_base: apiBase.trim() || null,
        model: model.trim() || null,
      };
      if (apiKey.trim()) body.api_key = apiKey.trim();
      else if (removeKey) body.api_key = "";
      const out = await apiPut<AiUsage>(URL, body, email);
      setUsage(out);
      setEnabled(out.byok_enabled);
      setApiBase(out.byok_api_base ?? "");
      setModel(out.byok_model ?? "");
      setApiKey("");
      setRemoveKey(false);
      setSaved(true);
    } catch (e) {
      setError(errorText(e, messagesRef.current));
    } finally {
      setBusy(false);
    }
  }

  if (!usage && error) return <Alert title={m.loadFailed} message={error} onRetry={load} />;
  if (!usage) return <p role="status">{m.loading}</p>;
  const input =
    "mt-1 w-full rounded border border-slate-300 bg-white px-2 py-1.5 text-start disabled:bg-slate-100";

  return (
    <section aria-labelledby="ai-usage" className="space-y-4 rounded-lg border border-slate-200 bg-white p-4 text-sm">
      <div>
        <h2 id="ai-usage" className="font-semibold">{m.title}</h2>
        <p className="mt-1 max-w-3xl text-xs text-slate-600">{m.intro}</p>
      </div>

      <dl className="grid gap-3 sm:grid-cols-4">
        <div>
          <dt className="text-slate-500">{m.used}</dt>
          <dd className="tabular-nums">{num(usage.used_tokens)}</dd>
        </div>
        <div>
          <dt className="text-slate-500">{m.quota}</dt>
          <dd className="tabular-nums">{usage.quota_tokens === null ? m.unlimited : num(usage.quota_tokens)}</dd>
        </div>
        <div>
          <dt className="text-slate-500">{m.remaining}</dt>
          <dd className="tabular-nums">{usage.quota_tokens === null ? m.unlimited : num(usage.remaining_tokens)}</dd>
        </div>
        <div>
          <dt className="text-slate-500">{m.source}</dt>
          <dd>{m.sources[usage.key_source]}</dd>
        </div>
      </dl>
      {usage.percent_used !== null && (
        <div>
          <div
            role="progressbar"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={Math.round(usage.percent_used)}
            aria-label={m.progress}
            className="h-2 overflow-hidden rounded bg-slate-200"
          >
            <div className="h-full bg-blue-700" style={{ width: `${usage.percent_used}%` }} />
          </div>
          <p className="mt-1 text-xs text-slate-600">{m.percentUsed(num(usage.percent_used))}</p>
        </div>
      )}
      <p className="text-xs text-slate-600">
        {usage.platform_configured ? m.platformConfigured : m.platformMissing}
      </p>
      {usage.month_start && (
        <p className="text-xs text-slate-500">
          {m.monthSince(new Date(usage.month_start).toLocaleDateString(locale))}
        </p>
      )}

      <form
        className="space-y-3 border-t border-slate-200 pt-4"
        onSubmit={(e) => {
          e.preventDefault();
          void save();
        }}
      >
        <div>
          <h3 className="font-medium">{m.byokTitle}</h3>
          <p className="mt-1 text-xs text-slate-600">{m.byokIntro}</p>
        </div>
        {!usage.encryption_available && (
          <p role="note" className="rounded border border-amber-200 bg-amber-50 p-2 text-xs text-amber-900">
            {m.encryptionMissing}
          </p>
        )}
        {saved && (
          <p role="status" className="rounded border border-green-200 bg-green-50 p-2 text-xs text-green-900">
            {m.saved}
          </p>
        )}
        {error && <Alert title={m.saveFailed} message={error} />}
        <fieldset disabled={!canEdit || busy} className="space-y-3">
          <label className="flex items-center gap-2">
            <input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} />
            {m.enabled}
          </label>
          <p className="text-xs text-slate-600">
            {usage.byok_configured
              ? usage.byok_updated_at
                ? m.storedKey(new Date(usage.byok_updated_at).toLocaleDateString(locale))
                : m.storedKey(null)
              : m.noKeyStored}
          </p>
          <label className="block">
            {m.apiBase}
            <input
              dir="ltr"
              className={input}
              value={apiBase}
              placeholder="https://api.openai.com/v1"
              onChange={(e) => setApiBase(e.target.value)}
            />
          </label>
          <p className="text-xs text-slate-600">{m.apiBaseHint}</p>
          <label className="block">
            {m.model}
            <input
              dir="ltr"
              className={input}
              value={model}
              placeholder="gpt-4o-mini"
              onChange={(e) => setModel(e.target.value)}
            />
          </label>
          <p className="text-xs text-slate-600">{m.modelHint}</p>
          <label className="block">
            {m.apiKey}
            <input
              type="password"
              dir="ltr"
              autoComplete="off"
              className={input}
              value={apiKey}
              disabled={!usage.encryption_available}
              onChange={(e) => {
                setApiKey(e.target.value);
                if (e.target.value) setRemoveKey(false);
              }}
            />
          </label>
          <p className="text-xs text-slate-600">{m.apiKeyHint}</p>
          {usage.byok_configured && (
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={removeKey}
                onChange={(e) => {
                  setRemoveKey(e.target.checked);
                  if (e.target.checked) setApiKey("");
                }}
              />
              {m.removeKey}
            </label>
          )}
          {!canEdit && <p className="text-xs text-amber-900">{m.readOnly}</p>}
          <button
            type="submit"
            disabled={!canEdit || busy}
            className="rounded bg-blue-700 px-4 py-2 font-medium text-white disabled:opacity-50"
          >
            {busy ? m.saving : m.save}
          </button>
        </fieldset>
      </form>
    </section>
  );
}
