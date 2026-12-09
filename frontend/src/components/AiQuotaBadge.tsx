"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { apiGet, type AiUsage } from "@/lib/api";
import { localizeDigits } from "@/lib/format";
import { useI18n } from "@/lib/i18n";

const URL = "/api/v1/organization/ai";

/**
 * Compact token meter for the shell header: how much of the monthly AI allowance is spent, and
 * which key pays for it. Read-only and fails silent — a meter that cannot load must never break the
 * page, and the settings page keeps the authoritative panel.
 */
export function AiQuotaBadge({ email }: { email: string | null }) {
  const { t, locale } = useI18n();
  const m = t.app;
  const [usage, setUsage] = useState<AiUsage | null>(null);

  useEffect(() => {
    if (!email) {
      setUsage(null);
      return;
    }
    let cancelled = false;
    apiGet<AiUsage>(URL, email)
      .then((out) => {
        if (!cancelled) setUsage(out);
      })
      .catch(() => {
        if (!cancelled) setUsage(null);
      });
    return () => {
      cancelled = true;
    };
  }, [email]);

  if (!usage) return null;
  const num = (value: number) => localizeDigits(value.toLocaleString(locale), locale);
  const used = num(usage.used_tokens);
  const quota = usage.quota_tokens;
  const percent = usage.percent_used;
  const text =
    usage.key_source === "none" && usage.used_tokens === 0
      ? m.aiQuotaUnconfigured
      : quota === null
        ? m.aiQuotaUnlimited(used)
        : m.aiQuotaUsed(used, num(quota));
  const tone =
    percent === null
      ? "bg-slate-400"
      : percent >= 90
        ? "bg-red-600"
        : percent >= 70
          ? "bg-amber-500"
          : "bg-emerald-600";
  const width = percent === null ? 100 : Math.min(100, Math.max(2, percent));
  return (
    <Link
      href="/settings"
      data-testid="ai-quota"
      title={m.aiQuotaTitle}
      className="flex shrink-0 items-center gap-2 rounded border border-slate-300 bg-white px-2 py-1 text-xs hover:bg-slate-50"
    >
      <span className="hidden font-medium text-slate-700 sm:inline">{m.aiQuota}</span>
      <span className="tabular-nums text-slate-600">{text}</span>
      {quota !== null && (
        <span className="hidden h-1.5 w-16 overflow-hidden rounded bg-slate-100 sm:block" aria-hidden="true">
          <span className={`block h-full ${tone}`} style={{ width: `${width}%` }} />
        </span>
      )}
    </Link>
  );
}
