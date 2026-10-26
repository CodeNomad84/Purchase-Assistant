const API_BASE = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:5000";

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
  ) {
    super(message);
  }
}

export interface PriceSpread {
  product_id: string;
  product_name: string;
  currency: string;
  supplier_count: number;
  lowest: string;
  highest: string;
  spread_percent: string;
}

export interface ActivityItem {
  id: string;
  action: string;
  entity_type: string;
  entity_id: string | null;
  actor_name: string | null;
  summary: string;
  created_at: string;
}

export interface Dashboard {
  is_demo_environment: boolean;
  total_requests: number;
  awaiting_review: number;
  pending_approvals: number;
  supplier_candidates: number;
  products: number;
  price_spreads: PriceSpread[];
  recent_activity: ActivityItem[];
}

export interface AuthOrganization {
  id: string;
  name: string;
}

export interface AuthSession {
  authenticated: boolean;
  auth_mode: "session" | "development" | "none";
  login_available: boolean;
  dev_auth_enabled: boolean;
  user: { email: string; display_name: string } | null;
  is_platform_admin: boolean;
  organization: AuthOrganization | null;
  organizations: AuthOrganization[];
  needs_organization: boolean;
  csrf_token: string | null;
  expires_at: string | null;
}

export interface DevUser {
  email: string;
  display_name: string;
  roles: string[];
}

// Session state shared with the UserProvider. The browser holds only an HttpOnly cookie; the CSRF
// token lives in memory (never localStorage) and is re-read from /auth/session after a reload.
let csrfToken: string | null = null;
let devIdentityAllowed = false;
const unauthorizedListeners = new Set<() => void>();

export function setCsrfToken(token: string | null): void {
  csrfToken = token;
}

/** Local development only: lets requests carry X-Dev-User when the server reports dev auth. */
export function setDevIdentityAllowed(allowed: boolean): void {
  devIdentityAllowed = allowed;
}

export function onUnauthorized(listener: () => void): () => void {
  unauthorizedListeners.add(listener);
  return () => unauthorizedListeners.delete(listener);
}

export function apiBase(): string {
  return API_BASE;
}

async function request<T>(path: string, init: RequestInit, devUser?: string): Promise<T> {
  let response: Response;
  const method = (init.method ?? "GET").toUpperCase();
  const unsafe = method !== "GET" && method !== "HEAD";
  try {
    response = await fetch(`${API_BASE}${path}`, {
      ...init,
      credentials: "include",
      headers: {
        ...(init.headers ?? {}),
        ...(devUser && devIdentityAllowed ? { "X-Dev-User": devUser } : {}),
        ...(unsafe && csrfToken ? { "X-CSRF-Token": csrfToken } : {}),
      },
      cache: "no-store",
    });
  } catch {
    throw new ApiError(0, "UNREACHABLE", "unreachable");
  }
  if (!response.ok) {
    let code = "ERROR";
    let message = response.statusText;
    try {
      const body = (await response.json()) as {
        error?: { code?: string; message?: string };
      };
      code = body.error?.code ?? code;
      message = body.error?.message ?? message;
    } catch {
      /* non-JSON error body */
    }
    if (response.status === 401) unauthorizedListeners.forEach((l) => l());
    throw new ApiError(response.status, code, message);
  }
  return (await response.json()) as T;
}

export function apiGet<T>(path: string, devUser?: string): Promise<T> {
  return request<T>(path, {}, devUser);
}

export function apiPost<T>(path: string, body: unknown, devUser: string): Promise<T> {
  return request<T>(
    path,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    },
    devUser,
  );
}

