"use client";

import { Check, Loader2, Pause, Play, Trash2, X } from "lucide-react";
import type { BookSummary } from "@aab/contracts";
import { mediaUrl } from "@/lib/api";
import { estimateMinutes, formatLongDuration } from "@/lib/format";
import { CoverTile } from "./CoverTile";

type Props = {
  book: BookSummary;
  /** The book whose detail page is open. */
  active?: boolean;
  /** Audio from this book's chapter is currently playing. */
  playing?: boolean;
  inLibrary?: boolean;
  onOpen: () => void;
  onPlay?: () => void;
  onRemove?: () => void;
  /** Remove this book from the user's own home, keeping it for everyone else. */
  onHide?: () => void;
};

function statusLabel(status: string): { text: string; className: string } | null {
  if (status === "ready") return null;
  if (status === "processing" || status === "rendering" || status === "parsing") {
    return { text: status, className: "badge badge-gold" };
  }
  if (status === "failed") return { text: "failed", className: "badge !bg-rose-400/15 !text-rose-400" };
  return { text: status, className: "badge badge-grey" };
}

/** Spotify-style catalogue card: cover, title, author, length and a hover play button. */
export function BookCard({
  book,
  active = false,
  playing = false,
  inLibrary = false,
  onOpen,
  onPlay,
  onRemove,
  onHide,
}: Props) {
  const cover = book.cover_url ? mediaUrl(book.cover_url) : null;
  const minutes = book.word_count ? estimateMinutes(book.word_count) : 0;
  const status = statusLabel(book.status);
  const busy = book.status === "processing" || book.status === "parsing";

  return (
    <article
      className={`card group relative flex flex-col p-3 sm:p-4 ${
        active ? "ring-1 ring-mint-400/40" : ""
      }`}
    >
      <div className="relative">
        <button
          type="button"
          onClick={onOpen}
          className="block w-full rounded-md focus-visible:outline-none"
          aria-label={`Open ${book.title}`}
        >
          <CoverTile
            seed={book.title}
            src={cover}
            className="aspect-square w-full rounded-md text-5xl shadow-lg transition-transform duration-300 group-hover:shadow-2xl"
          />
        </button>

        {onPlay && (
          <button
            type="button"
            onClick={onPlay}
            aria-label={playing ? `Pause ${book.title}` : `Play ${book.title}`}
            title={playing ? "Pause" : "Play"}
            className="absolute bottom-2 right-2 grid h-11 w-11 translate-y-2 place-items-center rounded-full bg-mint-400 text-ink-950 opacity-0 shadow-xl transition-all duration-200 hover:scale-105 hover:bg-mint-300 focus-visible:translate-y-0 focus-visible:opacity-100 group-hover:translate-y-0 group-hover:opacity-100"
          >
            {busy ? (
              <Loader2 className="h-5 w-5 animate-spin" aria-hidden />
            ) : playing ? (
              <Pause className="h-5 w-5 fill-current" aria-hidden />
            ) : (
              <Play className="ml-0.5 h-5 w-5 fill-current" aria-hidden />
            )}
          </button>
        )}

        {inLibrary && !onRemove && (
          <span
            className="absolute left-2 top-2 grid h-6 w-6 place-items-center rounded-full bg-ink-950/75 text-mint-400 shadow backdrop-blur"
            title="On your shelf"
          >
            <Check className="h-3.5 w-3.5" aria-hidden />
          </span>
        )}
        {(onRemove || onHide) && (
          <div className="absolute right-2 top-2 flex items-center gap-1 opacity-0 transition-opacity focus-within:opacity-100 group-hover:opacity-100">
            {onHide && (
              <button
                type="button"
                onClick={onHide}
                aria-label={`Remove ${book.title} from your home`}
                title="Remove from your home"
                className="grid h-7 w-7 place-items-center rounded-full bg-ink-950/75 text-mist-300 shadow backdrop-blur hover:text-rose-400"
              >
                <Trash2 className="h-4 w-4" aria-hidden />
              </button>
            )}
            {onRemove && (
              <button
                type="button"
                onClick={onRemove}
                aria-label={`Remove ${book.title} from your library`}
                title="Remove from your library"
                className="grid h-7 w-7 place-items-center rounded-full bg-ink-950/75 text-mist-300 shadow backdrop-blur hover:text-rose-400"
              >
                <X className="h-4 w-4" aria-hidden />
              </button>
            )}
          </div>
        )}
      </div>

      <button type="button" onClick={onOpen} className="mt-3 min-w-0 text-left">
        <h3 className="truncate text-sm font-bold text-mist-100" title={book.title}>
          {book.title}
        </h3>
        <p className="mt-0.5 truncate text-xs text-mist-400" title={book.author || "Unknown"}>
          {book.author || "Unknown author"}
        </p>
      </button>

      <div className="mt-2.5 flex flex-wrap items-center gap-x-1.5 gap-y-1 text-[11px] text-mist-500">
        <span>
          {book.chapters} {book.chapters === 1 ? "chapter" : "chapters"}
        </span>
        <span aria-hidden>·</span>
        <span>{minutes ? formatLongDuration(minutes) : "analysing…"}</span>
        {status && <span className={status.className}>{status.text}</span>}
      </div>
    </article>
  );
}
