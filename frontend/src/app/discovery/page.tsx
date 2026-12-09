"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";
import {
  apiGet,
  apiPost,
  type Availability,
  type CacheInfo,
  type ProductDetail,
  type SearchRequestBody,
  type SearchResponse,
} from "@/lib/api";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { currencyLabel, formatAmount, formatDate, localizeDigits } from "@/lib/format";
import { useUser } from "@/lib/user";
import { Alert, Badge, errorText, formatAge, trimZeros } from "@/components/ui";

const EMPTY = {
  query: "",
  product_code: "",
  manufacturer: "",
  model: "",
  specification: "",
  region: "",
  currency: "",
};
type Form = typeof EMPTY;

const STATE_TONE = { available: "green", unavailable: "red", unknown: "slate", stale: "amber" } as const;

export default function DiscoveryPage() {
  const { t } = useI18n();
  return (
    <Suspense fallback={<p role="status">{t.discovery.loading}</p>}>
      <Discovery />
    </Suspense>
  );
}

function Discovery() {
  const params = useSearchParams();
  const { current, permissions, permissionsReady } = useUser();
  const { t: m } = useI18n();
  const messagesRef = useMessagesRef();
  const email = current?.email;
  const reopenId = params.get("id");
  const prefillProduct = params.get("product_id");
  const canRun = !permissionsReady || permissions.includes("search.run");
  const readOnlySearch = permissionsReady && !canRun;

  const [form, setForm] = useState<Form>(EMPTY);
  const [engine, setEngine] = useState<"" | "free" | "paid">("");
  const [productId, setProductId] = useState<string | null>(null);
  const [productName, setProductName] = useState<string | null>(null);
  const [result, setResult] = useState<SearchResponse | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const show = useCallback((r: SearchResponse) => {
    setResult(r);
    const i = r.identity;
    setForm({
      query: i.query,
      product_code: i.product_code ?? "",
      manufacturer: i.manufacturer ?? "",
      model: i.model ?? "",
      specification: i.specification ?? "",
      region: i.region ?? "",
      currency: i.currency ?? "",
    });
    setProductId(i.catalog_product_id);
  }, []);

  // Reopen a stored search (read-only) or prefill from a catalog product. Neither calls a provider.
  useEffect(() => {
    if (!email) return;
    let cancelled = false;
    if (reopenId) {
      apiGet<SearchResponse>(`/api/v1/searches/${reopenId}`, email)
        .then((r) => !cancelled && show(r))
        .catch((e: unknown) => !cancelled && setError(errorText(e, messagesRef.current)));
    } else if (prefillProduct) {
      apiGet<ProductDetail>(`/api/v1/products/${prefillProduct}`, email)
        .then((d) => {
          if (cancelled) return;
          setProductId(d.product.id);
          setProductName(d.product.name);
          setForm({ ...EMPTY, query: d.product.name, product_code: d.product.product_code ?? "", manufacturer: d.product.manufacturer ?? "", model: d.product.model ?? "" });
        })
        .catch((e: unknown) => !cancelled && setError(errorText(e, messagesRef.current)));
    }
    return () => {
      cancelled = true;
    };
  }, [email, reopenId, prefillProduct, show, messagesRef]);

  function body(extra: Partial<SearchRequestBody> = {}): SearchRequestBody {
    const b: SearchRequestBody = { ...extra };
    for (const [k, v] of Object.entries(form)) {
      if (v.trim()) (b as Record<string, string>)[k] = v.trim();
    }
    if (productId) b.product_id = productId;
    // Automatic (no mode) lets the server prefer the paid provider when it is configured and fall
    // back to the keyless free one - never the other way around.
    if (engine) b.mode = engine;
    return b;
  }

  async function run(label: string, task: () => Promise<SearchResponse>) {
    setBusy(label);
    setError(null);
    try {
      show(await task());
    } catch (e) {
      setError(errorText(e, messagesRef.current));
    } finally {
      setBusy(null);
    }
  }

  const search = (extra: Partial<SearchRequestBody> = {}) =>
    email &&
    canRun &&
    run(m.discovery.searching, () => apiPost<SearchResponse>("/api/v1/searches", body(extra), email));

  const searchCatalogProduct = (id: string) =>
    email &&
    canRun &&
    run(m.discovery.searching, () =>
      apiPost<SearchResponse>("/api/v1/searches", { product_id: id }, email),
    );

  const refresh = () =>
    email &&
    canRun &&
    result?.search_id &&
    run(m.discovery.refreshing, () =>
      apiPost<SearchResponse>(`/api/v1/searches/${result.search_id}/refresh`, {}, email),
    );

  const field = (key: keyof Form, label: string, props: { maxLength?: number; className?: string; dir?: "ltr" | "rtl" } = {}) => (
    <label className={`text-sm ${props.className ?? ""}`}>
      <span className="block text-slate-600">{label}</span>
      <input
        dir={props.dir}
        value={form[key]}
        maxLength={props.maxLength}
        onChange={(e) => setForm({ ...form, [key]: e.target.value })}
        className="mt-1 w-full rounded border border-slate-300 bg-white px-3 py-2"
      />
    </label>
  );

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold">{m.discovery.title}</h1>
        <p className="mt-1 max-w-3xl text-sm text-slate-600">{m.discovery.intro}</p>
      </div>

      {readOnlySearch && (
        <p role="note" className="rounded border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
          {m.discovery.readOnlySearch}
        </p>
      )}

      <form
        onSubmit={(e) => {
          e.preventDefault();
          void search();
        }}
        className="space-y-3 rounded-lg border border-slate-200 bg-white p-4"
      >
        {productId && (
          <p className="flex flex-wrap items-center gap-2 rounded bg-blue-50 p-2 text-sm text-blue-900">
            {m.discovery.forProduct}: <strong>{productName ?? result?.identity.query}</strong>
            <button type="button" className="underline" onClick={() => { setProductId(null); setProductName(null); }}>
              {m.discovery.clearProduct}
            </button>
          </p>
        )}
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          {field("query", m.discovery.query, { maxLength: 200, className: "lg:col-span-2" })}
          {field("product_code", m.discovery.code, { maxLength: 100, dir: "ltr" })}
          {field("manufacturer", m.discovery.manufacturer, { maxLength: 100 })}
          {field("model", m.discovery.model, { maxLength: 100 })}
          {field("specification", m.discovery.spec, { maxLength: 300 })}
          {field("region", m.discovery.region, { maxLength: 2, dir: "ltr" })}
          {field("currency", m.discovery.currency, { maxLength: 3, dir: "ltr" })}
        </div>
        <div className="flex flex-wrap items-end gap-3">
          <label className="text-sm">
            <span className="block text-slate-600">{m.discovery.engine}</span>
            <select
              aria-label={m.discovery.engine}
              className="mt-1 rounded border border-slate-300 bg-white px-3 py-2"
              value={engine}
              onChange={(e) =>
                setEngine(
                  e.target.value === "free" || e.target.value === "paid" ? e.target.value : "",
                )
              }
            >
              <option value="">{m.discovery.engineModes.auto}</option>
              <option value="free">{m.discovery.engineModes.free}</option>
              <option value="paid">{m.discovery.engineModes.paid}</option>
            </select>
          </label>
          <p className="max-w-md text-xs text-slate-600">{m.discovery.engineHint}</p>
        </div>
        <button type="submit" disabled={busy !== null || !canRun} className="rounded bg-blue-700 px-4 py-2 text-sm font-medium text-white disabled:opacity-50">
          {m.discovery.search}
        </button>
      </form>

      {busy && <p role="status" className="text-sm">{busy}</p>}
      {error && <Alert title={m.discovery.searchFailed} message={error} />}

      {result && <Results r={result} onUse={(id) => void searchCatalogProduct(id)} onRefresh={() => void refresh()} busy={busy !== null} canRun={canRun} />}
    </div>
  );
}

