"use client";

import { BookOpen, ChevronDown, EyeOff, Library, RotateCcw } from "lucide-react";
import type { BookSummary } from "@aab/contracts";
import { BookGrid } from "./BookGrid";

type Props = {
  books: BookSummary[];
  hiddenBooks: BookSummary[];
  loading: boolean;
  playingBookId: string | null;
  onOpen: (id: string) => void;
  onPlay: (id: string) => void;
  onRemove: (id: string) => void;
  onHide: (id: string) => void;
  onRestore: (id: string) => void;
  onBrowse: () => void;
};

/** The signed-in user's shelf — the same cards as Home, with a remove affordance. */
export function LibraryView({
  books,
  hiddenBooks,
  loading,
  playingBookId,
  onOpen,
  onPlay,
  onRemove,
  onHide,
  onRestore,
  onBrowse,
}: Props) {
  return (
    <div className="space-y-6">
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="flex items-center gap-2 text-xs font-semibold uppercase tracking-[0.2em] text-mist-400">
            <Library className="h-4 w-4" aria-hidden />
            Collection
          </p>
          <h1 className="mt-1 text-3xl font-black tracking-tight sm:text-4xl">Your Library</h1>
          <p className="mt-1 text-sm text-mist-400">
            {books.length > 0
              ? `${books.length} ${books.length === 1 ? "book" : "books"} on your shelf. Pick up where you left off.`
              : "Books you add from the catalogue live here."}
          </p>
        </div>
        <button type="button" className="btn-ghost" onClick={onBrowse}>
          <BookOpen className="h-4 w-4" aria-hidden />
          Browse catalogue
        </button>
      </header>

      {!loading && books.length === 0 ? (
        <div className="flex flex-col items-center rounded-2xl border border-dashed border-ink-700 px-6 py-16 text-center">
          <span className="grid h-14 w-14 place-items-center rounded-full bg-ink-850 text-mist-400">
            <Library className="h-7 w-7" aria-hidden />
          </span>
          <h2 className="mt-4 text-lg font-bold">Nothing saved yet</h2>
          <p className="mt-1 max-w-sm text-sm text-mist-400">
            Open any book and press the bookmark-style “Add to library” button. Your shelf
            keeps bookmarks and listening positions in sync.
          </p>
          <button type="button" className="btn mt-5" onClick={onBrowse}>
            Browse the catalogue
          </button>
        </div>
      ) : (
        <BookGrid
          books={books}
          loading={loading}
          playingBookId={playingBookId}
          onOpen={onOpen}
          onPlay={onPlay}
          onRemove={onRemove}
          onHide={onHide}
        />
      )}

      {hiddenBooks.length > 0 && (
        <details className="group rounded-xl bg-ink-900/70 p-4">
          <summary className="flex cursor-pointer list-none items-center gap-2 text-sm font-bold text-mist-200">
            <EyeOff className="h-4 w-4 text-mist-400" aria-hidden />
            Hidden from your home · {hiddenBooks.length}
            <ChevronDown className="ml-auto h-4 w-4 text-mist-500 transition-transform group-open:rotate-180" aria-hidden />
          </summary>
          <p className="mt-2 text-xs text-mist-400">
            Hidden books stay available to other listeners. Restoring one puts it back in
            Browse; add it to your shelf again whenever you like.
          </p>
          <ul className="mt-3 space-y-0.5">
            {hiddenBooks.map((book) => (
              <li
                key={book.id}
                className="flex items-center gap-2 rounded-md px-2 py-1.5 text-sm transition-colors hover:bg-ink-850"
              >
                <span className="min-w-0 flex-1 truncate text-mist-100" title={book.title}>
                  {book.title}
                  <span className="text-mist-500"> · {book.author || "Unknown author"}</span>
                </span>
                <button
                  type="button"
                  onClick={() => onRestore(book.id)}
                  className="btn-ghost shrink-0 !px-2.5 !py-1 !text-xs"
                  aria-label={`Restore ${book.title} to your catalogue`}
                >
                  <RotateCcw className="h-3.5 w-3.5" aria-hidden />
                  Restore
                </button>
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}
