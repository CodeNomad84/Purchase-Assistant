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

export function apiPost<T>(
  path: string,
  body: unknown,
  devUser: string,
  extraHeaders: Record<string, string> = {},
): Promise<T> {
  return request<T>(
    path,
    {
      method: "POST",
      headers: { "Content-Type": "application/json", ...extraHeaders },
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

/** Downloads a file (e.g. the quotation import template) with the same credentials as JSON calls. */
export async function apiGetBlob(path: string, devUser?: string): Promise<Blob> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      credentials: "include",
      headers: devUser && devIdentityAllowed ? { "X-Dev-User": devUser } : {},
      cache: "no-store",
    });
  } catch {
    throw new ApiError(0, "UNREACHABLE", "unreachable");
  }
  if (!response.ok) throw new ApiError(response.status, "ERROR", response.statusText);
  return response.blob();
}

export function apiUpload<T>(path: string, form: FormData, devUser: string): Promise<T> {
  return request<T>(path, { method: "POST", body: form }, devUser);
}

export interface DownloadedFile {
  blob: Blob;
  /** The server's Content-Disposition header (the API must expose it to cross-origin clients). */
  filename: string | null;
}

/**
 * Downloads a generated file (customer quotation PDF/Word) with the same credentials and derived
 * errors as JSON calls, so a 403/404 is reported in the page instead of navigating to a raw body.
 */
export async function apiDownload(path: string, devUser?: string): Promise<DownloadedFile> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      credentials: "include",
      headers: devUser && devIdentityAllowed ? { "X-Dev-User": devUser } : {},
      cache: "no-store",
    });
  } catch {
    throw new ApiError(0, "UNREACHABLE", "unreachable");
  }
  if (!response.ok) {
    let code = "ERROR";
    let message = response.statusText;
    try {
      const body = (await response.json()) as { error?: { code?: string; message?: string } };
      code = body.error?.code ?? code;
      message = body.error?.message ?? message;
    } catch {
      /* the error body may not be JSON (e.g. generated by a proxy) */
    }
    if (response.status === 401) unauthorizedListeners.forEach((l) => l());
    throw new ApiError(response.status, code, message);
  }
  return {
    blob: await response.blob(),
    filename: response.headers.get("Content-Disposition"),
  };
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

/** Returned once: the generated password is never stored in plaintext or shown again. */
export interface ProvisionedOrganization extends PlatformOrganization {
  initial_admin_password: string | null;
}

export interface PlatformAdministrator {
  user_id: string;
  email: string;
  display_name: string;
  signed_in_before: boolean;
}

export interface AdminPasswordReset {
  mode: "temporary" | "link";
  email: string;
  temporary_password: string | null;
  reset_url: string | null;
  expires_at: string | null;
}

export interface PlatformBackup {
  filename: string;
  size_bytes: number;
  created_at: string;
}

export interface ResetTokenInfo {
  valid: boolean;
  email: string | null;
  expires_at: string | null;
}

// ---- Comparison and review & approval -------------------------------------------------------

export interface ComparableInquiry {
  inquiry_id: string;
  reference: string;
  title: string | null;
  review_status: string;
  quote_count: number;
}

export interface ComparisonListItem {
  id: string;
  inquiry_reference: string;
  title: string | null;
  status: "draft" | "recommended";
  version: number;
  quote_count: number;
  has_recommendation: boolean;
  updated_at: string;
}

export interface Criteria {
  price_weight: string;
  lead_time_weight: string;
}

export interface LinePrice {
  line_number: number;
  description: string;
  quantity: string;
  unit: string | null;
  unit_price: string | null;
  quoted_quantity: string | null;
  quoted_unit: string | null;
}

export interface EntryResult {
  quote_id: string;
  quotation_reference: string | null;
  quote_revision_id: string;
  revision_number: number;
  supplier_id: string;
  supplier_name: string;
  supplier_status: string;
  source: {
    currency: string;
    total_amount: string;
    lead_time_days: number | null;
    quoted_on: string | null;
    valid_until: string | null;
    payment_terms: string | null;
  };
  price_score: string | null;
  lead_time_score: string | null;
  weighted_score: string | null;
  rank: number | null;
  complete: boolean;
  recommendable: boolean;
  flags: string[];
  lines: LinePrice[] | null;
}

