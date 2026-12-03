"use client";

import Link from "next/link";
import { useAuth } from "@/lib/auth";

/**
 * Header auth affordance. The actual sign-in form is the dedicated /login screen;
 * this keeps the header to a single link so it never opens a second, divergent form.
 */
export function AuthControls() {
  const { user, authEnabled, logout } = useAuth();

  if (!authEnabled) {
    return (
      <span className="chip" title="Set AAB_JWT_SECRET to enable accounts">
        single-operator
      </span>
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
    <div className="flex items-center gap-2">
      <span className="chip" title={user.email}>
        <Link href="/account" className="hover:text-mist-100">
          {user.email}
        </Link>
        <span className="font-semibold text-mint-400">{user.role}</span>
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
