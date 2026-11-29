"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import type { Health } from "@aab/contracts";
import { AuthControls } from "./AuthControls";
import { CoverTile } from "./CoverTile";
import { useAuth } from "@/lib/auth";

export function Header({ health }: { health: Health | null }) {
  const pathname = usePathname();
  const { user } = useAuth();
  const queue = health?.queue ?? {};
  const queued = typeof queue.queued === "number" ? queue.queued : 0;
  const running = typeof queue.running === "number" ? queue.running : 0;

  const status = health
    ? `${health.speech} · ${health.provider} · ${queued} queued, ${running} running` +
      (health.auth_required ? " · accounts available" : "")
    : "offline";

  // Admin panel is a separate panel: only signed-in admins see the link; on
  // single-operator instances (no accounts) the operator opens /admin by URL.
  const isAdmin = user?.role === "admin";
  const nav = [
    { href: "/", label: "Listen" },
    { href: "/library", label: "Library" },
    ...(isAdmin ? [{ href: "/admin", label: "Admin" }] : []),
  ];

  return (
    <header className="sticky top-0 z-30 border-b border-ink-800/60 bg-ink-950/85 backdrop-blur">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3 sm:px-5">
        <Link href="/" className="flex items-center gap-2.5">
          <CoverTile seed="Open Audio Book" size={30} className="rounded-md" />
          <span className="text-lg font-bold tracking-tight text-mist-100">
            Open Audio Book
          </span>
        </Link>
        <span
          className="hidden max-w-56 truncate text-xs text-mist-500 lg:inline"
          title={status}
        >
          {status}
        </span>

        <nav
          className="ml-auto flex items-center gap-1"
          aria-label="Main navigation"
        >
          {nav.map((item) => (
            <Link
              key={item.href}
              href={item.href}
              className={`flex min-h-9 items-center rounded-full px-3.5 text-sm font-medium transition-colors sm:px-4 ${
                pathname === item.href
                  ? "bg-ink-800 text-mist-100"
                  : "text-mist-400 hover:bg-ink-800/70 hover:text-mist-100"
              }`}
            >
              {item.label}
            </Link>
          ))}
        </nav>

        <AuthControls />
      </div>
    </header>
  );
}