export function apiPostNoUser<T>(path: string, body: unknown): Promise<T> {
  return request<T>(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export function apiPut<T>(path: string, body: unknown, devUser: string): Promise<T> {
  return request<T>(
    path,
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    },
    devUser,
  );
}

export interface Me {
  email: string;
  organization_name: string;
  roles: string[];
  permissions: string[];
}

export function apiUpload<T>(path: string, form: FormData, devUser: string): Promise<T> {
  return request<T>(path, { method: "POST", body: form }, devUser);
}

export interface Issue {
  code: string;
  message: string;
  field: string | null;
  severity: "error" | "warning";
}

export interface FieldSpec {
  key: string;
  label: string;
  required: boolean;
}

export interface PreviewRow {
  row: number;
  sheet: string;
  action: "create" | "match" | "same_product" | "duplicate_row" | "rejected";
  status: "accepted" | "review" | "rejected" | "skipped";
  values: Record<string, string | null>;
  flags: string[];
  candidates: string[];
  issues: Issue[];
}

export interface ImportPreview {
  file: {
    name: string;
    kind: string;
    size_bytes: number;
    sha256: string;
    parser_name: string | null;
    parser_version: string | null;
    parse_status: string;
  };
  processing: { method: string; ocr_used: boolean; llm_used: boolean; malware_scan: string };
  options: { encoding: string | null; delimiter: string | null };
  file_errors: Issue[];
  fields: FieldSpec[];
  columns: string[];
  mapping: Record<string, string>;
  ambiguous: Record<string, string[]>;
  unmapped_columns: string[];
  counts: Record<string, number>;
  issue_counts: Record<string, number>;
  rows: PreviewRow[];
  rows_truncated: boolean;
  preview_sha256: string | null;
  can_confirm: boolean;
  requires_acknowledgement: boolean;
}

export interface ImportJob {
  id: string;
  status: "preview" | "confirmed" | "cancelled" | "failed";
  filename: string;
  created_at: string;
  confirmed_at: string | null;
  duplicate_of_confirmed_import: boolean;
  preview: ImportPreview;
  summary: Record<string, number>;
}

export interface ImportListItem {
  id: string;
  status: string;
  filename: string;
  kind: string;
  created_at: string;
  rows_total: number;
  summary: Record<string, number>;
}

export interface PriceRange {
  currency: string;
  lowest: string;
  highest: string;
  quotes: number;
}

export interface Product {
  id: string;
  name: string;
  description: string | null;
  product_code: string | null;
  manufacturer: string | null;
  model: string | null;
  category: string | null;
  unit_of_measure: string | null;
  needs_review: boolean;
  review_codes: string[];
  is_demo: boolean;
  source_name: string | null;
  updated_at: string;
  supplier_count: number;
  price_ranges: PriceRange[];
}

export interface ProductPage {
  items: Product[];
  total: number;
  page: number;
  page_size: number;
}

export interface ProductQuote {
  id: string;
  supplier_name: string;
  supplier_status: string;
  unit_price: string;
  currency: string;
  quantity: string | null;
  unit_of_measure: string | null;
  moq: string | null;
  lead_time_days: number | null;
  quoted_on: string | null;
  source_name: string | null;
  is_demo: boolean;
}

export interface ProductDetail {
  product: Product;
  aliases: string[];
  suppliers: { supplier_id: string; name: string; status: string; country_code: string | null; is_demo: boolean }[];
  quotes: ProductQuote[];
  review_reasons: { code: string; candidate_products: string[] }[];
  provenance: Record<string, unknown> | null;
}

export interface SearchIdentity {
  query: string;
  normalized_query: string;
  product_code: string | null;
  manufacturer: string | null;
  model: string | null;
  specification: string | null;
  region: string | null;
  currency: string | null;
  catalog_product_id: string | null;
  basis: "catalog product" | "typed input";
}

export interface InternalMatch {
  product: Product;
  reason: "exact product code" | "exact name" | "text match";
}

export interface HistoricalQuote {
  product_id: string;
  product_name: string;
  quote: ProductQuote;
}

export interface CacheInfo {
  search_id: string;
  kind: "discovery" | "availability";
  provider: string;
  is_demo: boolean;
  status: "completed" | "failed";
  cache_status:
    | "fetched"
    | "refreshed"
    | "hit_fresh"
    | "failure_cooldown"
    | "recent_refresh"
    | "history";
  retrieved_at: string;
  refresh_after: string;
  age_seconds: number;
  fresh: boolean;
  forced_refresh: boolean;
  errors: { code: string; message: string }[];
}

export interface Availability {
  state: "available" | "unavailable" | "unknown" | "stale";
  label: string;
  evidence: string | null;
  checked_at: string | null;
  valid_until: string | null;
  is_demo: boolean;
}

export interface Candidate {
  result_id: string;
  supplier_name: string | null;
  source_host: string;
  source_url: string;
  title: string | null;
  snippet: string | null;
  reported_price: string | null;
  currency: string | null;
  moq: string | null;
  lead_time_days: number | null;
  observed_at: string;
  availability: Availability;
  known_supplier: { id: string; name: string; status: string } | null;
  uncertainty: string[];
}

export interface SearchResponse {
  search_id: string | null;
  identity: SearchIdentity;
  internal_matches: InternalMatch[];
  historical_quotes: HistoricalQuote[];
  external: {
    mode: "demo" | "live";
    provider: string;
    requested: boolean;
    notice: string;
    discovery: CacheInfo | null;
    availability: CacheInfo | null;
    candidates: Candidate[];
  };
  previous_runs: {
    id: string;
    retrieved_at: string;
    status: string;
    forced_refresh: boolean;
    result_count: number;
    provider: string;
  }[];
}

export interface SearchRequestBody {
  query?: string;
  product_code?: string;
  manufacturer?: string;
  model?: string;
  specification?: string;
  region?: string;
  currency?: string;
  product_id?: string;
  refresh?: boolean;
  external?: boolean;
}

export interface HistoryItem {
  id: string;
  query: string;
  normalized_query: string;
  provider: string;
  is_demo: boolean;
  status: string;
  retrieved_at: string;
  refresh_after: string;
  age_seconds: number;
  fresh: boolean;
  result_count: number;
  source_hosts: string[];
  forced_refresh: boolean;
  error_codes: string[];
  cache_key: string;
  run_count_for_query: number;
}

export interface RoleRef {
  id: string;
  name: string;
}

export interface Member {
  user_id: string;
  email: string;
  display_name: string;
  status: "active" | "deactivated";
  job_title: string | null;
  department: string | null;
  roles: RoleRef[];
  signed_in_before: boolean;
  created_at: string;
  deactivated_at: string | null;
}

export interface RoleInfo {
  id: string;
  name: string;
  description: string | null;
  template_key: string | null;
  permissions: string[];
  member_count: number;
}

export interface RolesOverview {
  roles: RoleInfo[];
  permissions: { code: string; description: string | null }[];
}

export interface PlatformOrganization {
  id: string;
  name: string;
  slug: string;
  status: "active" | "suspended";
  active_members: number;
  active_admins: number;
  created_at: string;
}
