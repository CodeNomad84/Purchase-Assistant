import type { Locale } from "./locale";

export type OperatingProfile = "international" | "iran" | "custom";
export type DateFormat = "locale" | "iso" | "dmy" | "mdy" | "persian";
export type NumberFormat = "locale" | "western" | "european" | "persian";

export interface BusinessCapabilities {
  sales_enabled: boolean;
  procurement_enabled: boolean;
}

export interface OrgSettings {
  schema_version: 1;
  operating_profile: OperatingProfile;
  language: Locale;
  region: string;
  time_zone: string;
  default_currency: string;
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

/**
 * Fill the form from a profile's defaults. Two things are deliberately NOT taken from the profile
 * unless asked: the currency (switching profile must never change it implicitly) and the
 * business capabilities (a profile is about locale conventions, not about enabled modules).
 */
export function applyPreset(
  current: OrgSettings,
  preset: OrgSettings,
  options: { applyCurrency: boolean },
): OrgSettings {
  return {
    ...preset,
    default_currency: options.applyCurrency ? preset.default_currency : current.default_currency,
    business_capabilities: { ...current.business_capabilities },
  };
}

export function sameSettings(a: OrgSettings, b: OrgSettings): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}
