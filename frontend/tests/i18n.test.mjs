// Dependency-free tests for the pure localization modules. TypeScript (already a dev dependency)
// transpiles them on the fly; React-dependent code is not exercised here.
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import ts from "typescript";

const lib = fileURLToPath(new URL("../src/lib/", import.meta.url));
const out = mkdtempSync(join(tmpdir(), "i18n-test-"));
for (const name of ["locale", "messages", "messages.fa", "format", "settings"]) {
  const source = readFileSync(join(lib, `${name}.ts`), "utf8");
  const js = ts
    .transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } })
    .outputText.replace(/from "\.\/([\w.]+)"/g, 'from "./$1.mjs"');
  writeFileSync(join(out, `${name}.mjs`), js);
}
const load = (name) => import(pathToFileURL(join(out, `${name}.mjs`)).href);
const { DEFAULT_LOCALE, directionFor, resolveLocale, parseLocale } = await load("locale");
const { applyPreset, sameSettings } = await load("settings");
const { messages: en } = await load("messages");
const { messagesFa: fa } = await load("messages.fa");
const { formatAmount, formatBytes, formatDate, currencyLabel, localizeDigits } = await load("format");

function shape(value) {
  if (Array.isArray(value)) return `array(${value.length})`;
  if (value && typeof value === "object") {
    return Object.fromEntries(Object.keys(value).sort().map((k) => [k, shape(value[k])]));
  }
  return typeof value;
}

test("the default locale is English, left-to-right", () => {
  assert.equal(DEFAULT_LOCALE, "en");
  assert.equal(directionFor(DEFAULT_LOCALE), "ltr");
  assert.equal(en.nav.upload, "Upload & import");
});

test("Persian stays available and right-to-left", () => {
  assert.equal(directionFor("fa"), "rtl");
  assert.equal(fa.nav.catalog, "کاتالوگ محصولات");
  assert.equal(fa.dashboard.title, "داشبورد");
  assert.equal(fa.discovery.title, "کشف تأمین‌کننده و موجودی");
  assert.equal(fa.history.title, "تاریخچهٔ جست‌وجو");
  assert.equal(fa.settings.title, "تنظیمات سازمان");
});

test("every UI message section keeps the same shape in English and Persian", () => {
  for (const section of ["app", "nav", "dashboard", "assistant", "discovery", "history", "settings", "time", "upload", "catalog", "errors", "admin", "platform", "passwordPolicy", "passwordReset", "comparison", "review", "quotations", "rfqs", "customers", "salesRequests", "customerQuotes"]) {
    // upload.issues / upload.flags are intentionally empty in English (server text is English).
    const strip = (o) => Object.fromEntries(Object.entries(o).filter(([k]) => k !== "issues" && k !== "flags"));
    // quotations.imp.issues: same convention (English falls back to the server's English text).
    const noImpIssues = (q) => ({ ...q, imp: strip(q.imp) });
    const [a, b] =
      section === "upload"
        ? [strip(fa.upload), strip(en.upload)]
        : section === "quotations"
          ? [noImpIssues(fa.quotations), noImpIssues(en.quotations)]
          : [fa[section], en[section]];
    assert.deepEqual(shape(a), shape(b), `section ${section}`);
  }
  assert.deepEqual(Object.keys(fa.upload.counts), Object.keys(en.upload.counts));
  assert.deepEqual(Object.keys(fa.upload.rowStatus), Object.keys(en.upload.rowStatus));
});

test("amounts are formatted from strings without floating point", () => {
  assert.equal(formatAmount("1234567.8900", "en"), "1,234,567.89");
  assert.equal(formatAmount("18500000.0000", "en"), "18,500,000");
  assert.equal(formatAmount("0.4100", "en"), "0.41");
  assert.equal(formatAmount("9007199254740993.10", "en"), "9,007,199,254,740,993.1"); // beyond float precision
  assert.equal(formatAmount("1850000", "fa"), "۱٬۸۵۰٬۰۰۰");
  assert.equal(localizeDigits("12", "en"), "12");
  for (const raw of ["12..50", "$45.00", "twelve", "3.20 EUR"]) assert.equal(formatAmount(raw, "en"), raw); // raw text of rejected rows
});

test("currency labels never invent or convert currencies", () => {
  assert.equal(currencyLabel("USD", en), "USD");
  assert.equal(currencyLabel("EUR", fa), "EUR");
  assert.equal(currencyLabel("IRR", en), "IRR");
  assert.equal(currencyLabel("IRR", fa), "ریال (IRR)");
  assert.equal(currencyLabel("IRT", en), "IRT"); // not a stored currency; shown as-is, never relabelled
  assert.equal(currencyLabel(null, en), "");
});

test("capability and permission messages exist in both languages", () => {
  assert.match(en.app.moduleUnavailable, /not enabled/i);
  assert.match(fa.app.moduleUnavailable, /فعال نیست/);
  assert.match(en.app.permissionDeniedTitle, /do not have access/i);
  assert.match(fa.app.permissionDeniedTitle, /دسترسی ندارید/);

  for (const word of ["upload & import", "product catalog", "supplier discovery", "search history", "settings"]) {
    assert.match(en.settings.capabilitiesHint.toLowerCase(), new RegExp(word));
  }
  for (const word of ["بارگذاری", "کاتالوگ", "کشف", "تاریخچه", "تنظیمات"]) {
    assert.match(fa.settings.capabilitiesHint, new RegExp(word));
  }
});

