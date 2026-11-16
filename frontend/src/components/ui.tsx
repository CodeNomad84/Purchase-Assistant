import { useState } from "react";
import { ApiError } from "@/lib/api";
import { localizeDigits } from "@/lib/format";
import { messages as en, type Messages } from "@/lib/messages";
import { useI18n } from "@/lib/i18n";
import { passwordIssues, type PasswordIssue } from "@/lib/password";

export function errorText(error: unknown, m: Messages = en): string {
  if (error instanceof ApiError) {
    if (error.code === "UNREACHABLE") return m.errors.unreachable;
    // A capability that the deployment deliberately does not provide is not a permission problem.
    if (error.code === "CAPABILITY_DISABLED" && error.message) return error.message;
    if (error.status === 403) return m.errors.forbidden;
    if (error.status === 401) return m.errors.unauthenticated;
    const safeMessage = error.status === 503 && error.code === "MALWARE_SCAN_UNAVAILABLE";
    if (((error.status >= 400 && error.status < 500) || safeMessage) && error.message) {
      return error.message;
    }
  }
  return m.errors.generic;
}

export function Alert({
  title,
  message,
  onRetry,
  retryLabel,
}: {
  title: string;
  message: string;
  onRetry?: () => void;
  retryLabel?: string;
}) {
  const { t } = useI18n();
  return (
    <div role="alert" className="rounded-lg border border-red-200 bg-red-50 p-4">
      <p className="font-medium text-red-900">{title}</p>
      <p className="mt-1 text-sm text-red-800">{message}</p>
      {onRetry && (
        <button
          type="button"
          onClick={onRetry}
          className="mt-3 rounded bg-red-700 px-3 py-1.5 text-sm text-white"
        >
          {retryLabel ?? t.dashboard.retry}
        </button>
      )}
    </div>
  );
}

const TONES = {
  green: "bg-green-100 text-green-900",
  amber: "bg-amber-100 text-amber-900",
  red: "bg-red-100 text-red-900",
  slate: "bg-slate-100 text-slate-800",
  blue: "bg-blue-100 text-blue-900",
} as const;

export function Badge({
  tone = "slate",
  children,
}: {
  tone?: keyof typeof TONES;
  children: React.ReactNode;
}) {
  return (
    <span className={`inline-block rounded px-2 py-0.5 text-xs font-medium ${TONES[tone]}`}>
      {children}
    </span>
  );
}

export function humanize(code: string): string {
  return code.toLowerCase().replaceAll("_", " ");
}

export function formatAge(
  seconds: number,
  t: Messages = en,
  locale: "en" | "fa" = "en",
): string {
  if (seconds < 60) return t.time.justNow;
  if (seconds < 3600) {
    return `${localizeDigits(String(Math.floor(seconds / 60)), locale)} ${t.time.minutesAgo}`;
  }
  if (seconds < 86400) {
    return `${localizeDigits(String(Math.floor(seconds / 3600)), locale)} ${t.time.hoursAgo}`;
  }
  return `${localizeDigits(String(Math.floor(seconds / 86400)), locale)} ${t.time.daysAgo}`;
}

/** "500.000000" -> "500", "0.2900" stays exact in meaning ("0.29"); display only. */
export function trimZeros(value: string | null): string | null {
  if (value === null || !value.includes(".")) return value;
  return value.replace(/\.?0+$/, "");
}

const RULE_ORDER: PasswordIssue[] = [
  "min_length",
  "max_bytes",
  "uppercase",
  "lowercase",
  "digit",
  "special",
  "whitespace",
];

/**
 * A checklist mirroring the server policy. It never blocks submission on its own: the API remains
 * authoritative, so a rule that drifts between the two shows up as a server error, not a dead form.
 */
export function PasswordHints({ value }: { value: string }) {
  const { t } = useI18n();
  const failed = new Set(passwordIssues(value));
  return (
    <div className="mt-1 text-xs text-slate-600">
      <p>{t.passwordPolicy.summary}</p>
      <ul className="mt-1 flex flex-wrap gap-x-3 gap-y-1">
        {RULE_ORDER.map((rule) => (
          <li
            key={rule}
            data-rule={rule}
            data-ok={failed.has(rule) ? "false" : "true"}
            className={failed.has(rule) ? "text-red-700" : "text-green-700"}
          >
            {failed.has(rule) ? "✗" : "✓"} {t.passwordPolicy.issues[rule]}
          </li>
        ))}
      </ul>
    </div>
  );
}

/**
 * Shows a credential exactly once, with an explicit warning. Passwords and reset links are never
 * fetched again from the API, so the operator has to copy them now.
 */
export function SecretOnce({
  title,
  help,
  secret,
}: {
  title: string;
  help: string;
  secret: string;
}) {
  const { t } = useI18n();
  const [copied, setCopied] = useState(false);
  async function copy() {
    try {
      await navigator.clipboard.writeText(secret);
      setCopied(true);
    } catch {
      setCopied(false); // Clipboard access can be denied; the value stays selectable.
    }
  }
  return (
    <div
      role="status"
      data-testid="secret-once"
      className="mt-3 rounded-lg border border-amber-300 bg-amber-50 p-3"
    >
      <p className="text-sm font-semibold text-amber-900">{title}</p>
      <div className="mt-2 flex flex-wrap items-center gap-2">
        <code
          dir="ltr"
          className="max-w-full select-all break-all rounded bg-white px-2 py-1 text-start font-mono text-sm"
        >
          {secret}
        </code>
        <button
          type="button"
          onClick={() => void copy()}
          className="rounded border border-amber-400 bg-white px-2 py-1 text-sm hover:bg-amber-100"
        >
          {copied ? t.platform.copied : t.platform.copy}
        </button>
      </div>
      <p className="mt-2 text-xs text-amber-900">{help}</p>
    </div>
  );
}
