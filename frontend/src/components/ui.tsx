import { ApiError } from "@/lib/api";
import { messages as en, type Messages } from "@/lib/messages";
import { useI18n } from "@/lib/i18n";

export function errorText(error: unknown, m: Messages = en): string {
  if (error instanceof ApiError) {
    if (error.code === "UNREACHABLE") return m.errors.unreachable;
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

export function formatAge(seconds: number): string {
  if (seconds < 60) return "just now";
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} h ago`;
  return `${Math.floor(seconds / 86400)} d ago`;
}

export const CACHE_TEXT: Record<string, string> = {
  fetched: "Fetched now (no fresh cached result existed)",
  refreshed: "Refreshed on request (cache bypassed)",
  hit_fresh: "Served from cache (no new request was made)",
  failure_cooldown: "The last attempt failed; retry cooldown is active (no new request made)",
  recent_refresh: "This search ran only moments ago, so its result is shown instead of repeating the request",
  history: "Stored result shown as recorded (no request made)",
};

/** "500.000000" -> "500", "0.2900" stays exact in meaning ("0.29"); display only. */
export function trimZeros(value: string | null): string | null {
  if (value === null || !value.includes(".")) return value;
  return value.replace(/\.?0+$/, "");
}