test("effective language: personal choice, then organization setting, then English", () => {
  assert.equal(resolveLocale(null, undefined), "en");
  assert.equal(resolveLocale(null, null), "en");
  assert.equal(resolveLocale(null, "fa"), "fa"); // follows the organization
  assert.equal(resolveLocale("en", "fa"), "en"); // personal override wins
  assert.equal(resolveLocale("fa", "en"), "fa");
  assert.equal(directionFor(resolveLocale(null, "fa")), "rtl");
  assert.equal(directionFor(resolveLocale("en", "fa")), "ltr");
});

test("stored personal language values are validated, never trusted", () => {
  assert.equal(parseLocale("en"), "en");
  assert.equal(parseLocale("fa"), "fa");
  for (const bad of [null, undefined, "", "de", "FA", 1, {}]) assert.equal(parseLocale(bad), null);
});

const intl = {
  schema_version: 1, operating_profile: "international", second_profile: null, language: "en",
  region: "US", time_zone: "UTC", default_currency: "EUR", price_denomination: "currency",
  date_format: "locale", number_format: "locale",
  business_capabilities: { sales_enabled: false, procurement_enabled: true },
};
const iran = {
  ...intl, operating_profile: "iran", language: "fa", region: "IR", time_zone: "Asia/Tehran",
  default_currency: "IRR", date_format: "persian", number_format: "persian",
  business_capabilities: { sales_enabled: true, procurement_enabled: true },
};
const retail = {
  ...iran, operating_profile: "iran_retail", price_denomination: "toman",
};

test("applying a profile never changes the stored currency or capabilities implicitly", () => {
  const next = applyPreset(intl, iran, { applyCurrency: false });
  assert.equal(next.language, "fa");
  assert.equal(next.region, "IR");
  assert.equal(next.default_currency, "EUR");
  assert.deepEqual(next.business_capabilities, { sales_enabled: false, procurement_enabled: true });
  assert.equal(applyPreset(intl, iran, { applyCurrency: true }).default_currency, "IRR");
  assert.equal(intl.language, "en"); // inputs are not mutated
  assert.equal(sameSettings(intl, { ...intl }), true);
  assert.equal(sameSettings(intl, next), false);
});

test("a second business profile survives a preset change but never duplicates the primary", () => {
  const dual = { ...intl, operating_profile: "custom", second_profile: "iran_retail", price_denomination: "toman" };
  const kept = applyPreset(dual, iran, { applyCurrency: false });
  assert.equal(kept.second_profile, "iran_retail"); // a business decision is not lost by a click
  assert.equal(kept.price_denomination, "toman");
  // Choosing the profile that is already the second line clears it instead of colliding.
  assert.equal(applyPreset(dual, retail, { applyCurrency: false }).second_profile, null);
  assert.equal(applyPreset({ ...dual, second_profile: "iran" }, retail, {}).second_profile, "iran");
  // Toman display only survives while an Iranian line remains; the server rejects it otherwise.
  const dropped = applyPreset({ ...dual, second_profile: null }, intl, { applyCurrency: false });
  assert.equal(dropped.second_profile, null);
  assert.equal(dropped.price_denomination, "currency");
});


test("number formats follow the organization preference", () => {
  assert.equal(formatAmount("1234567.5", "en", "western"), "1,234,567.5");
  assert.equal(formatAmount("1234567.5", "en", "european"), "1.234.567,5");
  assert.equal(formatAmount("1234567.5", "en", "persian"), "۱٬۲۳۴٬۵۶۷٫۵");
  assert.equal(formatAmount("1234567.5", "fa", "western"), "1,234,567.5");
  assert.equal(formatAmount("1234567.5", "fa"), "۱٬۲۳۴٬۵۶۷٫۵"); // locale default follows language
  assert.equal(formatAmount("1234567.5", "en"), "1,234,567.5");
});

test("dates are shown in the organization's time zone and preferred style", () => {
  const at = "2026-09-15T22:30:00Z"; // already the 16th in Tehran (UTC+3:30)
  const o = (format, timeZone, extra = {}) => formatDate(at, { format, locale: "en", timeZone, ...extra });
  assert.equal(o("iso", "UTC"), "2026-09-15");
  assert.equal(o("iso", "Asia/Tehran"), "2026-09-16");
  assert.equal(o("dmy", "UTC"), "15/09/2026");
  assert.equal(o("mdy", "UTC"), "09/15/2026");
  assert.equal(o("iso", "UTC", { withTime: true }), "2026-09-15 22:30");
  assert.equal(o("persian", "Asia/Tehran"), "۱۴۰۵/۰۶/۲۵");
  assert.equal(formatDate("not a date", { format: "iso", locale: "en", timeZone: "UTC" }), "not a date");
});

test("backup sizes use readable units and localized digits", () => {
  assert.equal(formatBytes(512, "en"), "512 B");
  assert.equal(formatBytes(1536, "en"), "1.5 KB");
  assert.equal(formatBytes(5 * 1024 * 1024, "en"), "5 MB");
  assert.equal(formatBytes(1536, "fa"), "۱٫۵ KB");
});