export interface CurrencyGroup {
  currency: string;
  entries: EntryResult[];
  ranked_count: number;
}

export interface ComparisonResult {
  groups: CurrencyGroup[];
  cross_currency: boolean;
  incomplete_count: number;
}

export interface Recommendation {
  quote_id: string;
  quote_revision_id: string;
  supplier_name: string;
  rationale: string;
  recommended_by_user_id: string;
  recommended_at: string;
  is_approved_decision: boolean;
}

export interface ApprovalSummary {
  id: string;
  status: string;
  comparison_version: number;
  is_current: boolean;
  created_at: string;
}

export interface Comparison {
  id: string;
  inquiry_id: string;
  inquiry_reference: string;
  inquiry_title: string | null;
  inquiry_review_status: string;
  title: string | null;
  status: "draft" | "recommended";
  version: number;
  criteria: Criteria;
  lines: { line_number: number; description: string; quantity: string; unit: string | null }[];
  result: ComparisonResult;
  recommendation: Recommendation | null;
  approvals: ApprovalSummary[];
  created_at: string;
  updated_at: string;
}

export interface PolicyStep {
  name: string;
  stage: number;
  role_id: string;
  role_name: string;
  department: string | null;
  required_approvals: number;
  eligible_reviewers: number;
}

export interface ApprovalPolicy {
  reviewer_roles: { id: string; name: string }[];
  configured: boolean;
  name: string;
  version: number | null;
  block_self_approval: boolean;
  steps: PolicyStep[];
}

export interface StepDecisionOut {
  id: string;
  actor_name: string;
  decision: "approved" | "rejected" | "changes_requested";
  comment: string | null;
  decided_at: string;
}

export interface ApprovalStep {
  id: string;
  stage: number;
  name: string;
  role_name: string;
  department: string | null;
  required_approvals: number;
  status: "waiting" | "active" | "approved" | "closed";
  approvals: number;
  decisions: StepDecisionOut[];
  can_decide: boolean;
}

export interface ApprovalHistoryEvent {
  at: string;
  kind: "submitted" | "decision" | "superseded" | "completed";
  actor_name: string | null;
  detail: Record<string, unknown>;
}

export interface Approval {
  id: string;
  comparison_id: string;
  comparison_version: number;
  comparison_is_current: boolean;
  inquiry_reference: string;
  status: "pending" | "approved" | "rejected" | "changes_requested" | "superseded";
  requested_by_name: string;
  note: string | null;
  payload: { recommendation?: Recommendation; result?: ComparisonResult } & Record<string, unknown>;
  payload_sha256: string;
  block_self_approval: boolean;
  steps: ApprovalStep[];
  history: ApprovalHistoryEvent[];
  created_at: string;
  completed_at: string | null;
  creates_purchase_order: boolean;
}

export interface ApprovalListItem {
  id: string;
  comparison_id: string;
  inquiry_reference: string;
  title: string | null;
  supplier_name: string | null;
  status: string;
  requested_by_name: string;
  created_at: string;
  active_steps: string[];
  can_act: boolean;
}

// ---- Quotations -----------------------------------------------------------------------------
export interface QuotationInquiryLine {
  line_number: number;
  description: string;
  quantity: string;
  unit: string | null;
}

export interface QuotationOptions {
  inquiries: {
    id: string;
    reference: string;
    title: string | null;
    status: string;
    lines: QuotationInquiryLine[];
  }[];
  suppliers: { id: string; name: string; status: string; eligible: boolean }[];
}

export interface QuotationListItem {
  id: string;
  inquiry_id: string;
  inquiry_reference: string;
  supplier_id: string;
  supplier_name: string;
  supplier_status: string;
  quotation_reference: string | null;
  status: string;
  revision_count: number;
  currency: string;
  total_amount: string;
  valid_until: string | null;
  is_expired: boolean;
  updated_at: string;
}

