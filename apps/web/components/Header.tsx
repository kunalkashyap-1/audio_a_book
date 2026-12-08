"use client";

import Link from "next/link";
import { ChevronLeft, ChevronRight, Home, Library } from "lucide-react";
import type { Health } from "@aab/contracts";
import { AuthControls } from "./AuthControls";
import { CoverTile } from "./CoverTile";

type View = "browse" | "library" | "book";

type Props = {
  health: Health | null;
  view?: View;
  onHome?: () => void;
  onLibrary?: () => void;
};

/** Spotify-style top bar: history controls, identity, status and account controls. */
export function Header({ health, view = "browse", onHome, onLibrary }: Props) {
  const queue = health?.queue ?? {};
  const queued = typeof queue.queued === "number" ? queue.queued : 0;
  const running = typeof queue.running === "number" ? queue.running : 0;
  const working = queued + running;

  const status = !health
    ? "Offline"
    : health.status !== "ok"
      ? "Some features are unavailable"
      : working > 0
        ? `Preparing ${working} ${working === 1 ? "chapter" : "chapters"}…`
        : "Ready";

  return (
    <header className="z-30 flex h-16 shrink-0 items-center gap-2 bg-ink-950/90 px-3 backdrop-blur sm:px-5">
      {onHome ? (
        <button
          type="button"
          onClick={onHome}
          className="flex items-center gap-2.5"
          aria-label="Open Audio Book — home"
        >
          <CoverTile seed="Open Audio Book" size={30} className="rounded-md" />
          <span className="hidden text-lg font-bold tracking-tight text-mist-100 sm:inline">
            Open Audio Book
          </span>
        </button>
      ) : (
        <Link href="/" className="flex items-center gap-2.5" aria-label="Open Audio Book — home">
          <CoverTile seed="Open Audio Book" size={30} className="rounded-md" />
          <span className="hidden text-lg font-bold tracking-tight text-mist-100 sm:inline">
            Open Audio Book
          </span>
        </Link>
      )}

      <div className="ml-1 hidden items-center gap-1 sm:flex">
        <button
          type="button"
          onClick={() => window.history.back()}
          aria-label="Go back"
          title="Go back"
          className="grid h-8 w-8 place-items-center rounded-full bg-ink-900 text-mist-300 transition-colors hover:bg-ink-800 hover:text-mist-100"
        >
          <ChevronLeft className="h-5 w-5" aria-hidden />
        </button>
        <button
          type="button"
          onClick={() => window.history.forward()}
          aria-label="Go forward"
          title="Go forward"
          className="grid h-8 w-8 place-items-center rounded-full bg-ink-900 text-mist-300 transition-colors hover:bg-ink-800 hover:text-mist-100"
        >
          <ChevronRight className="h-5 w-5" aria-hidden />
        </button>
      </div>

      <span
        className="ml-2 hidden max-w-64 truncate text-xs text-mist-500 md:inline"
        title={status}
      >
        {status}
      </span>

      {(onHome || onLibrary) && (
      <nav className="ml-auto flex items-center gap-1 lg:hidden" aria-label="Sections">
        <button
          type="button"
          onClick={onHome ?? (() => {})}
          aria-label="Home"
          title="Home"
          aria-current={view !== "library" ? "page" : undefined}
          className={`grid h-9 w-9 place-items-center rounded-full transition-colors ${
            view !== "library"
              ? "bg-ink-800 text-mist-100"
              : "text-mist-400 hover:bg-ink-900 hover:text-mist-100"
          }`}
        >
          <Home className="h-5 w-5" aria-hidden />
        </button>
        <button
          type="button"
          onClick={onLibrary ?? (() => {})}
          aria-label="Your Library"
          title="Your Library"
          aria-current={view === "library" ? "page" : undefined}
          className={`grid h-9 w-9 place-items-center rounded-full transition-colors ${
            view === "library"
              ? "bg-ink-800 text-mist-100"
              : "text-mist-400 hover:bg-ink-900 hover:text-mist-100"
          }`}
        >
          <Library className="h-5 w-5" aria-hidden />
        </button>
      </nav>
      )}

      <div className="ml-auto flex items-center lg:ml-0">
        <AuthControls />
      </div>
    </header>
  );
}
