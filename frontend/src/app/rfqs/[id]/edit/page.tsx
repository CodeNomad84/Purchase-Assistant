"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { apiGet, type Rfq } from "@/lib/api";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { useUser } from "@/lib/user";
import { Alert, errorText } from "@/components/ui";
import { RfqForm } from "@/components/RfqForm";

export default function EditRfqPage() {
  const { id } = useParams<{ id: string }>();
  const { current } = useUser();
  const email = current?.email;
  const { t } = useI18n();
  const m = t.rfqs;
  const mRef = useMessagesRef();
  const router = useRouter();
  const [rfq, setRfq] = useState<Rfq | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Shown here, not in the form: the form re-mounts with the fresh version after a conflict.
  const [conflict, setConflict] = useState(false);

  const load = useCallback(() => {
    if (!email) return;
    setError(null);
    apiGet<Rfq>(`/api/v1/rfqs/${id}`, email)
      .then(setRfq)
      .catch((e: unknown) => setError(errorText(e, mRef.current)));
  }, [email, id, mRef]);
  useEffect(load, [load]);

  if (error && !rfq) return <Alert title={m.loadFailed} message={error} onRetry={load} />;
  if (!rfq || !email) return <p role="status">{m.loading}</p>;
  if (!rfq.can_edit) {
    return (
      <div className="space-y-3">
        <p role="alert" className="rounded border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
          {m.detail.readOnly}
        </p>
        <Link href={`/rfqs/${rfq.id}`} className="text-blue-700 underline">
          ← {rfq.reference}
        </Link>
      </div>
    );
  }
  return (
    <div className="space-y-6">
      <div>
        <Link href={`/rfqs/${rfq.id}`} className="text-sm text-blue-700 underline">
          ← {rfq.reference}
        </Link>
        <h1 className="mt-1 text-2xl font-semibold">{m.form.titleEdit}</h1>
      </div>
      {conflict && (
        <p role="alert" data-testid="rfq-conflict" className="rounded border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900">
          {m.form.conflict}
        </p>
      )}
      <RfqForm
        key={rfq.version}
        mode="edit"
        email={email}
        current={rfq}
        onSaved={(r) => router.push(`/rfqs/${r.id}`)}
        onConflict={() => {
          setConflict(true);
          load();
        }}
      />
    </div>
  );
}
