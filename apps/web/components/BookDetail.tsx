"use client";

import type { BookDetail as BookDetailType, BookmarkOut, ChapterState } from "@aab/contracts";
import { hueFor } from "@/lib/cover";
import { chapterLabel, formatMs } from "@/lib/format";
import { CoverTile } from "./CoverTile";

type Props = {
  book: BookDetailType;
  playingId: string | null;
  chapterStates: Record<string, string>;
  onPlay: (chapterId: string) => void;
  onGenerate: () => void;
  generating: boolean;
  bookmarks: BookmarkOut[];
  onBookmarkCurrent: () => void;
  onOpenBookmark: (bookmark: BookmarkOut) => void;
  onDeleteBookmark: (chapterId: string) => void;
};

export function BookDetail({
  book,
  playingId,
  chapterStates,
  onPlay,
  onGenerate,
  generating,
  bookmarks,
  onBookmarkCurrent,
  onOpenBookmark,
  onDeleteBookmark,
}: Props) {
  const { work, cast, chapters } = book;
  const failed = work.status === "failed" || Boolean(book.error);
  const voiceNeedsAttention = book.needs_attention
    ?? cast.some((member) => member.verified_by === "fallback");
  const hue = hueFor(work.title);

  return (
    <div>
      {/* Hero — generative cover art + ambient gradient, Spotify "now playing" style */}
      <header
        className="relative -mx-4 -mt-4 mb-5 overflow-hidden px-4 pb-6 pt-8 sm:-mx-6 sm:-mt-6 sm:px-6 sm:pt-10 lg:-mx-8 lg:-mt-8 lg:px-8"
        style={{
          background: `linear-gradient(160deg, hsl(${hue} 55% 30% / 0.55), hsl(${(hue + 40) % 360} 50% 18% / 0.35) 55%, transparent)`,
        }}
      >
        <div className="flex items-end gap-4 sm:gap-6">
          <CoverTile seed={work.title} size={128} className="hidden rounded-lg shadow-xl sm:grid" />
          <CoverTile seed={work.title} size={64} className="rounded-lg shadow-lg sm:hidden" />
          <div className="min-w-0 pb-1">
            <p className="text-[11px] font-semibold uppercase tracking-widest text-mist-300/80">
              Audiobook
            </p>
            <h2 className="text-hero m-0 font-bold leading-tight">{work.title}</h2>
            <p className="mt-1.5 truncate text-sm text-mist-300">
              {work.author || "Unknown"} · {work.language}
              {work.rights_basis ? ` · ${work.rights_basis.replaceAll("_", " ")}` : ""}
            </p>
          </div>
        </div>
      </header>

      {failed && (
        <div
          role="alert"
          className="mt-4 rounded-lg border border-rose-400/40 bg-rose-400/5 px-4 py-3 text-sm text-rose-300"
        >
          <p className="font-semibold">This book could not be processed.</p>
          {book.error && <p className="mt-1 text-xs">{book.error}</p>}
          <p className="mt-2 text-xs text-mist-300">
            Try a TXT, Markdown, HTML, EPUB, DOCX or text-based PDF file. Scanned PDFs
            need OCR, which is disabled on this instance.
          </p>
        </div>
      )}

      {!failed && voiceNeedsAttention && (
        <div
          role="status"
          className="mt-4 rounded-lg border border-amber-400/40 bg-amber-400/5 px-4 py-3 text-sm text-amber-200"
        >
          <p className="font-semibold">Voice cast needs attention.</p>
          <p className="mt-1 text-xs text-amber-100/80">
            Some voices were assigned without a verified model decision. Re-upload this book
            when the configured LLM route is healthy.
          </p>
        </div>
      )}

      {cast.length > 0 && (
        <div className="my-4 flex flex-wrap gap-2">
          {cast.map((member, index) => (
            <span
              key={member.character_id ?? `cast-${index}`}
              className="chip"
              title={`${member.role || "character"} · voice ${member.voice || "unknown"}`
                + `${member.verified_by ? ` · ${member.verified_by}` : ""}`}
            >
              {member.name} · {member.voice || "voice"}
            </span>
          ))}
        </div>
      )}

      <div className="mb-4 flex flex-wrap items-center gap-3">
        <button
          type="button"
          className="btn"
          onClick={onGenerate}
          disabled={generating || chapters.length === 0}
        >
          {generating ? "Queueing…" : "Generate all chapters"}
        </button>
        <span className="text-xs text-mist-400">
          {chapters.length === 0 && !failed
            ? "Analysing the book — chapters appear as soon as the contents page is read."
            : "Generation runs in the local worker."}
        </span>
      </div>

      <div className="panel overflow-hidden">
        {chapters.length === 0 ? (
          <p className="p-4 text-sm text-mist-400">No chapters detected yet.</p>
        ) : (
          chapters.map((chapter: ChapterState) => {
            const isPlaying = playingId === chapter.id;
            const stateText = chapterStates[chapter.id] ?? chapterLabel(chapter);
            return (
              <button
                key={chapter.id}
                type="button"
                onClick={() => onPlay(chapter.id)}
                disabled={chapter.status === "processing" || chapter.status === "empty"}
                aria-label={`${chapter.title || `Chapter ${chapter.ordinal + 1}`} — ${stateText}`}
                className={`flex w-full items-center gap-3 border-b border-ink-800/60 px-3 py-3 text-left transition-colors last:border-b-0 hover:bg-ink-850 disabled:cursor-not-allowed disabled:opacity-60 ${
                  isPlaying ? "bg-ink-850" : ""
                }`}
              >
                {isPlaying ? (
                  <span className="pulse-dot w-6 shrink-0" aria-hidden />
                ) : (
                  <span className="w-6 shrink-0 text-center text-sm tabular-nums text-mist-500">
                    {chapter.ordinal + 1}
                  </span>
                )}
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-sm font-medium text-mist-100">
                    {chapter.title || `Chapter ${chapter.ordinal + 1}`}
                  </span>
                  {chapter.word_count > 0 && (
                    <span className="block text-[11px] text-mist-500">
                      {chapter.word_count.toLocaleString()} words
                    </span>
                  )}
                </span>
                {chapter.audio_stale && (
                  <span
                    className="badge badge-gold shrink-0"
                    title="Voice assignment changed — regenerate this chapter to hear the new voice"
                  >
                    stale
                  </span>
                )}
                <span className="w-20 shrink-0 text-right text-xs text-mist-400" data-chapter={chapter.id}>
                  {stateText}
                </span>
              </button>
            );
          })
        )}
      </div>

      <div className="panel mt-5 p-4">
        <div className="mb-2 flex flex-wrap items-center gap-2">
          <h3 className="text-sm font-semibold">Bookmarks</h3>
          <button
            type="button"
            className="btn !px-3.5 !py-1.5 !text-xs"
            onClick={onBookmarkCurrent}
            disabled={!playingId}
          >
            Add at current position
          </button>
        </div>
        {bookmarks.length === 0 ? (
          <p className="text-xs text-mist-400">No bookmarks yet.</p>
        ) : (
          <ul className="space-y-1">
            {bookmarks.map((bm) => {
              const chapter = chapters.find((c) => c.id === bm.chapter_id);
              return (
                <li
                  key={bm.id}
                  className="group flex items-center gap-2 rounded-lg px-2 py-1.5 text-sm transition-colors hover:bg-ink-850"
                >
                  <button
                    type="button"
                    onClick={() => onOpenBookmark(bm)}
                    className="min-w-0 flex-1 truncate text-left text-mist-100"
                  >
                    {chapter
                      ? chapter.title || `Chapter ${chapter.ordinal + 1}`
                      : bm.chapter_id.slice(-6)}
                    <span className="text-mist-400"> · {formatMs(bm.position_ms)}</span>
                    {bm.label ? <span className="text-mist-400"> · {bm.label}</span> : null}
                  </button>
                  <button
                    type="button"
                    aria-label={`Remove bookmark in ${chapter
                      ? chapter.title || `Chapter ${chapter.ordinal + 1}`
                      : bm.chapter_id.slice(-6)}`}
                    onClick={() => onDeleteBookmark(bm.chapter_id)}
                    className="shrink-0 rounded-full p-1 text-xs text-mist-500 opacity-0 transition-opacity hover:text-rose-400 focus-visible:opacity-100 group-hover:opacity-100"
                  >
                    ✕
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </div>
  );
}
