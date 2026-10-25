export type Locale = "fa" | "en";

/** International-first: English / LTR unless the organization or the user chooses otherwise. */
export const DEFAULT_LOCALE: Locale = "en";

export function directionFor(locale: Locale): "ltr" | "rtl" {
  return locale === "fa" ? "rtl" : "ltr";
}

export function parseLocale(value: unknown): Locale | null {
  return value === "en" || value === "fa" ? value : null;
}

/**
 * Single source of truth for the effective UI language:
 *   personal choice (per browser, persistent)  >  organization setting  >  built-in default.
 * `null` as the personal choice means "use the organization default".
 */
export function resolveLocale(personal: Locale | null, organization: Locale | null | undefined): Locale {
  return personal ?? organization ?? DEFAULT_LOCALE;
}