export interface QuotationLine {
  line_number: number;
  description: string;
  requested_quantity: string;
  requested_unit: string | null;
  quantity: string;
  unit: string | null;
  unit_price: string;
  line_total: string;
  quantity_differs: boolean;
  unit_differs: boolean;
}

export interface QuotationRevision {
  id: string;
  revision_number: number;
  currency: string;
  total_amount: string;
  lead_time_days: number | null;
  quoted_on: string | null;
  valid_until: string | null;
  payment_terms: string | null;
  lines: QuotationLine[] | null;
  lines_missing: number[];
  is_expired: boolean;
  revision_reason: string | null;
  source_kind: string;
  source_document_id: string | null;
  created_at: string;
}

export interface Quotation {
  id: string;
  inquiry_id: string;
  inquiry_reference: string;
  supplier_id: string;
  supplier_name: string;
  supplier_status: string;
  quotation_reference: string | null;
  status: string;
  revisions: QuotationRevision[];
  warnings: string[];
  created_at: string;
  updated_at: string;
}

export interface QuotationImportGroup {
  index: number;
  inquiry_reference: string;
  supplier_name: string;
  quotation_reference: string;
  action: "create" | "revise" | "unchanged" | "rejected";
  status: "accepted" | "review" | "rejected" | "skipped";
  currency: string | null;
  total_amount: string | null;
  previous_total: string | null;
  previous_currency: string | null;
  existing_revision: number | null;
  line_count: number;
  rows: number[];
  issues: Issue[];
}

export interface QuotationImportRow {
  row: number;
  sheet: string;
  group_index: number | null;
  status: "accepted" | "review" | "rejected" | "skipped";
  values: Record<string, string | null>;
  issues: Issue[];
}

export interface QuotationImportPreview {
  file: ImportPreview["file"];
  processing: ImportPreview["processing"];
  file_errors: Issue[];
  fields: FieldSpec[];
  columns: string[];
  mapping: Record<string, string>;
  ambiguous: Record<string, string[]>;
  unmapped_columns: string[];
  missing_required: string[];
  counts: Record<string, number>;
  groups: QuotationImportGroup[];
  groups_truncated: boolean;
  rows: QuotationImportRow[];
  rows_truncated: boolean;
  preview_sha256: string | null;
  can_confirm: boolean;
  requires_acknowledgement: boolean;
  requires_revision_acknowledgement: boolean;
}

export interface QuotationImportJob {
  id: string;
  status: "preview" | "confirmed" | "cancelled" | "failed";
  filename: string;
  created_at: string;
  confirmed_at: string | null;
  duplicate_of_confirmed_import: boolean;
  preview: QuotationImportPreview;
  summary: Record<string, number>;
}

// ---- RFQs (purchase requests) -----------------------------------------------------------------
export type RfqStatus =
  | "draft"
  | "imported"
  | "open"
  | "evaluation"
  | "approval_pending"
  | "approved"
  | "rejected"
  | "closed"
  | "cancelled";

export interface RfqLine {
  line_number: number;
  description: string;
  specification: string | null;
  quantity: string;
  unit: string | null;
  needed_by: string | null;
}

export interface RfqListItem {
  id: string;
  reference: string;
  title: string | null;
  status: RfqStatus;
  requester_name: string | null;
  line_count: number;
  quote_count: number;
  created_at: string;
  updated_at: string;
}

export interface RfqPage {
  items: RfqListItem[];
  total: number;
}

export interface RfqEvent {
  action: string;
  actor_name: string | null;
  from_status: string | null;
  to_status: string | null;
  trigger: string | null;
  reason: string | null;
  created_at: string;
}

