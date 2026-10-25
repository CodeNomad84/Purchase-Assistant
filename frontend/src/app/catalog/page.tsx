"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { apiGet, type ProductPage } from "@/lib/api";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { currencyLabel, formatAmount, formatDate, localizeDigits } from "@/lib/format";
import { useUser } from "@/lib/user";
import { Alert, Badge, errorText } from "@/components/ui";

const PAGE_SIZE = 25;

export default function CatalogPage() {
  const { current } = useUser();
  const { t: m, locale, org } = useI18n();
  const messagesRef = useMessagesRef();
  const numberFormat = org?.settings.number_format ?? "locale";
  const dateOptions = {
    format: org?.settings.date_format ?? "locale",
    locale,
    timeZone: org?.settings.time_zone ?? "UTC",
  } as const;
  const num = (n: number | string) => localizeDigits(String(n), locale);
  const email = current?.email;
  const [query, setQuery] = useState("");
  const [debounced, setDebounced] = useState("");
  const [category, setCategory] = useState("");
  const [needsReview, setNeedsReview] = useState(false);
  const [sort, setSort] = useState("name");
  const [page, setPage] = useState(1);
  const [categories, setCategories] = useState<string[]>([]);
  const [data, setData] = useState<ProductPage | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [reload, setReload] = useState(0);

  useEffect(() => {
    const t = setTimeout(() => {
      setDebounced(query.trim());
      setPage(1);
    }, 300);
    return () => clearTimeout(t);
  }, [query]);

  useEffect(() => {
    if (!email) return;
    apiGet<string[]>("/api/v1/products/categories", email)
      .then(setCategories)
      .catch(() => setCategories([]));
  }, [email]);

  useEffect(() => {
    if (!email) return;
    let cancelled = false;
    const params = new URLSearchParams({ sort, page: String(page), page_size: String(PAGE_SIZE) });
    if (debounced) params.set("q", debounced);
    if (category) params.set("category", category);
    if (needsReview) params.set("needs_review", "true");
    setLoading(true);
    setError(null);
    apiGet<ProductPage>(`/api/v1/products?${params}`, email)
      .then((d) => !cancelled && setData(d))
      .catch((e: unknown) => !cancelled && setError(errorText(e, messagesRef.current)))
      .finally(() => !cancelled && setLoading(false));
    return () => {
      cancelled = true;
    };
  }, [email, debounced, category, needsReview, sort, page, reload, messagesRef]);

  const pages = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1;

  return (
    <div className="space-y-5">
      <h1 className="text-2xl font-semibold">{m.catalog.title}</h1>

      <form role="search" onSubmit={(e) => e.preventDefault()} className="flex flex-wrap items-end gap-3">
        <label className="min-w-[16rem] flex-1 text-sm">
          <span className="sr-only">{m.catalog.search}</span>
          <input
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder={m.catalog.search}
            className="w-full rounded border border-slate-300 bg-white px-3 py-2"
          />
        </label>
        <label className="text-sm">
          <span className="block text-slate-600">{m.catalog.category}</span>
          <select
            value={category}
            onChange={(e) => {
              setCategory(e.target.value);
              setPage(1);
            }}
            className="mt-1 rounded border border-slate-300 bg-white px-2 py-2"
          >
            <option value="">{m.catalog.allCategories}</option>
            {categories.map((c) => (
              <option key={c} value={c}>{c}</option>
            ))}
          </select>
        </label>
        <label className="text-sm">
          <span className="block text-slate-600">{m.catalog.sort}</span>
          <select value={sort} onChange={(e) => setSort(e.target.value)} className="mt-1 rounded border border-slate-300 bg-white px-2 py-2">
            <option value="name">{m.catalog.sortName}</option>
            <option value="updated">{m.catalog.sortUpdated}</option>
          </select>
        </label>
        <label className="flex items-center gap-2 pb-2 text-sm">
          <input
            type="checkbox"
            checked={needsReview}
            onChange={(e) => {
              setNeedsReview(e.target.checked);
              setPage(1);
            }}
          />
          {m.catalog.needsReview}
        </label>
      </form>

      {error && <Alert title={m.catalog.couldNotLoad} message={error} onRetry={() => setReload((n) => n + 1)} />}
      {loading && !error && <p role="status">{m.catalog.loading}</p>}

      {data && !error && (
        <>
          <p className="text-sm text-slate-600" aria-live="polite">
            {num(data.total)} {m.catalog.results}
          </p>
          {data.items.length === 0 ? (
            <p className="rounded border border-slate-200 bg-white p-4 text-sm">{m.catalog.empty}</p>
          ) : (
            <div className="overflow-x-auto rounded-lg border border-slate-200 bg-white">
              <table className="w-full min-w-[56rem] text-start text-sm">
                <thead className="bg-slate-50 text-slate-600">
                  <tr>
                    {m.catalog.columns.map((h) => (
                      <th key={h} scope="col" className="px-3 py-2 text-start">{h}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {data.items.map((p) => (
                    <tr key={p.id} className="border-t border-slate-100 align-top">
                      <td className="px-3 py-2">
                        <Link href={`/catalog/${p.id}`} className="font-medium text-blue-800 underline" dir="auto">{p.name}</Link>
                        {p.description && <p className="text-xs text-slate-500">{p.description}</p>}
                        <div className="mt-1 flex flex-wrap gap-1">
                          {p.is_demo && <Badge tone="amber">{m.catalog.demo}</Badge>}
                          {p.needs_review && <Badge tone="red">{m.catalog.needsReviewBadge}</Badge>}
                        </div>
                      </td>
                      <td className="px-3 py-2">{p.product_code ?? <Missing />}</td>
                      <td className="px-3 py-2">
                        {p.manufacturer ?? <Missing />}
                        {p.model && <span className="block text-xs text-slate-500">{p.model}</span>}
                      </td>
                      <td className="px-3 py-2">{p.category ?? <Missing />}</td>
                      <td className="px-3 py-2">{p.unit_of_measure ?? <Missing />}</td>
                      <td className="px-3 py-2 tabular-nums">
                        {p.price_ranges.length === 0 ? (
                          <span className="text-slate-500">{m.catalog.noPrices}</span>
                        ) : (
                          p.price_ranges.map((r) => (
                            <div key={r.currency}>
                              {r.lowest === r.highest ? formatAmount(r.lowest, locale, numberFormat) : `${formatAmount(r.lowest, locale, numberFormat)}–${formatAmount(r.highest, locale, numberFormat)}`}{" "}
                              <span className="font-medium">{currencyLabel(r.currency, m)}</span>
                              <span className="text-xs text-slate-500"> ({num(r.quotes)})</span>
                            </div>
                          ))
                        )}
                        <div className="text-xs text-slate-500">{num(p.supplier_count)} {m.catalog.suppliers}</div>
                      </td>
                      <td className="px-3 py-2">{p.source_name ?? <Missing />}</td>
                      <td className="px-3 py-2 whitespace-nowrap">{formatDate(p.updated_at, dateOptions)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <nav aria-label={m.catalog.pagination} className="flex items-center gap-3 text-sm">
            <button type="button" disabled={page <= 1} onClick={() => setPage(page - 1)} className="rounded border border-slate-300 px-3 py-1.5 disabled:opacity-50">
              {m.catalog.prev}
            </button>
            <span>{m.catalog.page} {num(data.page)} {m.catalog.of} {num(pages)}</span>
            <button type="button" disabled={page >= pages} onClick={() => setPage(page + 1)} className="rounded border border-slate-300 px-3 py-1.5 disabled:opacity-50">
              {m.catalog.next}
            </button>
          </nav>
        </>
      )}
    </div>
  );
}

function Missing() {
  const { t: m } = useI18n();
  return <span className="text-slate-400" title={m.catalog.unknown}>—</span>;
}
