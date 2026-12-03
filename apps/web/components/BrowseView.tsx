"use client";

import { useDeferredValue, useMemo, useState } from "react";
import { ChevronDown, Headphones, Search, SearchX, Sparkles, Upload } from "lucide-react";
import type { BookSummary } from "@aab/contracts";
import { BookCard } from "./BookCard";
import { BookGrid } from "./BookGrid";
import { UploadForm } from "./UploadForm";

type Filter = "all" | "public" | "shelf" | "processing";

type Props = {
  books: BookSummary[];
  loading: boolean;
  libraryIds: Set<string>;
  playingBookId: string | null;
  onOpen: (id: string) => void;
  onPlay: (id: string) => void;
  onHide: (id: string) => void;
  onUploaded: (id: string) => void;
};

const FILTERS: { id: Filter; label: string }[] = [
  { id: "all", label: "All" },
  { id: "public", label: "Public domain" },
  { id: "shelf", label: "On your shelf" },
  { id: "processing", label: "Processing" },
];

function matchesFilter(book: BookSummary, filter: Filter, libraryIds: Set<string>): boolean {
  switch (filter) {
    case "public":
      return book.rights_basis.startsWith("public_domain");
    case "shelf":
      return libraryIds.has(book.id);
    case "processing":
      return book.status !== "ready";
    default:
      return true;
  }
}