export interface Rfq {
  id: string;
  reference: string;
  title: string | null;
  description: string | null;
  status: RfqStatus;
  version: number;
  requester_id: string | null;
  requester_name: string | null;
  lines: RfqLine[];
  quotes: {
    id: string;
    supplier_name: string;
    quotation_reference: string | null;
    status: string;
    currency: string;
    total_amount: string;
    revision_count: number;
  }[];
  comparisons: { id: string; title: string | null; status: string; version: number; has_recommendation: boolean }[];
  approvals: { id: string; comparison_id: string; status: string; created_at: string }[];
  history: RfqEvent[];
  can_edit: boolean;
  allowed_actions: string[];
  created_at: string;
  updated_at: string;
}

// ---- sales (customers, sales requests and the quotations we send to customers) -----------------
export type SalesRequestStatus =
  | "draft"
  | "open"
  | "sent"
  | "accepted"
  | "rejected"
  | "closed"
  | "cancelled";
export type SalesRequestOrigin = "email" | "manual" | "internal";
export type CustomerQuoteStatus =
  | "draft"
  | "ready"
  | "sent"
  | "accepted"
  | "rejected"
  | "expired"
  | "superseded";

export interface Customer {
  id: string;
  organization_id: string;
  name: string;
  contact_name: string | null;
  email: string | null;
  phone: string | null;
  country_code: string | null;
  currency: string | null;
  notes: string | null;
  is_demo: boolean;
  created_at: string;
  updated_at: string;
}

export interface CustomerListItem {
  id: string;
  name: string;
  contact_name: string | null;
  email: string | null;
  country_code: string | null;
  currency: string | null;
  created_at: string;
}

export interface CustomerPage {
  items: CustomerListItem[];
  total: number;
}

/** The editable customer attributes. The name is set on creation and never changed afterwards. */
export interface CustomerFields {
  contact_name: string | null;
  email: string | null;
  phone: string | null;
  country_code: string | null;
  currency: string | null;
  notes: string | null;
}

export interface CustomerCreateInput extends CustomerFields {
  name: string;
}

export interface SalesRequestListItem {
  id: string;
  reference: string;
  title: string | null;
  customer_name: string;
  status: SalesRequestStatus;
  origin: SalesRequestOrigin;
  created_at: string;
  updated_at: string;
}

export interface SalesRequestPage {
  items: SalesRequestListItem[];
  total: number;
}

export interface SalesRequestCreateInput {
  customer_id: string;
  reference?: string;
  title?: string;
  description?: string;
  currency?: string;
}

export interface CustomerQuoteLink {
  id: string;
  reference: string | null;
  status: CustomerQuoteStatus;
  currency: string;
  total_amount: string;
  revision_count: number;
}

export interface SalesRequest {
  id: string;
  customer_id: string;
  customer_name: string;
  reference: string;
  title: string | null;
  description: string | null;
  origin: SalesRequestOrigin;
  status: SalesRequestStatus;
  version: number;
  currency: string | null;
  quotes: CustomerQuoteLink[];
  can_edit: boolean;
  allowed_actions: string[];
  created_at: string;
  updated_at: string;
}

export interface CustomerQuoteLine {
  line_number: number;
  description: string;
  quantity: string;
  unit: string | null;
  unit_price: string;
  line_total: string;
}

export interface CustomerQuoteRevision {
  revision_number: number;
  currency: string;
  total_amount: string;
  quoted_on: string | null;
  valid_until: string | null;
  lines: CustomerQuoteLine[];
  terms: string | null;
  notes: string | null;
  created_at: string;
}

export interface CustomerQuote {
  id: string;
  sales_request_id: string;
  reference: string | null;
  status: CustomerQuoteStatus;
  version: number;
  revisions: CustomerQuoteRevision[];
  created_at: string;
  updated_at: string;
}

export interface CustomerQuoteLineInput {
  description: string;
  quantity: string;
  unit: string;
  unit_price: string;
}

export interface CustomerQuoteRevisionInput {
  currency: string;
  valid_until: string;
  quoted_on?: string;
  lines: CustomerQuoteLineInput[];
  terms?: string;
  notes?: string;
}
