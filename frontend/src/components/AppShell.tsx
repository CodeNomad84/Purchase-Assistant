"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useState } from "react";
import { messages as m } from "@/lib/messages";
import { useUser } from "@/lib/user";

const NAV = [
  { href: "/", label: m.nav.dashboard, enabled: true },
  { href: "/upload", label: m.nav.upload, enabled: true },
  { href: "/catalog", label: m.nav.catalog, enabled: true },
  { href: "/discovery", label: m.nav.discovery, enabled: true },
  { href: "/comparison", label: m.nav.comparison, enabled: false },
  { href: "/review", label: m.nav.review, enabled: false },
  { href: "/history", label: m.nav.history, enabled: true },
];

function isActive(pathname: string, href: string): boolean {
  return href === "/" ? pathname === "/" : pathname.startsWith(href);
}

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const { users, current, select } = useUser();
  const [open, setOpen] = useState(false);

  const nav = (
    <nav aria-label="Primary" className="flex flex-col gap-1 p-3">
      {NAV.map((item) =>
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
            Menu
          </button>
          <span className="hidden text-sm text-slate-500 md:inline">
            {m.app.tagline}
          </span>
          <label className="ml-auto flex min-w-0 items-center gap-2 text-sm">
            <span className="sr-only text-slate-600 sm:not-sr-only">{m.app.signedInAs}</span>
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