/** The catalogue home: search, filters, a continue rail and the full cover grid. */
export function BrowseView({
  books,
  loading,
  libraryIds,
  playingBookId,
  onOpen,
  onPlay,
  onHide,
  onUploaded,
}: Props) {
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const deferredQuery = useDeferredValue(query.trim().toLowerCase());

  const filtered = useMemo(
    () =>
      books.filter((book) => {
        if (!matchesFilter(book, filter, libraryIds)) return false;
        if (!deferredQuery) return true;
        const haystack =
          `${book.title} ${book.author ?? ""} ${book.description ?? ""}`.toLowerCase();
        return haystack.includes(deferredQuery);
      }),
    [books, deferredQuery, filter, libraryIds],
  );

  const shelf = useMemo(
    () => books.filter((book) => libraryIds.has(book.id)).slice(0, 8),
    [books, libraryIds],
  );

  const totalWords = useMemo(
    () => books.reduce((sum, book) => sum + (book.word_count || 0), 0),
    [books],
  );

  return (
    <div className="space-y-8">
      <header className="space-y-4">
        <div className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <p className="text-xs font-semibold uppercase tracking-[0.2em] text-mist-400">
              {books.length > 0
                ? `${books.length} ${books.length === 1 ? "title" : "titles"}${
                    totalWords >= 1000 ? ` · ${Math.round(totalWords / 1000)}k words` : ""
                  }`
                : "Your catalogue"}
            </p>
            <h1 className="mt-1 text-3xl font-black tracking-tight sm:text-4xl">Browse</h1>
            <p className="mt-1 max-w-xl text-sm text-mist-400">
              Public-domain books and your own uploads. Pick a title and the local worker
              turns it into a full-cast audiobook.
            </p>
          </div>
          <label className="relative w-full sm:w-72">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-mist-500" aria-hidden />
            <input
              className="field !rounded-full !border-transparent !bg-ink-850 !py-2.5 !pl-9"
              placeholder="Search title, author…"
              aria-label="Search the catalogue"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
          </label>
        </div>

        <div className="flex flex-wrap gap-2">
          {FILTERS.map((item) => {
            const active = filter === item.id;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => setFilter(item.id)}
                aria-pressed={active}
                className={`rounded-full px-3.5 py-1.5 text-xs font-semibold transition-colors ${
                  active
                    ? "bg-mist-100 text-ink-950"
                    : "bg-ink-850 text-mist-300 hover:bg-ink-800 hover:text-mist-100"
                }`}
              >
                {item.label}
              </button>
            );
          })}
          {(query || filter !== "all") && (
            <button
              type="button"
              onClick={() => {
                setQuery("");
                setFilter("all");
              }}
              className="rounded-full px-3 py-1.5 text-xs font-semibold text-mist-400 hover:text-mist-100"
            >
              Reset
            </button>
          )}
        </div>
      </header>

      {shelf.length > 0 && filter === "all" && !deferredQuery && (
        <section aria-labelledby="jump-back-heading">
          <div className="mb-3 flex items-center gap-2">
            <Sparkles className="h-5 w-5 text-mint-400" aria-hidden />
            <h2 id="jump-back-heading" className="text-xl font-bold">
              Jump back in
            </h2>
          </div>
          <div className="rail -mx-1 gap-3 px-1 pb-1">
            {shelf.map((book) => (
              <div key={book.id} className="w-40 shrink-0 sm:w-44">
                <BookCard
                  book={book}
                  playing={playingBookId === book.id}
                  inLibrary
                  onOpen={() => onOpen(book.id)}
                  onPlay={() => onPlay(book.id)}
                  onHide={() => onHide(book.id)}
                />
              </div>
            ))}
          </div>
        </section>
      )}

      {books.length === 0 && !loading ? (
        <section className="grid gap-6 rounded-2xl bg-gradient-to-br from-ink-850 to-ink-900 p-6 sm:p-10 lg:grid-cols-[1fr_360px] lg:items-center">
          <div>
            <span className="inline-grid h-14 w-14 place-items-center rounded-full bg-mint-400/15 text-mint-400">
              <Headphones className="h-7 w-7" aria-hidden />
            </span>
            <h2 className="mt-4 text-2xl font-black">Your catalogue is empty</h2>
            <p className="mt-2 max-w-md text-sm leading-relaxed text-mist-400">
              Upload an EPUB, DOCX, HTML, Markdown, TXT or text-based PDF. The worker
              extracts chapters, casts voices and renders audio you can play here.
            </p>
          </div>
          <div className="rounded-xl bg-ink-950/60 p-4">
            <h3 className="mb-3 text-sm font-bold">Add your first book</h3>
            <UploadForm onUploaded={onUploaded} />
          </div>
        </section>
      ) : filtered.length === 0 ? (
        <div className="flex flex-col items-center rounded-2xl border border-dashed border-ink-700 px-6 py-16 text-center">
          <SearchX className="h-8 w-8 text-mist-500" aria-hidden />
          <h2 className="mt-3 text-lg font-bold">No matches</h2>
          <p className="mt-1 max-w-sm text-sm text-mist-400">
            Nothing in the catalogue matches that search. Try a different title, author or
            filter.
          </p>
          <button
            type="button"
            className="btn-ghost mt-4"
            onClick={() => {
              setQuery("");
              setFilter("all");
            }}
          >
            Clear filters
          </button>
        </div>
      ) : (
        <section aria-labelledby="catalogue-heading">
          <div className="mb-3 flex items-baseline justify-between gap-4">
            <h2 id="catalogue-heading" className="text-xl font-bold">
              {filter === "shelf" ? "On your shelf" : filter === "processing" ? "Processing" : "All books"}
            </h2>
            <span className="text-xs text-mist-500">
              {filtered.length} {filtered.length === 1 ? "title" : "titles"}
            </span>
          </div>
          <BookGrid
            books={filtered}
            loading={loading}
            playingBookId={playingBookId}
            libraryIds={libraryIds}
            onOpen={onOpen}
            onPlay={onPlay}
            onHide={onHide}
          />
        </section>
      )}

      {books.length > 0 && (
        <details className="group rounded-2xl bg-ink-900/60 p-4 sm:p-5">
          <summary className="flex cursor-pointer list-none items-center gap-2 text-sm font-bold text-mist-200">
            <Upload className="h-4 w-4 text-mint-400" aria-hidden />
            Have a book file? Add it to the catalogue
            <ChevronDown className="ml-auto h-4 w-4 text-mist-500 transition-transform group-open:rotate-180" aria-hidden />
          </summary>
          <div className="mt-4 max-w-md">
            <UploadForm onUploaded={onUploaded} />
          </div>
        </details>
      )}
    </div>
  );
}
