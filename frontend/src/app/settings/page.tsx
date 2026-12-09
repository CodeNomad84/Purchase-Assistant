"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { ApiError, apiGet, apiPut, type Me } from "@/lib/api";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { localizeDigits } from "@/lib/format";
import {
  applyPreset,
  profilesOf,
  sameSettings,
  usesIranianProfile,
  type DateFormat,
  type NumberFormat,
  type OperatingProfile,
  type OrgSettings,
  type OrgSettingsOut,
  type PresetsOut,
  type PriceDenomination,
} from "@/lib/settings";
import { useUser } from "@/lib/user";
import { Alert, errorText } from "@/components/ui";
import { AiUsagePanel } from "@/components/AiUsagePanel";
import { PasskeyPanel } from "@/components/PasskeyPanel";

const CONFIGURE = "organization.configure";
const PROFILES: OperatingProfile[] = ["international", "iran", "iran_retail", "custom"];
const DENOMINATIONS: PriceDenomination[] = ["currency", "toman"];
const DATE_FORMATS: DateFormat[] = ["locale", "iso", "dmy", "mdy", "persian"];
const NUMBER_FORMATS: NumberFormat[] = ["locale", "western", "european", "persian"];

function timeZones(): string[] {
  try {
    return (Intl as unknown as { supportedValuesOf: (k: string) => string[] }).supportedValuesOf("timeZone");
  } catch {
    return ["UTC"];
  }
}

