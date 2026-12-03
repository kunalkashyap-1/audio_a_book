"use client";

import { BookOpen, ChevronDown, Home, Library, Plus, Upload } from "lucide-react";
import type { BookSummary } from "@aab/contracts";
import { mediaUrl } from "@/lib/api";
import { CoverTile } from "./CoverTile";
import { UploadForm } from "./UploadForm";

type View = "browse" | "library" | "book";

type Props = {
  view: View;
  activeId: string | null;
  libraryBooks: BookSummary[];
  uploadOpen: boolean;
  onUploadOpenChange: (open: boolean) => void;
  onHome: () => void;
  onLibrary: () => void;
  onOpen: (id: string) => void;
  onUploaded: (id: string) => void;
};

function NavButton({
  active,
  onClick,
  icon,
  label,
}: {
  active: boolean;
  onClick: () => void;
  icon: React.ReactNode;
  label: string;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-current={active ? "page" : undefined}
      className={`flex w-full items-center gap-4 rounded-md px-3 py-2.5 text-sm font-bold transition-colors ${
        active ? "text-mist-100" : "text-mist-400 hover:text-mist-100"
      }`}
    >
      {icon}
      {label}
    </button>
  );
}

/** Spotify-style left rail: navigation, the user's shelf, and the upload panel. */
export function Sidebar({
  view,
  activeId,
  libraryBooks,
  uploadOpen,
  onUploadOpenChange,
  onHome,
  onLibrary,
  onOpen,
  onUploaded,
}: Props) {
  return (
    <aside
      className="hidden w-[280px] shrink-0 flex-col gap-2 p-2 lg:flex"
      aria-label="Library navigation"
    >
      <nav className="rounded-xl bg-ink-900 p-2">
        <NavButton
          active={view === "browse" || view === "book"}
          onClick={onHome}
          icon={<Home className="h-5 w-5" aria-hidden />}
          label="Home"
        />
        <NavButton
          active={view === "library"}
          onClick={onLibrary}
          icon={<Library className="h-5 w-5" aria-hidden />}
          label="Your Library"
        />
      </nav>

      <div className="flex min-h-0 flex-1 flex-col rounded-xl bg-ink-900">
        <div className="flex items-center justify-between px-4 pb-2 pt-4">
          <div className="flex items-center gap-2 text-sm font-bold text-mist-300">
            <Library className="h-5 w-5" aria-hidden />
            Your shelf
            {libraryBooks.length > 0 && (
              <span className="rounded-full bg-ink-800 px-2 py-0.5 text-[11px] font-semibold text-mist-300">
                {libraryBooks.length}
              </span>
            )}
          </div>
          <button
            type="button"
            onClick={() => onUploadOpenChange(true)}
            aria-label="Add a book"
            title="Add a book"
            className="grid h-8 w-8 place-items-center rounded-full text-mist-400 transition-colors hover:bg-ink-800 hover:text-mist-100"
          >
            <Plus className="h-4 w-4" aria-hidden />
          </button>
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto px-2 pb-3">
          {libraryBooks.length === 0 ? (
            <div className="mx-2 rounded-lg border border-dashed border-ink-700 p-3 text-xs leading-relaxed text-mist-400">
              <p className="font-semibold text-mist-300">Your shelf is empty</p>
              <p className="mt-1">
                Add a book from Home and it will appear here, with your place saved.
              </p>
              <button type="button" onClick={onHome} className="link mt-2 inline-flex items-center gap-1">
                Browse the catalogue <BookOpen className="h-3.5 w-3.5" aria-hidden />
              </button>
            </div>
          ) : (
            <ul className="space-y-0.5">
              {libraryBooks.map((book) => (
                <li key={book.id}>
                  <button
                    type="button"
                    onClick={() => onOpen(book.id)}
                    className={`flex w-full items-center gap-3 rounded-md p-2 text-left transition-colors hover:bg-ink-800 ${
                      activeId === book.id ? "bg-ink-800" : ""
                    }`}
                  >
                    <CoverTile
                      seed={book.title}
                      src={book.cover_url ? mediaUrl(book.cover_url) : null}
                      size={40}
                      className="rounded"
                    />
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-sm font-semibold text-mist-100">
                        {book.title}
                      </span>
                      <span className="block truncate text-xs text-mist-400">
                        {book.author || "Unknown"}
                      </span>
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>

      <div className="rounded-xl bg-ink-900 p-2">
        <button
          type="button"
          onClick={() => onUploadOpenChange(!uploadOpen)}
          aria-expanded={uploadOpen}
          className="flex w-full items-center gap-3 rounded-md px-3 py-2.5 text-sm font-bold text-mist-400 transition-colors hover:text-mist-100"
        >
          <Upload className="h-5 w-5" aria-hidden />
          Add a book
          <ChevronDown
            className={`ml-auto h-4 w-4 transition-transform ${uploadOpen ? "rotate-180" : ""}`}
            aria-hidden
          />
        </button>
        {uploadOpen && (
          <div className="px-1 pb-2 pt-1">
            <UploadForm onUploaded={onUploaded} />
          </div>
        )}
      </div>
    </aside>
  );
}
