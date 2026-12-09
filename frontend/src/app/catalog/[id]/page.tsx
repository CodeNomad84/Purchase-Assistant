"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { apiGet, type ProductDetail } from "@/lib/api";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { currencyLabel, formatAmount, localizeDigits } from "@/lib/format";
import { useUser } from "@/lib/user";
import { Alert, Badge, errorText, humanize, trimZeros } from "@/components/ui";

export default function ProductDetailPage() {
  const { id } = useParams<{ id: string }>();
  const { current } = useUser();
  const { t: m, locale, org } = useI18n();
  const messagesRef = useMessagesRef();
  const numberFormat = org?.settings.number_format ?? "locale";
  const email = current?.email;
  const [data, setData] = useState<ProductDetail | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!email) return;
    let cancelled = false;
    setError(null);
    apiGet<ProductDetail>(`/api/v1/products/${id}`, email)
      .then((d) => !cancelled && setData(d))
      .catch((e: unknown) => !cancelled && setError(errorText(e, messagesRef.current)));
    return () => {
      cancelled = true;
    };
  }, [email, id, messagesRef]);

  if (error) {
    return (
      <div className="space-y-4">
        <Link href="/catalog" className="text-sm text-blue-800 underline">{m.catalog.back}</Link>
        <Alert title="Could not load this product" message={error} />
      </div>
    );
  }
  if (!data) return <p role="status">{m.catalog.loading}</p>;
  const p = data.product;
  const fact = (label: string, value: string | null) => (
    <div>
      <dt className="text-slate-500">{label}</dt>
      <dd>{value ?? <span className="text-slate-400">{m.catalog.unknown}</span>}</dd>
    </div>
  );
  return (
    <div className="space-y-6">
      <Link href="/catalog" className="text-sm text-blue-800 underline">{m.catalog.back}</Link>
      <div>
        <h1 className="text-2xl font-semibold">{p.name}</h1>
        <div className="mt-1 flex flex-wrap gap-1">
          {p.is_demo && <Badge tone="amber">{m.catalog.demo}</Badge>}
          {p.needs_review && <Badge tone="red">{m.catalog.needsReviewBadge}</Badge>}
        </div>
        {p.description && <p className="mt-2 text-sm text-slate-700">{p.description}</p>}
        <Link
          href={`/discovery?product_id=${p.id}`}
          className="mt-3 inline-block rounded border border-slate-400 px-3 py-1.5 text-sm"
        >
          Find suppliers and availability
        </Link>
      </div>

      <dl className="grid gap-3 rounded-lg border border-slate-200 bg-white p-4 text-sm sm:grid-cols-3">
        {fact("Product code", p.product_code)}
        {fact("Manufacturer", p.manufacturer)}
        {fact("Model", p.model)}
        {fact("Category", p.category)}
        {fact("Unit of measure", p.unit_of_measure)}
        {fact("Source", p.source_name)}
        {fact("Last updated", new Date(p.updated_at).toLocaleString())}
      </dl>

      {data.review_reasons.length > 0 && (
        <section aria-labelledby="why" className="rounded-lg border border-amber-200 bg-amber-50 p-4">
          <h2 id="why" className="font-semibold text-amber-900">{m.catalog.reviewReasons}</h2>
          <ul className="mt-2 list-disc ps-5 text-sm text-amber-900">
            {data.review_reasons.map((r) => (
              <li key={r.code}>
                {humanize(r.code)}
                {r.candidate_products.length > 0 && <> — possible duplicate of: {r.candidate_products.join(", ")}</>}
              </li>
            ))}
          </ul>
        </section>
      )}

      {data.aliases.length > 0 && (
        <p className="text-sm"><span className="font-medium">{m.catalog.aliases}:</span> {data.aliases.join("; ")}</p>
      )}

      <section aria-labelledby="quotes">
        <h2 id="quotes" className="text-lg font-semibold">{m.catalog.quotes}</h2>
        {data.quotes.length === 0 ? (
          <p className="mt-2 text-sm">{m.catalog.noPrices}</p>
        ) : (
          <div className="mt-2 overflow-x-auto rounded-lg border border-slate-200 bg-white">
            <table className="w-full min-w-[44rem] text-start text-sm">
              <thead className="bg-slate-50 text-slate-600">
                <tr>
                  {["Supplier", "Unit price", "Quantity", "MOQ", "Lead time", "Quoted", "Source"].map((h) => (
                    <th key={h} scope="col" className="px-3 py-2">{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {data.quotes.map((q) => (
                  <tr key={q.id} className="border-t border-slate-100">
                    <td className="px-3 py-2">
                      {q.supplier_name}
                      <div><Badge tone={q.supplier_status === "approved" ? "green" : "slate"}>{humanize(q.supplier_status)}</Badge></div>
                    </td>
                    <td className="px-3 py-2 tabular-nums">{formatAmount(q.unit_price, locale, numberFormat)} {currencyLabel(q.currency, m)}</td>
                    <td className="px-3 py-2 tabular-nums">{trimZeros(q.quantity) ?? "—"}</td>
                    <td className="px-3 py-2 tabular-nums">{trimZeros(q.moq) ?? "—"}</td>
                    <td className="px-3 py-2">{q.lead_time_days !== null ? `${q.lead_time_days} d` : "—"}</td>
                    <td className="px-3 py-2">{q.quoted_on ?? "—"}</td>
                    <td className="px-3 py-2">{q.source_name ?? "—"}{q.is_demo && <> <Badge tone="amber">{m.catalog.demo}</Badge></>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section aria-labelledby="sups">
        <h2 id="sups" className="text-lg font-semibold">{m.catalog.supplierList}</h2>
        <ul className="mt-2 divide-y divide-slate-100 rounded-lg border border-slate-200 bg-white text-sm">
          {data.suppliers.map((s) => (
            <li key={s.supplier_id} className="flex flex-wrap justify-between gap-2 px-3 py-2">
              <span>{s.name}{s.country_code && <span className="text-slate-500"> · {s.country_code}</span>}</span>
              <Badge tone={s.status === "approved" ? "green" : "slate"}>{humanize(s.status)}</Badge>
            </li>
          ))}
          {data.suppliers.length === 0 && <li className="px-3 py-2">None recorded.</li>}
        </ul>
      </section>

      {data.provenance ? (
        <section aria-labelledby="prov" className="rounded-lg border border-slate-200 bg-white p-4 text-sm">
          <h2 id="prov" className="text-lg font-semibold">{m.catalog.provenance}</h2>
          <p className="mt-1 text-slate-600">{m.catalog.provenanceIntro}</p>
          <dl className="mt-3 grid gap-3 sm:grid-cols-3">
            <div>
              <dt className="text-slate-500">{m.catalog.provenanceJob}</dt>
              <dd className="break-all font-mono text-xs">{data.provenance.import_job_id ?? m.catalog.unknown}</dd>
            </div>
            <div>
              <dt className="text-slate-500">{m.catalog.provenanceSheet}</dt>
              <dd>{data.provenance.sheet || m.catalog.unknown}</dd>
            </div>
            <div>
              <dt className="text-slate-500">{m.catalog.provenanceRow}</dt>
              <dd className="tabular-nums">
                {data.provenance.row === null ? m.catalog.unknown : localizeDigits(String(data.provenance.row), locale)}
              </dd>
            </div>
          </dl>
          <details className="mt-3">
            <summary className="cursor-pointer font-medium">{m.catalog.provenanceRaw}</summary>
            <pre className="mt-2 overflow-x-auto rounded bg-slate-900 p-3 text-xs text-slate-100" dir="ltr">
              {JSON.stringify(data.provenance.raw_fields, null, 2)}
            </pre>
          </details>
        </section>
      ) : (
        <p className="text-sm text-slate-600">{m.catalog.provenanceNone}</p>
      )}
    </div>
  );
}