export default function SettingsPage() {
  const { current } = useUser();
  const email = current?.email;
  const { refreshOrg, t, locale } = useI18n();
  const messagesRef = useMessagesRef();
  const s = t.settings;
  const num = (value: number) => localizeDigits(String(value), locale);
  const [server, setServer] = useState<OrgSettingsOut | null>(null);
  const [draft, setDraft] = useState<OrgSettings | null>(null);
  const [presets, setPresets] = useState<PresetsOut["presets"] | null>(null);
  const [canEdit, setCanEdit] = useState(false);
  const [applyCurrency, setApplyCurrency] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [conflict, setConflict] = useState(false);
  const [saved, setSaved] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const zones = useMemo(timeZones, []);

  const load = useCallback(() => {
    if (!email) return;
    setError(null);
    setConflict(false);
    Promise.all([
      apiGet<OrgSettingsOut>("/api/v1/organization/settings", email),
      apiGet<PresetsOut>("/api/v1/organization/settings/presets", email),
      apiGet<Me>("/api/v1/me", email),
    ])
      .then(([out, pr, me]) => {
        setServer(out);
        setDraft(out.settings);
        setPresets(pr.presets);
        setCanEdit(me.permissions.includes(CONFIGURE));
      })
      .catch((e: unknown) => setError(errorText(e, messagesRef.current)));
  }, [email, messagesRef]);
  useEffect(load, [load]);

  if (error && !draft) return <Alert title={s.loadFailed} message={error} onRetry={load} />;
  if (!draft || !server) return <p role="status">{s.loading}</p>;

  const set = <K extends keyof OrgSettings>(key: K, value: OrgSettings[K]) => {
    setSaved(null);
    setDraft({ ...draft, [key]: value });
  };
  // Both profile slots are one decision: a duplicate or Toman-without-Iran would be rejected.
  const setProfiles = (primary: OperatingProfile, second: OperatingProfile | null) => {
    setSaved(null);
    const next: OrgSettings = {
      ...draft,
      operating_profile: primary,
      second_profile: second === primary ? null : second,
    };
    setDraft(usesIranianProfile(next) ? next : { ...next, price_denomination: "currency" });
  };
  const dirty = !sameSettings(draft, server.settings);
  const direction = draft.language === "fa" ? "rtl" : "ltr";
  const iranian = usesIranianProfile(draft);

  async function save() {
    if (!email || !draft || !server) return;
    setBusy(true);
    setError(null);
    setConflict(false);
    try {
      const out = await apiPut<OrgSettingsOut>(
        "/api/v1/organization/settings",
        { expected_version: server.version, settings: draft },
        email,
      );
      setServer(out);
      setDraft(out.settings);
      setSaved(out.version);
      refreshOrg();
    } catch (e) {
      if (e instanceof ApiError && e.code === "SETTINGS_CONFLICT") setConflict(true);
      else setError(errorText(e, messagesRef.current));
    } finally {
      setBusy(false);
    }
  }

  const input = "mt-1 w-full rounded border border-slate-300 bg-white px-2 py-1.5 text-start disabled:bg-slate-100";
  return (
    <div className="space-y-6 text-start">
      <div>
        <h1 className="text-2xl font-semibold">{s.title}</h1>
        <p className="mt-1 max-w-3xl text-sm text-slate-600">{s.intro}</p>
      </div>
      {!canEdit && (
        <p role="note" className="rounded border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
          {s.readOnly}
        </p>
      )}
      {saved !== null && (
        <p role="status" className="rounded border border-green-200 bg-green-50 p-3 text-sm text-green-900">
          {s.saved} ({s.version}: {num(saved)})
        </p>
      )}
      {conflict && (
        <div role="alert" className="rounded border border-red-200 bg-red-50 p-3 text-sm text-red-900">
          <p>{s.conflict}</p>
          <button type="button" onClick={load} className="mt-2 rounded border border-red-700 px-3 py-1">
            {s.reload}
          </button>
        </div>
      )}
      {error && <Alert title={s.saveFailed} message={error} />}

      <form
        onSubmit={(e) => {
          e.preventDefault();
          void save();
        }}
        className="space-y-6"
      >
        <fieldset disabled={!canEdit || busy} className="space-y-6">
          <section className="space-y-3 rounded-lg border border-slate-200 bg-white p-4">
            <label className="block text-sm">
              {s.profile}
              <select
                className={input}
                value={draft.operating_profile}
                onChange={(e) =>
                  setProfiles(e.target.value as OperatingProfile, draft.second_profile)
                }
              >
                {PROFILES.map((p) => (
                  <option key={p} value={p}>{s.profiles[p]}</option>
                ))}
              </select>
            </label>
            <label className="block text-sm">
              {s.secondProfile}
              <select
                className={input}
                value={draft.second_profile ?? ""}
                onChange={(e) =>
                  setProfiles(
                    draft.operating_profile,
                    e.target.value === "" ? null : (e.target.value as OperatingProfile),
                  )
                }
              >
                <option value="">{s.noSecondProfile}</option>
                {PROFILES.filter((p) => p !== draft.operating_profile && p !== "custom").map((p) => (
                  <option key={p} value={p}>{s.profiles[p]}</option>
                ))}
              </select>
            </label>
            <p className="text-xs text-slate-600">
              {s.profileRule} ({s.activeProfiles}: {profilesOf(draft).map((p) => s.profiles[p]).join(" + ")})
            </p>
            <label className="block text-sm">
              {s.priceDenomination}
              <select
                className={input}
                value={draft.price_denomination}
                disabled={!iranian}
                onChange={(e) => set("price_denomination", e.target.value as PriceDenomination)}
              >
                {DENOMINATIONS.map((d) => (
                  <option key={d} value={d}>{s.denominations[d]}</option>
                ))}
              </select>
            </label>
            <p className="text-xs text-slate-600">{s.denominationHint}</p>
            <div className="flex flex-wrap items-center gap-3 text-sm">
              <button
                type="button"
                className="rounded border border-slate-400 px-3 py-1.5"
                onClick={() => {
                  if (!presets) return;
                  setSaved(null);
                  setDraft(applyPreset(draft, presets[draft.operating_profile], { applyCurrency }));
                }}
              >
                {s.applyProfile}
              </button>
              <label className="flex items-center gap-2">
                <input type="checkbox" checked={applyCurrency} onChange={(e) => setApplyCurrency(e.target.checked)} />
                {s.applyCurrency}
              </label>
            </div>
            <p className="text-xs text-slate-600">{s.applyHint}</p>
          </section>

          <section className="grid gap-4 rounded-lg border border-slate-200 bg-white p-4 sm:grid-cols-2">
            <label className="block text-sm">
              {s.language}
              <select className={input} value={draft.language} onChange={(e) => set("language", e.target.value === "fa" ? "fa" : "en")}>
                {Object.entries(s.languages).map(([k, v]) => (
                  <option key={k} value={k}>{v}</option>
                ))}
              </select>
            </label>
            <div className="text-sm">
              <span className="block">{s.direction}</span>
              <span className="mt-1 block rounded bg-slate-50 px-2 py-1.5">{s.directions[direction]}</span>
            </div>
            <p className="text-xs text-slate-600 sm:col-span-2">{s.languageRule}</p>
            <label className="block text-sm">
              {s.region}
              <input dir="ltr" className={input} value={draft.region} maxLength={2} onChange={(e) => set("region", e.target.value)} />
            </label>
            <label className="block text-sm">
              {s.timeZone}
              <input dir="ltr" className={input} list="time-zones" value={draft.time_zone} onChange={(e) => set("time_zone", e.target.value)} />
              <datalist id="time-zones">
                {zones.map((z) => (<option key={z} value={z} />))}
              </datalist>
            </label>
            <label className="block text-sm">
              {s.currency}
              <input dir="ltr" className={input} value={draft.default_currency} maxLength={3} onChange={(e) => set("default_currency", e.target.value)} />
            </label>
            <p className="self-end text-xs text-slate-600">{s.currencyHint}</p>
            <label className="block text-sm">
              {s.dateFormat}
              <select className={input} value={draft.date_format} onChange={(e) => set("date_format", e.target.value as DateFormat)}>
                {DATE_FORMATS.map((f) => (<option key={f} value={f}>{s.dateFormats[f]}</option>))}
              </select>
            </label>
            <label className="block text-sm">
              {s.numberFormat}
              <select className={input} value={draft.number_format} onChange={(e) => set("number_format", e.target.value as NumberFormat)}>
                {NUMBER_FORMATS.map((f) => (<option key={f} value={f}>{s.numberFormats[f]}</option>))}
              </select>
            </label>
          </section>

          <section className="rounded-lg border border-slate-200 bg-white p-4 text-sm">
            <h2 className="font-semibold">{s.capabilities}</h2>
            <div className="mt-2 flex flex-wrap gap-6">
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={draft.business_capabilities.sales_enabled}
                  onChange={(e) => set("business_capabilities", { ...draft.business_capabilities, sales_enabled: e.target.checked })}
                />
                {s.sales}
              </label>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={draft.business_capabilities.procurement_enabled}
                  onChange={(e) => set("business_capabilities", { ...draft.business_capabilities, procurement_enabled: e.target.checked })}
                />
                {s.procurement}
              </label>
            </div>
            <p className="mt-2 text-xs text-slate-600">{s.capabilitiesHint}</p>
          </section>
        </fieldset>

        <div className="flex flex-wrap items-center gap-4">
          <button
            type="submit"
            disabled={!canEdit || busy || !dirty}
            className="rounded bg-blue-700 px-4 py-2 text-sm font-medium text-white disabled:opacity-50"
          >
            {busy ? s.saving : s.save}
          </button>
          <span className="text-sm text-slate-600">{s.version}: {num(server.version)}</span>
        </div>
      </form>

      {email && (
        <>
          <AiUsagePanel email={email} canEdit={canEdit} />
          <PasskeyPanel email={email} />
        </>
      )}
    </div>
  );
}
