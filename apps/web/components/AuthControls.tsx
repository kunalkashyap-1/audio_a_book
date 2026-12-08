"use client";

import Link from "next/link";
import { useAuth } from "@/lib/auth";

/** Header auth affordance: account, personal settings and the admin entrance. */
export function AuthControls() {
  const { user, authEnabled, logout } = useAuth();
  const admin = !authEnabled || user?.role === "admin";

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

  return (
    <div className="flex items-center gap-1.5">
      {admin && (
        <Link href="/admin" className="btn-ghost !px-2.5 !py-1.5 !text-xs">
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
      <span className="chip" title={user.email}>
        <Link href="/account" className="hover:text-mist-100">
          {user.email}
        </Link>
        {user.role === "admin" && (
          <span className="font-semibold text-mint-400">Admin</span>
        )}
      </span>
      <button
        type="button"
        className="btn-ghost !px-2 !py-1 !text-xs"
        onClick={() => void logout().catch(() => {})}
      >
        Sign out
      </button>
    </div>
  );
}
