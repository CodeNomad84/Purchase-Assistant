"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { apiGet, type QuotationOptions } from "@/lib/api";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { useUser } from "@/lib/user";
import { Alert, errorText } from "@/components/ui";
import { QuotationForm } from "@/components/QuotationForm";

export default function NewQuotationPage() {
  const { current, permissions } = useUser();
  const email = current?.email;
  const { t } = useI18n();
  const m = t.quotations;
  const mRef = useMessagesRef();
  const router = useRouter();
  const [options, setOptions] = useState<QuotationOptions | null>(null);
  const [error, setError] = useState<string | null>(null);
  // /quotations/new?inquiry=<id> (from the RFQ page) preselects the request. Read after mount:
  // useSearchParams would force a Suspense boundary around the whole page.
  const [preselect, setPreselect] = useState<string | null>(null);
  useEffect(() => {
    setPreselect(new URLSearchParams(window.location.search).get("inquiry") ?? "");
  }, []);

  useEffect(() => {
    if (!email) return;
    apiGet<QuotationOptions>("/api/v1/quotations/options", email)
      .then(setOptions)
      .catch((e: unknown) => setError(errorText(e, mRef.current)));
  }, [email, mRef]);

  if (!permissions.includes("quote.manage")) {
    return <p role="alert" className="rounded border border-red-200 bg-red-50 p-3 text-sm">{t.errors.forbidden}</p>;
  }
  if (error) return <Alert title={m.loadFailed} message={error} />;
  if (!options || !email || preselect === null) return <p role="status">{m.loading}</p>;
  return (
    <div className="space-y-6">
      <div>
        <Link href="/quotations" className="text-sm text-blue-700 underline">
          ← {m.title}
        </Link>
        <h1 className="mt-1 text-2xl font-semibold">{m.form.titleNew}</h1>
        <p className="mt-1 max-w-3xl text-sm text-slate-600">{m.intro}</p>
      </div>
      {options.inquiries.length === 0 ? (
        <p className="text-sm text-slate-600">{m.form.noRequests}</p>
      ) : (
        <QuotationForm
          mode="create"
          email={email}
          options={options}
          initialInquiryId={preselect || undefined}
          onSaved={(q) => router.push(`/quotations/${q.id}`)}
        />
      )}
    </div>
  );
}
