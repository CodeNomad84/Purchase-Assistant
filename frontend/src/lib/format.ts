import type { Locale } from "./locale";
import type { Messages } from "./messages";
import type { DateFormat, NumberFormat } from "./settings";

const PERSIAN_DIGITS = "۰۱۲۳۴۵۶۷۸۹";

/** Display-only digit localisation; the value itself is never parsed as a float. */
export function localizeDigits(text: string, locale: Locale): string {
  return locale === "fa" ? text.replace(/\d/g, (d) => PERSIAN_DIGITS[Number(d)]) : text;
}

const SEPARATORS: Record<Exclude<NumberFormat, "locale">, { group: string; decimal: string }> = {
  western: { group: ",", decimal: "." },
  european: { group: ".", decimal: "," },
  persian: { group: "٬", decimal: "٫" },
};

/**
 * "1850000.0000" -> "1,850,000". String based: money never goes through float.
 * `numberFormat` is the organization's preference; "locale" follows the effective language.
 */
export function formatAmount(
  value: string,
  locale: Locale,
  numberFormat: NumberFormat = "locale",
): string {
  // Rejected rows carry the raw, unparsed cell text: show it exactly as read.
  if (!/^-?\d+(\.\d+)?$/.test(value)) return value;
  const style = numberFormat === "locale" ? (locale === "fa" ? "persian" : "western") : numberFormat;
  const { group, decimal } = SEPARATORS[style];
  const [whole, frac = ""] = value.split(".");
  const trimmed = frac.replace(/0+$/, "");
  const sign = whole.startsWith("-") ? "-" : "";
  const grouped = whole.replace("-", "").replace(/\B(?=(\d{3})+(?!\d))/g, group);
  const text = `${sign}${grouped}${trimmed ? decimal + trimmed : ""}`;
  return style === "persian" ? text.replace(/\d/g, (d) => PERSIAN_DIGITS[Number(d)]) : text;
}

export interface DateOptions {
  format: DateFormat;
  locale: Locale;
  timeZone: string;
  withTime?: boolean;
}

/** Display an instant in the organization's time zone and preferred date style. */
export function formatDate(value: string | Date, o: DateOptions): string {
  const date = typeof value === "string" ? new Date(value) : value;
  if (Number.isNaN(date.getTime())) return String(value);
  const time = o.withTime
    ? ({ hour: "2-digit", minute: "2-digit", hourCycle: "h23" } as const)
    : ({} as const);
  if (o.format === "persian") {
    return new Intl.DateTimeFormat("fa-IR-u-ca-persian", {
      timeZone: o.timeZone,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      ...time,
    }).format(date);
  }
  if (o.format === "locale") {
    return new Intl.DateTimeFormat(o.locale === "fa" ? "fa-IR-u-ca-gregory" : undefined, {
      timeZone: o.timeZone,
      dateStyle: "short",
      ...(o.withTime ? { timeStyle: "short" as const } : {}),
    }).format(date);
  }
  const parts = Object.fromEntries(
    new Intl.DateTimeFormat("en-US", {
      timeZone: o.timeZone,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      ...time,
    })
      .formatToParts(date)
      .map((p) => [p.type, p.value]),
  );
  const day = { iso: `${parts.year}-${parts.month}-${parts.day}`, dmy: `${parts.day}/${parts.month}/${parts.year}`, mdy: `${parts.month}/${parts.day}/${parts.year}` }[o.format];
  return o.withTime ? `${day} ${parts.hour}:${parts.minute}` : day;
}

/** Explicit label: Toman/Rial by name, any other currency by its ISO code. */
export function currencyLabel(code: string | null | undefined, t: Messages): string {
  if (!code) return "";
  return t.currencyLabels[code] ?? code;
}

const BYTE_UNITS = ["B", "KB", "MB", "GB", "TB"] as const;

/** Approval-sized file sizes, e.g. 1536 -> "1.5 KB"; digits follow the locale. */
export function formatBytes(bytes: number, locale: Locale): string {
  let value = Math.max(0, Math.trunc(bytes));
  let unit = 0;
  let text = `${value}`;
  while (value >= 1024 && unit < BYTE_UNITS.length - 1) {
    value /= 1024;
    unit += 1;
    text = (value < 10 ? value.toFixed(1) : `${Math.round(value)}`).replace(/\.0$/, "");
  }
  if (locale === "fa") text = text.replace(".", "٫");
  return `${localizeDigits(text, locale)} ${BYTE_UNITS[unit]}`;
}
