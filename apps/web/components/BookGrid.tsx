"use client";

import type { BookSummary } from "@aab/contracts";
import { BookCard } from "./BookCard";

type Props = {
  books: BookSummary[];
  loading?: boolean;
  activeId?: string | null;
  playingBookId?: string | null;
  libraryIds?: Set<string>;
  onOpen: (id: string) => void;
  onPlay?: (id: string) => void;
  onRemove?: (id: string) => void;
  onHide?: (id: string) => void;
};

/** Responsive catalogue grid with skeleton placeholders while the list loads. */
export function BookGrid({
  books,
  loading = false,
  activeId = null,
  playingBookId = null,
  libraryIds,
  onOpen,
  onPlay,
  onRemove,
  onHide,
}: Props) {
  if (loading && books.length === 0) {
    return (
      <div
        className="grid grid-cols-2 gap-3 sm:grid-cols-3 sm:gap-4 lg:grid-cols-4 xl:grid-cols-5"
        aria-busy="true"
        aria-label="Loading books"
      >
        {Array.from({ length: 10 }).map((_, index) => (
          <div key={index} className="card animate-pulse p-3 sm:p-4">
            <div className="aspect-square w-full rounded-md bg-ink-800" />
            <div className="mt-3 h-3.5 w-4/5 rounded bg-ink-800" />
            <div className="mt-2 h-3 w-3/5 rounded bg-ink-800" />
            <div className="mt-2 h-2.5 w-2/5 rounded bg-ink-800" />
          </div>
        ))}
      </div>
    );
  }

  return (
    <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 sm:gap-4 lg:grid-cols-4 xl:grid-cols-5">
      {books.map((book) => (
        <BookCard
          key={book.id}
          book={book}
          active={activeId === book.id}
          playing={playingBookId === book.id}
          inLibrary={libraryIds?.has(book.id)}
          onOpen={() => onOpen(book.id)}
          onPlay={onPlay ? () => onPlay(book.id) : undefined}
          onRemove={onRemove ? () => onRemove(book.id) : undefined}
          onHide={onHide ? () => onHide(book.id) : undefined}
        />
      ))}
    </div>
  );
}
