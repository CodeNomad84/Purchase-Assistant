"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { useI18n } from "@/lib/i18n";
import { parseLocale } from "@/lib/locale";
import { loginUrl, useUser } from "@/lib/user";

function isActive(pathname: string, href: string): boolean {
  return href === "/" ? pathname === "/" : pathname.startsWith(href);
}

function Centered({ children }: { children: React.ReactNode }) {
  return (
    <main className="mx-auto flex min-h-screen max-w-md flex-col justify-center gap-4 p-6">
      {children}
    </main>
  );
}

/** Renders nothing protected until the session is verified and an organization is active. */
function AuthGate({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const { status, loginAvailable, authError, organizations, account, selectOrganization, logout } =
    useUser();
  const { t: m } = useI18n();
  const autoRedirect = status === "anonymous" && loginAvailable && !authError;
  useEffect(() => {
    if (autoRedirect) window.location.assign(loginUrl(pathname || "/"));
  }, [autoRedirect, pathname]);

  if (status === "authenticated") return <>{children}</>;
  if (status === "loading") {
    return (
      <Centered>
        <p role="status">{m.auth.checking}</p>
      </Centered>
    );
  }
  if (status === "needs_organization") {
    return (
      <Centered>
        <h1 className="text-xl font-semibold">{m.auth.chooseOrgTitle}</h1>
        <p className="text-sm text-slate-600">{m.auth.chooseOrgIntro}</p>
        <ul className="space-y-2">
          {organizations.map((o) => (
            <li key={o.id}>
              <button
                type="button"
                className="w-full rounded border border-slate-300 bg-white px-3 py-2 text-start hover:bg-slate-50"
                onClick={() => void selectOrganization(o.id)}
              >
                {o.name}
              </button>
            </li>
          ))}
        </ul>
        <p className="text-xs text-slate-500">
          {m.auth.signedInAs} {account?.email}{" "}
          <button type="button" className="underline" onClick={() => void logout()}>
            {m.auth.signOut}
          </button>
        </p>
      </Centered>
    );
  }
  if (autoRedirect) {
    return (
      <Centered>
        <p role="status">{m.auth.redirecting}</p>
      </Centered>
    );
  }
  const message = authError ? (m.auth.errors[authError] ?? m.auth.errors.failed) : null;
  return (
    <Centered>
      <h1 className="text-xl font-semibold">{m.auth.signInTitle}</h1>
      {message && (
        <p role="alert" data-testid="auth-error" className="rounded border border-red-200 bg-red-50 p-3 text-sm text-red-800">
          {message}
        </p>
      )}
      {loginAvailable ? (
        <>
          <p className="text-sm text-slate-600">{m.auth.signInIntro}</p>
          <button
            type="button"
            className="rounded bg-blue-700 px-4 py-2 font-medium text-white hover:bg-blue-800"
            onClick={() => window.location.assign(loginUrl("/"))}
          >
            {m.auth.signIn}
          </button>
        </>
      ) : (
        !message && <p className="text-sm text-slate-600">{m.auth.errors.unavailable}</p>
      )}
    </Centered>
  );
}

export function AppShell({ children }: { children: React.ReactNode }) {
  return (
    <AuthGate>
      <Shell>{children}</Shell>
    </AuthGate>
  );
}

function Shell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const {
    users,
    current,
    select,
    devAuth,
    organization,
    organizations,
    logout,
    selectOrganization,
    permissions,
    isPlatformAdmin,
  } = useUser();
  const [signingOut, setSigningOut] = useState(false);
  const [open, setOpen] = useState(false);
  const { t: m, personal, setPersonal, org } = useI18n();
  const NAV = [
    { href: "/", label: m.nav.dashboard, enabled: true },
    { href: "/upload", label: m.nav.upload, enabled: true },
    { href: "/catalog", label: m.nav.catalog, enabled: true },
    { href: "/discovery", label: m.nav.discovery, enabled: true },
    {
      href: "/rfqs",
      label: m.nav.rfqs,
      enabled: true,
      hidden: !permissions.includes("inquiry.read"),
    },
    {
      href: "/quotations",
      label: m.nav.quotations,
      enabled: true,
      hidden: !permissions.includes("quote.read"),
    },
    {
      href: "/customers",
      label: m.nav.customers,
      enabled: true,
      hidden: !permissions.some((p) => ["customer.read", "customer.manage"].includes(p)),
    },
    {
      href: "/sales/requests",
      label: m.nav.sales,
      enabled: true,
      hidden: !permissions.some((p) =>
        ["customer_quote.read", "customer_quote.manage"].includes(p),
      ),
    },
    {
      href: "/comparison",
      label: m.nav.comparison,
      enabled: true,
      hidden: !permissions.includes("comparison.read"),
    },
    {
      href: "/review",
      label: m.nav.review,
      enabled: true,
      hidden: !permissions.some((p) =>
        ["approval.submit", "approval.review", "approval.read_all"].includes(p),
      ),
    },
    { href: "/history", label: m.nav.history, enabled: true },
    { href: "/settings", label: m.nav.settings, enabled: true },
    {
      href: "/admin/members",
      label: m.nav.members,
      enabled: true,
      hidden: !permissions.includes("organization.members.read"),
    },
    { href: "/admin/platform", label: m.nav.platform, enabled: true, hidden: !isPlatformAdmin },
  ].filter((item) => !("hidden" in item && item.hidden));
  const platformOnly = isPlatformAdmin && !organization;
  const visibleNav = platformOnly ? NAV.filter((item) => item.href === "/admin/platform") : NAV;
  useEffect(() => {
    if (platformOnly && pathname !== "/admin/platform") router.replace("/admin/platform");
  }, [platformOnly, pathname, router]);

  const nav = (
    <nav aria-label={m.app.primaryNav} className="flex flex-col gap-1 p-3">
      {visibleNav.map((item) =>
        item.enabled ? (
          <Link
            key={item.href}
            href={item.href}
            aria-current={isActive(pathname, item.href) ? "page" : undefined}
            onClick={() => setOpen(false)}
            className={`rounded px-3 py-2 text-sm font-medium ${
              isActive(pathname, item.href)
                ? "bg-blue-700 text-white"
                : "text-slate-200 hover:bg-slate-700"
            }`}
          >
            {item.label}
          </Link>
        ) : (
          <span
            key={item.href}
            aria-disabled="true"
            title={m.nav.comingSoon}
            className="cursor-not-allowed rounded px-3 py-2 text-sm text-slate-500"
          >
            {item.label}
          </span>
        ),
      )}
    </nav>
  );

  return (
    <div className="min-h-screen md:flex">
      <a
        href="#main"
        className="sr-only focus:not-sr-only focus:absolute focus:z-50 focus:bg-white focus:p-2"
      >
        {m.app.skipToContent}
      </a>
      <aside className="hidden w-60 shrink-0 bg-slate-900 md:block">
        <div className="px-6 py-5 text-base font-semibold text-white">
          {m.app.title}
        </div>
        {nav}
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <div
          role="note"
          className="bg-amber-100 px-4 py-2 text-center text-xs font-semibold text-amber-900"
        >
          {m.app.demoBanner}
        </div>
        <header className="flex items-center justify-between gap-3 border-b border-slate-200 bg-white px-4 py-3">
          <button
            type="button"
            className="rounded border border-slate-300 px-3 py-1.5 text-sm md:hidden"
            aria-expanded={open}
            aria-controls="mobile-nav"
            onClick={() => setOpen((v) => !v)}
          >
            {m.app.menu}
          </button>
          <span className="hidden text-sm text-slate-500 md:inline">
            {m.app.tagline}
          </span>
          {devAuth ? (
            <label className="ms-auto flex min-w-0 items-center gap-2 text-sm">
              <span className="rounded bg-amber-200 px-1.5 py-0.5 text-xs font-semibold text-amber-900">
                DEV
              </span>
              <span className="sr-only text-slate-600 sm:not-sr-only">{m.auth.devIdentity}</span>
              <select
                className="min-w-0 max-w-[12rem] rounded border border-slate-300 bg-white px-2 py-1.5 sm:max-w-[16rem]"
                value={current?.email ?? ""}
                onChange={(e) => select(e.target.value)}
                disabled={users.length === 0}
                title={m.app.devAuthNote}
              >
                {users.length === 0 && <option value="">—</option>}
                {users.map((u) => (
                  <option key={u.email} value={u.email}>
                    {u.display_name}
                  </option>
                ))}
              </select>
            </label>
          ) : (
            <div className="ms-auto flex min-w-0 items-center gap-3 text-sm" data-testid="identity">
              <span className="min-w-0 truncate" title={current?.email}>
                <span className="font-medium">{current?.display_name}</span>
                {organization && (
                  <span className="text-slate-500">
                    {" · "}
                    <span data-testid="active-org">{organization.name}</span>
                  </span>
                )}
              </span>
              {organizations.length > 1 && organization && (
                <select
                  aria-label={m.auth.switchOrg}
                  className="max-w-[10rem] rounded border border-slate-300 bg-white px-2 py-1"
                  value={organization.id}
                  onChange={(e) => void selectOrganization(e.target.value)}
                >
                  {organizations.map((o) => (
                    <option key={o.id} value={o.id}>
                      {o.name}
                    </option>
                  ))}
                </select>
              )}
              <button
                type="button"
                disabled={signingOut}
                className="rounded border border-slate-300 px-2 py-1 hover:bg-slate-50"
                onClick={() => {
                  setSigningOut(true);
                  void logout();
                }}
              >
                {signingOut ? m.auth.signingOut : m.auth.signOut}
              </button>
            </div>
          )}
          <label className="flex items-center gap-2 text-sm">
            <span className="sr-only text-slate-600 sm:not-sr-only">{m.app.language}</span>
            <select
              className="rounded border border-slate-300 bg-white px-2 py-1.5"
              value={personal ?? ""}
              onChange={(e) => setPersonal(parseLocale(e.target.value))}
            >
              <option value="">
                {m.app.languageOrg}
                {org ? ` (${org.settings.language === "fa" ? "فارسی" : "English"})` : ""}
              </option>
              <option value="fa">فارسی</option>
              <option value="en">English</option>
            </select>
          </label>
        </header>
        {open && (
          <div id="mobile-nav" className="bg-slate-900 md:hidden">
            {nav}
          </div>
        )}
        <main id="main" className="mx-auto w-full max-w-6xl flex-1 p-4 md:p-8">
          {children}
        </main>
      </div>
    </div>
  );
}
