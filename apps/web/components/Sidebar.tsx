"use client";

import Link from "next/link";
import { useRef, useState } from "react";
import type { BookSummary } from "@aab/contracts";
import { CoverTile } from "./CoverTile";
import { UploadForm } from "./UploadForm";

type Props = {
  books: BookSummary[];
  activeId: string | null;
  search: string;
  onSearch: (value: string) => void;
  onRefresh: () => void;
  onOpen: (id: string) => void;
  onUploaded: (id: string) => void;
};

function statusBadge(book: BookSummary): { label: string; className: string } {
  if (book.status === "ready") return { label: "ready", className: "badge" };
  if (book.status === "rendering" || book.status === "processing") {
    return { label: book.status, className: "badge badge-gold" };
  }
  return { label: book.status, className: "badge badge-grey" };
}

export function Sidebar({
  books,
  activeId,
  search,
  onSearch,
  onRefresh,
  onOpen,
  onUploaded,
}: Props) {
  const query = search.trim().toLowerCase();
  const filtered = books.filter((book) =>
    `${book.title} ${book.author ?? ""}`.toLowerCase().includes(query),
  );

  // Type-ahead: ArrowUp/Down roves the filtered list, Enter opens the highlight.
  const [highlight, setHighlight] = useState(-1);
  const listRef = useRef<HTMLDivElement | null>(null);

  const focusRow = (index: number) => {
    const el = listRef.current?.querySelector<HTMLElement>(`[data-idx="${index}"]`);
    el?.focus();
  };

  const onSearchKeyDown = (event: React.KeyboardEvent<HTMLInputElement>) => {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      const next = Math.min(highlight + 1, filtered.length - 1);
      setHighlight(next);
      focusRow(next);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      const next = Math.max(highlight - 1, -1);
      setHighlight(next);
      if (next >= 0) focusRow(next);
    } else if (event.key === "Enter") {
      event.preventDefault();
      const target = filtered[highlight >= 0 ? highlight : 0];
      if (target) onOpen(target.id);
    } else if (event.key === "Escape") {
      onSearch("");
      setHighlight(-1);
    }
  };

  const rowProps = (book: BookSummary, index: number) => ({
    "data-idx": index,
    id: `book-row-${book.id}`,
    onMouseEnter: () => setHighlight(index),
    className: `group flex w-full items-center gap-3 rounded-lg px-2 py-2 text-left transition-colors ${
      activeId === book.id
        ? "bg-ink-800"
        : highlight === index
          ? "bg-ink-800/70"
          : "hover:bg-ink-800/70"
    } ${activeId === book.id ? "shadow-[inset_3px_0_0_var(--color-mint-400)]" : ""}`,
  });

  const bookRows = filtered.map((book, index) => {
    const badge = statusBadge(book);
    return (
      <button key={book.id} type="button" onClick={() => onOpen(book.id)} {...rowProps(book, index)}>
        <CoverTile seed={book.title} size={44} />
        <span className="min-w-0 flex-1">
          <span className="block truncate text-sm font-semibold text-mist-100">{book.title}</span>
          <span className="mt-0.5 flex flex-wrap items-center gap-1.5 text-xs text-mist-400">
            <span className="truncate">{book.author || "Unknown"}</span>
            <span className={badge.className}>{badge.label}</span>
            <span className="badge badge-grey">{book.chapters} ch</span>
          </span>
        </span>
      </button>
    );
  });

  const searchInput = (
    <input
      className="field"
      aria-label="Filter books"
      placeholder="Search books — ↑↓ to pick, Enter to open"
      value={search}
      onChange={(event) => {
        onSearch(event.target.value);
        setHighlight(-1);
      }}
      onKeyDown={onSearchKeyDown}
    />
  );

  return (
    <>
      {/* Desktop sidebar */}
      <aside className="hidden min-h-0 flex-col border-r border-ink-800 bg-ink-900 lg:sticky lg:top-[57px] lg:flex lg:h-[calc(100vh-57px)] lg:max-h-[calc(100vh-57px)]">
        {/* nav */}
        <nav className="space-y-1 p-3" aria-label="Library">
          <Link
            href="/"
            className="flex items-center gap-3 rounded-lg px-3 py-2 text-sm font-semibold text-mist-100 hover:bg-ink-800"
          >
            <span aria-hidden>🏠</span> Home
          </Link>
          <Link
            href="/library"
            className="flex items-center gap-3 rounded-lg px-3 py-2 text-sm font-medium text-mist-300 hover:bg-ink-800 hover:text-mist-100"
          >
            <span aria-hidden>📚</span> Your library
          </Link>
        </nav>

        {/* public catalogue */}
        <div className="mx-3 mb-3 flex min-h-0 flex-1 flex-col rounded-xl bg-ink-850 p-3">
          <div className="mb-3 flex items-center justify-between gap-2">
            <h2 className="text-xs font-semibold uppercase tracking-wide text-mist-400">Public catalogue</h2>
            <button
              type="button"
              className="rounded-md px-2 py-1 text-mist-400 transition-colors hover:bg-ink-800 hover:text-mist-100"
              title="Refresh"
              aria-label="Refresh list"
              onClick={onRefresh}
            >
              ↻
            </button>
          </div>
          <div className="mb-3">{searchInput}</div>
          <div ref={listRef} className="min-h-0 flex-1 space-y-1 overflow-y-auto overscroll-contain">
            {bookRows.length === 0 ? (
              <p className="px-1 text-sm text-mist-400">No books yet. Add one below.</p>
            ) : (
              bookRows
            )}
          </div>
        </div>

        <details className="border-t border-ink-800 p-3">
          <summary className="cursor-pointer text-sm text-mist-400 hover:text-mist-100">Add a book</summary>
          <div className="mt-3"><UploadForm onUploaded={onUploaded} /></div>
        </details>
      </aside>

      {/* Mobile / tablet shelf rail */}
      <div className="border-b border-ink-800 bg-ink-900 px-4 py-3 lg:hidden">
        <div className="mb-3 flex items-center gap-2">
          <div className="min-w-0 flex-1">{searchInput}</div>
          <button
            type="button"
            className="shrink-0 rounded-full p-2 text-mist-400 transition-colors hover:bg-ink-800 hover:text-mist-100"
            title="Refresh"
            aria-label="Refresh list"
            onClick={onRefresh}
          >
            ↻
          </button>
        </div>
        {filtered.length === 0 ? (
          <p className="text-sm text-mist-400">No books yet.</p>
        ) : (
          <div className="rail -mx-4 px-4 pb-1" role="list" aria-label="Public catalogue">
            {filtered.map((book) => {
              const badge = statusBadge(book);
              const active = activeId === book.id;
              return (
                <button
                  key={book.id}
                  type="button"
                  role="listitem"
                  onClick={() => onOpen(book.id)}
                  className={`flex w-28 shrink-0 flex-col items-center gap-1.5 rounded-lg p-2 text-center transition-colors ${
                    active ? "bg-ink-800" : "hover:bg-ink-800/70"
                  }`}
                >
                  <CoverTile seed={book.title} size={72} className="rounded-lg" />
                  <span className="w-full truncate text-xs font-semibold text-mist-100">{book.title}</span>
                  <span className={`${badge.className} !px-1.5 !py-0 !text-[10px]`}>
                    {badge.label}
                  </span>
                </button>
              );
            })}
          </div>
        )}
        <details className="mt-2">
          <summary className="cursor-pointer text-sm text-mist-400 hover:text-mist-100">Add a book</summary>
          <div className="mt-3"><UploadForm onUploaded={onUploaded} /></div>
        </details>
      </div>
    </>
  );
}
