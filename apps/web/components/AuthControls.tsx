"use client";

import Link from "next/link";
import { useState } from "react";
import { Menu, X } from "lucide-react";
import { useAuth } from "@/lib/auth";

/** Header auth affordance: account, personal settings and the admin entrance. */
export function AuthControls() {
  const { user, authEnabled, logout } = useAuth();
  const admin = !authEnabled || user?.role === "admin";
  const [menuOpen, setMenuOpen] = useState(false);

  if (!authEnabled && !user) {
    return (
      <div className="flex items-center gap-1.5">
        <span className="chip" title="This library runs without accounts">
          Single-user
        </span>
        {admin && (
          <Link href="/admin" className="btn-ghost !px-3 !py-1.5">
            Admin
          </Link>
        )}
      </div>
    );
  }

  if (!user) {
    return (
      <Link href="/login" className="btn-ghost !px-3 !py-1.5">
        Sign in
      </Link>
    );
  }

  const links = [
    { href: "/my-books", label: "My books" },
    { href: "/settings", label: "Settings" },
    ...(admin ? [{ href: "/admin", label: "Admin" }] : []),
    { href: "/account", label: "Account" },
  ];

  return (
    <div className="relative flex items-center gap-1.5">
      {admin && (
        <Link href="/admin"
              className="btn-ghost hidden !px-2.5 !py-1.5 !text-xs sm:inline-flex">
          Admin
        </Link>
      )}
      <Link
        href="/my-books"
        className="hidden rounded-full px-2.5 py-1.5 text-xs font-semibold text-mist-300 transition-colors hover:bg-ink-900 hover:text-mist-100 sm:inline"
      >
        My books
      </Link>
      <Link
        href="/settings"
        className="hidden rounded-full px-2.5 py-1.5 text-xs font-semibold text-mist-300 transition-colors hover:bg-ink-900 hover:text-mist-100 sm:inline"
      >
        Settings
      </Link>
      <span className="chip hidden sm:inline-flex" title={user.email}>
        <Link href="/account" className="hover:text-mist-100">
          {user.email}
        </Link>
        {user.role === "admin" && (
          <span className="font-semibold text-mint-400">Admin</span>
        )}
      </span>
      <button
        type="button"
        className="btn-ghost hidden !px-2 !py-1 !text-xs sm:inline-flex"
        onClick={() => void logout().catch(() => {})}
      >
        Sign out
      </button>

      <button
        type="button"
        className="grid h-9 w-9 place-items-center rounded-full text-mist-300 transition-colors hover:bg-ink-900 hover:text-mist-100 sm:hidden"
        aria-label={menuOpen ? "Close account menu" : "Open account menu"}
        aria-expanded={menuOpen}
        aria-controls="mobile-account-menu"
        onClick={() => setMenuOpen((open) => !open)}
      >
        {menuOpen ? <X className="h-5 w-5" aria-hidden /> : <Menu className="h-5 w-5" aria-hidden />}
      </button>

      {menuOpen && (
        <>
          <button
            type="button"
            tabIndex={-1}
            aria-hidden
            className="fixed inset-0 z-40 cursor-default bg-ink-950/50 sm:hidden"
            onClick={() => setMenuOpen(false)}
          />
          <div
            id="mobile-account-menu"
            className="absolute right-0 top-full z-50 mt-2 w-60 rounded-xl border border-ink-700 bg-ink-900 p-1.5 shadow-xl sm:hidden"
          >
            <p className="truncate px-3 py-2 text-xs text-mist-400" title={user.email}>
              {user.email}
            </p>
            {links.map((link) => (
              <Link
                key={link.href}
                href={link.href}
                onClick={() => setMenuOpen(false)}
                className="block rounded-lg px-3 py-2.5 text-sm font-medium text-mist-300 transition-colors hover:bg-ink-800 hover:text-mist-100"
              >
                {link.label}
              </Link>
            ))}
            <button
              type="button"
              className="mt-1 w-full rounded-lg px-3 py-2.5 text-left text-sm font-medium text-rose-300 transition-colors hover:bg-ink-800"
              onClick={() => {
                setMenuOpen(false);
                void logout().catch(() => {});
              }}
            >
              Sign out
            </button>
          </div>
        </>
      )}
    </div>
  );
}
