import type { Locale } from "./locale";

export type OperatingProfile = "international" | "iran" | "iran_retail" | "custom";
export type DateFormat = "locale" | "iso" | "dmy" | "mdy" | "persian";
export type NumberFormat = "locale" | "western" | "european" | "persian";
/** Display only: Toman is IRR / 10. The stored amount and its ISO currency never change. */
export type PriceDenomination = "currency" | "toman";

export interface BusinessCapabilities {
  sales_enabled: boolean;
  procurement_enabled: boolean;
}

export interface OrgSettings {
  schema_version: 1;
  operating_profile: OperatingProfile;
  /** The second business line this organization runs, if any (e.g. Iranian retail). */
  second_profile: OperatingProfile | null;
  language: Locale;
  region: string;
  time_zone: string;
  default_currency: string;
  price_denomination: PriceDenomination;
  date_format: DateFormat;
  number_format: NumberFormat;
  business_capabilities: BusinessCapabilities;
}

export interface OrgSettingsOut {
  settings: OrgSettings;
  version: number;
  direction: "ltr" | "rtl";
  updated_at: string;
}

export interface PresetsOut {
  presets: Record<OperatingProfile, OrgSettings>;
}

const IRANIAN: OperatingProfile[] = ["iran", "iran_retail"];

/** Every business line the organization runs, primary first. */
export function profilesOf(settings: OrgSettings): OperatingProfile[] {
  return settings.second_profile
    ? [settings.operating_profile, settings.second_profile]
    : [settings.operating_profile];
}

export function usesIranianProfile(settings: OrgSettings): boolean {
  return profilesOf(settings).some((p) => IRANIAN.includes(p));
}

/**
 * Fill the form from a profile's defaults. Two things are deliberately NOT taken from the profile
 * unless asked: the currency (switching profile must never change it implicitly) and the
 * business capabilities (a profile is about locale conventions, not about enabled modules).
 *
 * The second business line is kept too - dropping it on every preset click would lose a business
 * decision - except when it would collide with the new primary profile. Toman display survives
 * only while an Iranian profile is still in play; the server rejects the combination otherwise.
 */
export function applyPreset(
  current: OrgSettings,
  preset: OrgSettings,
  options: { applyCurrency: boolean },
): OrgSettings {
  const second =
    current.second_profile === preset.operating_profile ? null : current.second_profile;
  const merged: OrgSettings = {
    ...preset,
    second_profile: second,
    default_currency: options.applyCurrency ? preset.default_currency : current.default_currency,
    price_denomination: current.price_denomination,
    business_capabilities: { ...current.business_capabilities },
  };
  return usesIranianProfile(merged) ? merged : { ...merged, price_denomination: "currency" };
}

export function sameSettings(a: OrgSettings, b: OrgSettings): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}
