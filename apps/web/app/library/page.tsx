"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import type { LibraryItem } from "@aab/contracts";
import { Header } from "@/components/Header";
import { CoverTile } from "@/components/CoverTile";
import { api, messageOf } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { shortDate } from "@/lib/format";
import { useHealth } from "@/lib/useHealth";

export default function LibraryPage() {
  const health = useHealth();
  const { user, ready } = useAuth();
  const [items, setItems] = useState<LibraryItem[]>([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    if (!ready || !user) {
      setLoading(false);
      return;
    }
    let cancelled = false;
    void (async () => {
      try {
        const page = await api.library();
        if (!cancelled) setItems(page.items);
      } catch (err) {
        if (!cancelled) setError(messageOf(err));
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [ready, user]);

  const remove = async (id: string) => {
    try {
      await api.libraryRemove(id);
      setItems((previous) => previous.filter((item) => item.id !== id));
    } catch (err) {
      setError(messageOf(err));
    }
  };

  return (
    <div className="min-h-screen">
      <Header health={health} />
      <main className="mx-auto max-w-5xl p-4 sm:p-6 lg:p-8">
        <h1 className="text-hero font-bold">Your library</h1>
        <p className="mt-1 text-sm text-mist-400">Books you have added to your shelf.</p>

        {error && <p className="mt-4 text-sm text-rose-400">{error}</p>}

        {!ready ? (
          <p className="mt-6 text-sm text-mist-400">Restoring session…</p>
        ) : !user ? (
          <div className="panel mt-6 p-5">
            <p className="text-sm text-mist-300">
              Sign in to keep a personal shelf and remember where you stopped listening.
            </p>
            <div className="mt-3 flex gap-4 text-sm">
              <Link href="/login?next=/library" className="link">
                Sign in →
              </Link>
              <Link href="/" className="link">
                Back to the catalogue →
              </Link>
            </div>
          </div>
        ) : loading ? (
          <p className="mt-6 text-sm text-mist-400">Loading…</p>
        ) : items.length === 0 ? (
          <p className="mt-6 text-sm text-mist-400">
            Your shelf is empty. Add a book from the catalogue.
          </p>
        ) : (
          <ul className="mt-6 grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-4">
            {items.map((item) => (
              <li key={item.id} className="group relative">
                <Link
                  href={`/?book=${encodeURIComponent(item.id)}`}
                  className="block rounded-xl p-3 transition-colors hover:bg-ink-850"
                  aria-label={`Listen to ${item.title}`}
                >
                  <div className="relative">
                    <CoverTile
                      seed={item.title}
                      className="aspect-square w-full rounded-lg text-4xl transition-transform duration-300 group-hover:scale-[1.02] group-hover:shadow-xl"
                    />
                    <span className="absolute bottom-2 right-2 flex h-10 w-10 translate-y-2 items-center justify-center rounded-full bg-mint-400 text-lg text-ink-950 opacity-0 shadow-lg transition-all duration-200 group-hover:translate-y-0 group-hover:opacity-100 group-focus-within:translate-y-0 group-focus-within:opacity-100">
                      ▶
                    </span>
                  </div>
                  <p className="mt-3 truncate text-sm font-semibold text-mist-100">{item.title}</p>
                  <p className="mt-0.5 truncate text-xs text-mist-400">
                    {item.author || "Unknown"}
                  </p>
                  <p className="mt-1 text-[11px] text-mist-500">
                    added {shortDate(item.added_at)} · {item.status}
                  </p>
                </Link>
                <button
                  type="button"
                  className="absolute right-2 top-2 z-10 rounded-full bg-ink-950/70 p-1.5 text-mist-400 opacity-0 backdrop-blur transition-opacity hover:text-rose-400 focus-visible:opacity-100 group-hover:opacity-100"
                  title="Remove from shelf"
                  aria-label={`Remove ${item.title} from shelf`}
                  onClick={() => void remove(item.id)}
                >
                  ✕
                </button>
              </li>
            ))}
          </ul>
        )}
      </main>
    </div>
  );
}
