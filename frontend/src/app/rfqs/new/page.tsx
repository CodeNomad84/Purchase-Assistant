"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useI18n } from "@/lib/i18n";
import { useUser } from "@/lib/user";
import { RfqForm } from "@/components/RfqForm";

export default function NewRfqPage() {
  const { current, permissions } = useUser();
  const email = current?.email;
  const { t } = useI18n();
  const m = t.rfqs;
  const router = useRouter();
  if (!permissions.includes("inquiry.manage")) {
    return <p role="alert" className="rounded border border-red-200 bg-red-50 p-3 text-sm">{t.errors.forbidden}</p>;
  }
  if (!email) return <p role="status">{m.loading}</p>;
  return (
    <div className="space-y-6">
      <div>
        <Link href="/rfqs" className="text-sm text-blue-700 underline">
          ← {m.title}
        </Link>
        <h1 className="mt-1 text-2xl font-semibold">{m.form.titleNew}</h1>
      </div>
      <RfqForm mode="create" email={email} onSaved={(r) => router.push(`/rfqs/${r.id}`)} />
    </div>
  );
}