function Results({ r, onUse, onRefresh, busy, canRun }: { r: SearchResponse; onUse: (productId: string) => void; onRefresh: () => void; busy: boolean; canRun: boolean }) {
  const { t: m, locale, org } = useI18n();
  const numberFormat = org?.settings.number_format ?? "locale";
  const dateOptions = {
    format: org?.settings.date_format ?? "locale",
    locale,
    timeZone: org?.settings.time_zone ?? "UTC",
  } as const;
  const num = (value: number | string) => localizeDigits(String(value), locale);
  const amount = (value: string) => formatAmount(value, locale, numberFormat);
  const ext = r.external;
  const id = r.identity;
  return (
    <div className="space-y-8">
      <section aria-labelledby="ident" className="rounded-lg border border-slate-200 bg-white p-4 text-sm">
        <h2 id="ident" className="font-semibold">{m.discovery.identity}</h2>
        <dl className="mt-2 grid gap-x-6 gap-y-1 sm:grid-cols-2 lg:grid-cols-3">
          <Fact label={m.discovery.facts.query} value={id.query} />
          <Fact label={m.discovery.facts.normalized} value={id.normalized_query} />
          <Fact label={m.discovery.facts.basis} value={id.basis} />
          <Fact label={m.discovery.facts.productCode} value={id.product_code} />
          <Fact label={m.discovery.facts.manufacturer} value={id.manufacturer} />
          <Fact label={m.discovery.facts.model} value={id.model} />
          <Fact label={m.discovery.facts.specification} value={id.specification} />
          <Fact label={m.discovery.facts.regionCurrency} value={[id.region, id.currency].filter(Boolean).join(" / ") || null} />
        </dl>
      </section>

      <section aria-labelledby="internal">
        <h2 id="internal" className="text-lg font-semibold">{m.discovery.internal}</h2>
        {r.internal_matches.length === 0 ? (
          <p className="mt-2 text-sm">{m.discovery.internalEmpty}</p>
        ) : (
          <div className="mt-2 overflow-x-auto rounded-lg border border-slate-200 bg-white">
            <table className="w-full min-w-[40rem] text-start text-sm">
              <thead className="bg-slate-50 text-slate-600">
                <tr>{m.discovery.columns.internal.map((h, index) => <th key={index} scope="col" className="px-3 py-2">{h}</th>)}</tr>
              </thead>
              <tbody>
                {r.internal_matches.map(({ product: p, reason }) => (
                  <tr key={p.id} className="border-t border-slate-100 align-top">
                    <td className="px-3 py-2">
                      <Link href={`/catalog/${p.id}`} className="font-medium text-blue-800 underline">{p.name}</Link>
                      {p.is_demo && <> <Badge tone="amber">{m.discovery.demoData}</Badge></>}
                      {p.needs_review && <> <Badge tone="red">{m.discovery.needsReview}</Badge></>}
                    </td>
                    <td className="px-3 py-2">{p.product_code ?? "—"}</td>
                    <td className="px-3 py-2">{p.manufacturer ?? "—"}</td>
                    <td className="px-3 py-2">{m.discovery.matchReasons[reason] ?? reason}</td>
                    <td className="px-3 py-2 tabular-nums">
                      {p.price_ranges.length === 0 ? "—" : p.price_ranges.map((x) => <div key={x.currency}>{x.lowest === x.highest ? amount(x.lowest) : `${amount(x.lowest)}–${amount(x.highest)}`} {currencyLabel(x.currency, m)}</div>)}
                    </td>
                    <td className="px-3 py-2">
                      <button type="button" disabled={busy || !canRun} onClick={() => onUse(p.id)} className="rounded border border-slate-400 px-2 py-1 text-xs disabled:opacity-50">
                        {m.discovery.useForSearch}
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section aria-labelledby="quotes">
        <h2 id="quotes" className="text-lg font-semibold">{m.discovery.quotes}</h2>
        <p className="text-sm text-slate-600">{m.discovery.quotesIntro}</p>
        {r.historical_quotes.length === 0 ? (
          <p className="mt-2 text-sm">{m.discovery.quotesEmpty}</p>
        ) : (
          <div className="mt-2 overflow-x-auto rounded-lg border border-slate-200 bg-white">
            <table className="w-full min-w-[48rem] text-start text-sm">
              <thead className="bg-slate-50 text-slate-600">
                <tr>{m.discovery.columns.quotes.map((h, index) => <th key={index} scope="col" className="px-3 py-2">{h}</th>)}</tr>
              </thead>
              <tbody>
                {r.historical_quotes.map(({ product_id, product_name, quote: q }) => (
                  <tr key={q.id} className="border-t border-slate-100">
                    <td className="px-3 py-2"><Link href={`/catalog/${product_id}`} className="text-blue-800 underline">{product_name}</Link></td>
                    <td className="px-3 py-2">{q.supplier_name}</td>
                    <td className="px-3 py-2 tabular-nums">{amount(q.unit_price)} {currencyLabel(q.currency, m)}</td>
                    <td className="px-3 py-2 tabular-nums">{trimZeros(q.moq) === null ? "—" : amount(trimZeros(q.moq) ?? "")}</td>
                    <td className="px-3 py-2">{q.lead_time_days !== null ? `${num(q.lead_time_days)} ${m.discovery.days}` : "—"}</td>
                    <td className="px-3 py-2">{q.quoted_on ? formatDate(q.quoted_on, dateOptions) : "—"}</td>
                    <td className="px-3 py-2">{q.source_name ?? "—"}{q.is_demo && <> <Badge tone="amber">{m.discovery.demoData}</Badge></>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section aria-labelledby="external" className="space-y-3">
        <div className="flex flex-wrap items-center gap-3">
          <h2 id="external" className="text-lg font-semibold">{m.discovery.external}</h2>
          {ext.requested && <Badge tone={ext.mode === "demo" ? "amber" : "blue"}>{ext.mode === "demo" ? m.discovery.demoBadge : m.discovery.liveBadge}</Badge>}
          {ext.requested && (
            <span data-testid="search-mode" data-mode={ext.search_mode}>
              <Badge tone={ext.search_mode === "free" ? "slate" : "blue"}>
                {ext.search_mode === "free" ? m.discovery.engineFree : m.discovery.enginePaid}
              </Badge>
            </span>
          )}
        </div>
        <p role="note" className={`rounded border p-3 text-sm ${ext.mode === "demo" && ext.requested ? "border-amber-300 bg-amber-50 text-amber-900" : "border-slate-200 bg-white"}`}>
          {ext.notice}
        </p>
        {ext.candidates.some((c) => c.verification === "ai_suggested") && (
          <p role="note" className="rounded border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
            {m.discovery.verificationHint}
          </p>
        )}

        {ext.discovery && (
          <div className="rounded-lg border border-slate-200 bg-white p-4 text-sm">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="font-semibold">{m.discovery.cacheStatus}</h3>
              <button type="button" onClick={onRefresh} disabled={busy || !canRun} className="rounded border border-slate-400 px-3 py-1.5 disabled:opacity-50">
                {m.discovery.refresh}
              </button>
            </div>
            <CacheLine title={m.discovery.cacheTitleDiscovery} c={ext.discovery} ttlNote={m.discovery.cacheTtlDiscovery} />
            {ext.availability ? (
              <CacheLine title={m.discovery.cacheTitleAvailability} c={ext.availability} ttlNote={m.discovery.cacheTtlAvailability} />
            ) : (
              <p className="mt-2 text-slate-700">{m.discovery.availabilityNote}</p>
            )}
            {[...ext.discovery.errors, ...(ext.availability?.errors ?? [])].length > 0 && (
              <div className="mt-3 rounded border border-amber-300 bg-amber-50 p-2 text-amber-900">
                <p className="font-medium">{m.discovery.errors}</p>
                <ul className="list-disc ps-5">
                  {[...ext.discovery.errors, ...(ext.availability?.errors ?? [])].map((e, i) => (
                    <li key={i}><code>{e.code}</code>: {e.message}</li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        )}

        {!ext.requested ? (
          <p className="text-sm">{m.discovery.externalSkipped}</p>
        ) : ext.candidates.length === 0 ? (
          <p className="text-sm">{m.discovery.externalEmpty}</p>
        ) : (
          <div className="overflow-x-auto rounded-lg border border-slate-200 bg-white">
            <table className="w-full min-w-[64rem] text-start text-sm">
              <thead className="bg-slate-50 text-slate-600">
                <tr>{m.discovery.columns.candidates.map((h, index) => <th key={index} scope="col" className="px-3 py-2">{h}</th>)}</tr>
              </thead>
              <tbody>
                {ext.candidates.map((c) => (
                  <tr key={c.result_id} className="border-t border-slate-100 align-top">
                    <td className="max-w-xs px-3 py-2">
                      <a href={c.source_url} target="_blank" rel="noopener noreferrer nofollow" className="font-medium text-blue-800 underline">{c.title ?? c.source_host}</a>
                      <div className="text-xs text-slate-500">{c.source_host}</div>
                      {c.snippet && <p className="mt-1 text-xs text-slate-600">{c.snippet}</p>}
                      <div className="mt-1 text-xs">
                        {c.supplier_name ?? m.discovery.unverifiedSource}
                        {c.known_supplier && <> <Badge tone={c.known_supplier.status === "approved" ? "green" : "slate"}>{m.discovery.knownSupplier}: {m.discovery.supplierStatuses[c.known_supplier.status] ?? c.known_supplier.status.replaceAll("_", " ")}</Badge></>}
                        {c.known_supplier?.is_trusted && (
                          <> <Badge tone="green">{m.discovery.trustedSupplier}</Badge></>
                        )}
                        {c.known_supplier?.credit_rating && (
                          <span className="text-slate-600">
                            {" "}
                            {m.discovery.supplierCreditRating}: {c.known_supplier.credit_rating}
                          </span>
                        )}
                        {c.known_supplier?.payment_terms && (
                          <span className="text-slate-600">
                            {" "}
                            {m.discovery.supplierPaymentTerms}: {c.known_supplier.payment_terms}
                          </span>
                        )}
                        {c.known_supplier?.incoterms && (
                          <span className="text-slate-600">
                            {" "}
                            {m.discovery.supplierIncoterms}: {c.known_supplier.incoterms}
                          </span>
                        )}
                      </div>
                      {/* A model's suggestion is never shown like a result page: nobody opened the site. */}
                      <div className="mt-1 flex flex-wrap items-center gap-1" data-testid={`verification-${c.result_id}`} data-verification={c.verification}>
                        <Badge tone={c.verification === "ai_suggested" ? "amber" : "slate"}>
                          {m.discovery.verification[c.verification]}
                        </Badge>
                        {c.confidence && (
                          <span className="text-xs text-slate-600">
                            {m.discovery.confidence}: {m.discovery.confidenceLevels[c.confidence] ?? c.confidence}
                          </span>
                        )}
                      </div>
                    </td>
                    <td className="px-3 py-2 tabular-nums">{c.reported_price ? `${amount(c.reported_price)} ${currencyLabel(c.currency, m)}` : <span className="text-slate-500">{m.discovery.notReported}</span>}</td>
                    <td className="px-3 py-2 tabular-nums">{trimZeros(c.moq) === null ? <span className="text-slate-500">{m.discovery.notReported}</span> : amount(trimZeros(c.moq) ?? "")}</td>
                    <td className="px-3 py-2">{c.lead_time_days !== null ? `${num(c.lead_time_days)} ${m.discovery.days}` : <span className="text-slate-500">{m.discovery.notReported}</span>}</td>
                    <td className="px-3 py-2"><AvailabilityCell a={c.availability} /></td>
                    <td className="px-3 py-2 whitespace-nowrap">{formatDate(c.observed_at, { ...dateOptions, withTime: true })}</td>
                    <td className="px-3 py-2 text-xs text-slate-600">
                      <ul className="list-disc ps-4">{c.uncertainty.map((u) => <li key={u}>{u}</li>)}</ul>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {r.previous_runs.length > 0 && (
          <details className="text-sm">
            <summary className="cursor-pointer font-medium">{m.discovery.previousRuns} ({num(r.previous_runs.length)})</summary>
            <ul className="mt-2 divide-y divide-slate-100 rounded border border-slate-200 bg-white">
              {r.previous_runs.map((p) => (
                <li key={p.id} className="flex flex-wrap items-center justify-between gap-2 px-3 py-2">
                  <span>
                    {formatDate(p.retrieved_at, { ...dateOptions, withTime: true })} · {m.discovery.statuses[p.status] ?? p.status} · {num(p.result_count)} {m.discovery.results} {p.forced_refresh && <Badge>{m.discovery.manualRefresh}</Badge>}
                  </span>
                  <Link href={`/discovery?id=${p.id}`} className="text-blue-800 underline">{m.discovery.open}</Link>
                </li>
              ))}
            </ul>
          </details>
        )}
      </section>
    </div>
  );
}

function Fact({ label, value }: { label: string; value: string | null }) {
  return (
    <div>
      <dt className="inline text-slate-500">{label}: </dt>
      <dd className="inline">{value ?? <span className="text-slate-400">—</span>}</dd>
    </div>
  );
}

function CacheLine({ title, c, ttlNote }: { title: string; c: CacheInfo; ttlNote: string }) {
  const { t: m, locale, org } = useI18n();
  const dateOptions = {
    format: org?.settings.date_format ?? "locale",
    locale,
    timeZone: org?.settings.time_zone ?? "UTC",
    withTime: true,
  } as const;
  return (
    <div className="mt-2 border-t border-slate-100 pt-2">
      <p className="font-medium">
        {title}{" "}
        <Badge tone={c.status === "failed" ? "red" : c.fresh ? "green" : "amber"}>
          {m.discovery.cacheStates[c.status === "failed" ? "failed" : c.fresh ? "fresh" : "expired"] ?? c.status}
        </Badge>{" "}
        {c.is_demo && <Badge tone="amber">{m.discovery.demoData}</Badge>}
      </p>
      <p className="text-slate-700">{m.discovery.cacheText[c.cache_status] ?? c.cache_status}</p>
      <p className="text-slate-600">
        {m.discovery.cacheProvider}: {c.provider} · {m.discovery.cacheRetrieved} {formatDate(c.retrieved_at, dateOptions)} ({formatAge(c.age_seconds, m, locale)}) · {m.discovery.cacheNextRefresh}{" "}
        {formatDate(c.refresh_after, dateOptions)} ({ttlNote})
      </p>
    </div>
  );
}

function AvailabilityCell({ a }: { a: Availability }) {
  const { t: m } = useI18n();
  return (
    <div className="space-y-1">
      <Badge tone={STATE_TONE[a.state]}>{m.discovery.availabilityStates[a.state] ?? a.state}</Badge>
      <div className="text-xs">{a.label}</div>
      {a.evidence && <div className="text-xs text-slate-600">{m.discovery.evidence}: {a.evidence}</div>}
      {a.is_demo && a.evidence && <Badge tone="amber">{m.discovery.demoData}</Badge>}
    </div>
  );
}
