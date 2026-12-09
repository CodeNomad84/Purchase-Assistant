import type { BusinessCapabilities } from "./settings";

/**
 * Pure client-side route policy. This is a usability guard only: every API endpoint authorizes
 * the request again on the server. The policy mirrors the backend's capability dependencies and
 * the read permission needed before a page's first request can succeed.
 */
export type CapabilityFlag = keyof BusinessCapabilities;

export interface RouteAccess {
  capability?: CapabilityFlag;
  /** Empty means any authenticated member of the organization. */
  permissions: readonly string[];
  /** True when any one permission is enough; otherwise every permission is required. */
  anyPermission?: boolean;
}

interface RouteRule extends RouteAccess {
  prefix: string;
  exact?: boolean;
  pattern?: RegExp;
}

const SALES_WRITE = ["customer_quote.read", "customer_quote.manage"] as const;
const CUSTOMER_READ = ["customer.read", "customer.manage"] as const;
const APPROVAL_ACCESS = ["approval.submit", "approval.review", "approval.read_all"] as const;

// Order matters: exact/pattern rules must appear before the list route whose prefix they share.
const ROUTES: ReadonlyArray<RouteRule> = [
  // Shared surfaces. Catalog data, import jobs and stored searches stay available regardless of
  // the Sales/Procurement switches.
  { prefix: "/", permissions: ["catalog.read"], exact: true },
  { prefix: "/assistant", permissions: ["catalog.read"] },
  { prefix: "/dashboard", permissions: ["catalog.read"], exact: true },
  { prefix: "/upload", permissions: ["catalog.import"] },
  { prefix: "/catalog", permissions: ["catalog.read"] },
  { prefix: "/discovery", permissions: ["catalog.read"] },
  { prefix: "/history", permissions: ["catalog.read"] },

  // Procurement module.
  { prefix: "/rfqs/new", permissions: ["inquiry.manage"], exact: true, capability: "procurement_enabled" },
  {
    prefix: "/rfqs",
    pattern: /^\/rfqs\/[^/]+\/edit\/?$/,
    permissions: ["inquiry.manage"],
    capability: "procurement_enabled",
  },
  { prefix: "/rfqs", permissions: ["inquiry.read"], capability: "procurement_enabled" },
  {
    prefix: "/quotations/new",
    permissions: ["quote.manage"],
    exact: true,
    capability: "procurement_enabled",
  },
  {
    prefix: "/quotations/import",
    permissions: ["quote.manage"],
    exact: true,
    capability: "procurement_enabled",
  },
  { prefix: "/quotations", permissions: ["quote.read"], capability: "procurement_enabled" },
  { prefix: "/comparison", permissions: ["comparison.read"], capability: "procurement_enabled" },
  {
    prefix: "/review",
    permissions: APPROVAL_ACCESS,
    anyPermission: true,
    capability: "procurement_enabled",
  },

  // Sales module.
  {
    prefix: "/customers",
    permissions: CUSTOMER_READ,
    anyPermission: true,
    capability: "sales_enabled",
  },
  { prefix: "/sales", permissions: SALES_WRITE, anyPermission: true, capability: "sales_enabled" },
  {
    prefix: "/customer-quotes",
    permissions: SALES_WRITE,
    anyPermission: true,
    capability: "sales_enabled",
  },

  // Administration. Platform administration is guarded by the platform-admin session flag.
  { prefix: "/admin/members", permissions: ["organization.members.read"] },
];

function matches(rule: RouteRule, pathname: string): boolean {
  if (rule.pattern) return rule.pattern.test(pathname);
  if (rule.exact) return pathname === rule.prefix;
  return pathname === rule.prefix || pathname.startsWith(`${rule.prefix}/`);
}

export function accessForPath(pathname: string): RouteAccess | null {
  const rule = ROUTES.find((candidate) => matches(candidate, pathname));
  if (!rule) return null;
  return {
    capability: rule.capability,
    permissions: rule.permissions,
    anyPermission: rule.anyPermission,
  };
}

export function permissionsSatisfied(
  access: RouteAccess,
  permissions: readonly string[],
): boolean {
  if (access.permissions.length === 0) return true;
  return access.anyPermission
    ? access.permissions.some((permission) => permissions.includes(permission))
    : access.permissions.every((permission) => permissions.includes(permission));
}

export type AccessBlockReason = "capability" | "permission" | null;

/**
 * Capability wins over permission so a disabled module always gets the module-unavailable
 * message. Until permissions settle - or if the permission lookup failed - authorization fails
 * open; the API remains authoritative and a transient /me failure must not hide allowed pages.
 */
export function accessBlockReason(
  pathname: string,
  capabilities: BusinessCapabilities | null,
  permissions: readonly string[],
  permissionsReady: boolean,
  permissionsFailed: boolean,
): AccessBlockReason {
  const access = accessForPath(pathname);
  if (!access) return null;
  if (capabilities && access.capability && !capabilities[access.capability]) {
    return "capability";
  }
  if (!permissionsReady || permissionsFailed) return null;
  return permissionsSatisfied(access, permissions) ? null : "permission";
}
