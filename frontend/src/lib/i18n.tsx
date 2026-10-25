"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { apiGet } from "./api";
import { DEFAULT_LOCALE, directionFor, parseLocale, resolveLocale, type Locale } from "./locale";
import { messages as en, type Messages } from "./messages";
import { messagesFa } from "./messages.fa";
import type { BusinessCapabilities, OrgSettingsOut } from "./settings";
import { useUser } from "./user";

const STORAGE_KEY = "ui-locale";

interface I18n {
  /** Effective language: personal choice, else organization setting, else English. */
  locale: Locale;
  dir: "rtl" | "ltr";
  t: Messages;
  /** Personal, persistent (this browser) language choice; null = follow the organization. */
  personal: Locale | null;
  setPersonal: (l: Locale | null) => void;
  /** Organization settings once loaded (null while loading or when the API is unreachable). */
  org: OrgSettingsOut | null;
  refreshOrg: () => void;
}

const I18nContext = createContext<I18n>({
  locale: DEFAULT_LOCALE,
  dir: directionFor(DEFAULT_LOCALE),
  t: en,
  personal: null,
  setPersonal: () => {},
  org: null,
  refreshOrg: () => {},
});

export function I18nProvider({ children }: { children: React.ReactNode }) {
  const { current } = useUser();
  const email = current?.email;
  const [personal, setPersonalState] = useState<Locale | null>(null);
  const [org, setOrg] = useState<OrgSettingsOut | null>(null);
  const [reload, setReload] = useState(0);

  useEffect(() => {
    try {
      setPersonalState(parseLocale(window.localStorage.getItem(STORAGE_KEY)));
    } catch {
      /* storage unavailable: follow the organization */
    }
  }, []);

  useEffect(() => {
    if (!email) return;
    let cancelled = false;
    apiGet<OrgSettingsOut>("/api/v1/organization/settings", email)
      .then((s) => !cancelled && setOrg(s))
      .catch(() => !cancelled && setOrg(null));
    return () => {
      cancelled = true;
    };
  }, [email, reload]);

  const locale = resolveLocale(personal, org?.settings.language);
  const dir = directionFor(locale);
  useEffect(() => {
    document.documentElement.lang = locale;
    document.documentElement.dir = dir;
  }, [locale, dir]);

  const setPersonal = useCallback((next: Locale | null) => {
    setPersonalState(next);
    try {
      if (next === null) window.localStorage.removeItem(STORAGE_KEY);
      else window.localStorage.setItem(STORAGE_KEY, next);
    } catch {
      /* non-essential convenience */
    }
  }, []);
  const refreshOrg = useCallback(() => setReload((n) => n + 1), []);

  const value = useMemo(
    () => ({ locale, dir, t: locale === "fa" ? messagesFa : en, personal, setPersonal, org, refreshOrg }),
    [locale, dir, personal, setPersonal, org, refreshOrg],
  );
  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
}

export const useI18n = () => useContext(I18nContext);

/**
 * The latest messages without being a render dependency. Data-loading effects use this for error
 * text so that a language change (e.g. the organization setting arriving after first paint)
 * re-renders the page but does NOT refetch its data.
 */
export function useMessagesRef(): { readonly current: Messages } {
  const { t } = useI18n();
  const ref = useRef(t);
  useEffect(() => {
    ref.current = t;
  }, [t]);
  return ref;
}

/** How future Sales/Procurement modules ask what the organization has enabled. */
export function useCapabilities(): BusinessCapabilities | null {
  return useI18n().org?.settings.business_capabilities ?? null;
}
