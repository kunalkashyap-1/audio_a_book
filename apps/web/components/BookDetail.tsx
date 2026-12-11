"use client";

import { useEffect, useMemo, useState } from "react";
import {
  Bookmark,
  BookmarkCheck,
  BookOpen,
  ChevronDown,
  ChevronLeft,
  Clock,
  Headphones,
  Mic2,
  MoreVertical,
  Play,
  RefreshCw,
  Trash2,
  Users,
  X,
} from "lucide-react";
import { mediaUrl } from "@/lib/api";
import type {
  BookDetail as BookDetailType,
  BookmarkOut,
  BookProgress,
  ChapterState,
} from "@aab/contracts";
import { hueFor } from "@/lib/cover";
import {
  chapterLabel,
  estimateMinutes,
  formatLongDuration,
  formatMs,
  formatWords,
  humanRights,
  shortDate,
} from "@/lib/format";
import { CoverTile } from "./CoverTile";

type Props = {
  book: BookDetailType;
  playingId: string | null;
  chapterStates: Record<string, string>;
  progress: BookProgress | null;
  inLibrary: boolean;
  onToggleLibrary: () => void;
  onDeleteBook: () => void;
  onBack: () => void;
  onPlay: (chapterId: string) => void;
  onGenerate: () => void;
  onRerender: (chapterId: string) => void;
  generating: boolean;
  bookmarks: BookmarkOut[];
  onBookmarkCurrent: () => void;
  onOpenBookmark: (bookmark: BookmarkOut) => void;
  onDeleteBookmark: (chapterId: string) => void;
};

const STATUS_STYLES: Record<string, string> = {
  ready: "bg-mint-400/15 text-mint-300",
  ready_with_gaps: "bg-amber-400/15 text-amber-200",
  not_started: "bg-ink-700 text-mist-300",
  processing: "bg-amber-400/15 text-amber-200",
  rendering: "bg-amber-400/15 text-amber-200",
  empty: "bg-ink-700 text-mist-400",
  failed: "bg-rose-400/15 text-rose-400",
};

/** Spotify album-page treatment for a book: hero, actions, tracklist and notes. */
export function BookDetail({
  book,
  playingId,
  chapterStates,
  progress,
  inLibrary,
  onToggleLibrary,
  onDeleteBook,
  onBack,
  onPlay,
  onGenerate,
  onRerender,
  generating,
  bookmarks,
  onBookmarkCurrent,
  onOpenBookmark,
  onDeleteBookmark,
}: Props) {
  const { work, cast, chapters } = book;
  const failed = work.status === "failed" || Boolean(book.error);
  // Per-chapter actions: right-click on desktop, the trailing button everywhere.
  const [menu, setMenu] = useState<{ chapterId: string; x: number; y: number } | null>(null);

  useEffect(() => {
    if (!menu) return;
    const close = () => setMenu(null);
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setMenu(null);
    };
    window.addEventListener("click", close);
    window.addEventListener("keydown", onKey);
    window.addEventListener("scroll", close, true);
    return () => {
      window.removeEventListener("click", close);
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("scroll", close, true);
    };
  }, [menu]);

  const confirmRerender = (chapterId: string) => {
    const title = chapters.find((chapter) => chapter.id === chapterId)?.title;
    if (window.confirm(
      `Re-render “${title || "this chapter"}”? The current audio is replaced when the new one is ready.`,
    )) {
      onRerender(chapterId);
    }
  };
  const voiceNeedsAttention =
    book.needs_attention ?? cast.some((member) => member.verified_by === "fallback");
  const hue = hueFor(work.title);

  const totalWords = chapters.reduce((sum, chapter) => sum + chapter.word_count, 0);
  const minutes = totalWords ? estimateMinutes(totalWords) : 0;
  const firstPlayable =
    chapters.find((chapter) => chapter.status !== "processing" && chapter.status !== "empty")
      ?.id ?? chapters[0]?.id ?? null;

  const bookChapterIds = useMemo(
    () => new Set(chapters.map((chapter) => chapter.id)),
    [chapters],
  );
  const visibleBookmarks = bookmarks.filter((bm) => bookChapterIds.has(bm.chapter_id));

  const progressByChapter = useMemo(() => {
    const map = new Map<string, { position: number; duration: number | null }>();
    for (const entry of progress?.chapters ?? []) {
      map.set(entry.chapter_id, { position: entry.position_ms, duration: entry.duration_ms });
    }
    return map;
  }, [progress]);

  const resumeChapter = progress?.last
    ? chapters.find((chapter) => chapter.id === progress.last?.chapter_id)
    : undefined;
  const resumeId = resumeChapter?.id ?? firstPlayable;
  const lastPosition = progress?.last?.position_ms ?? 0;
  const lastDuration = progress?.last?.duration_ms ?? null;
  // A position at the end is a finished chapter, not a resume point.
  const resumable =
    lastPosition > 2000 && (!lastDuration || lastPosition < lastDuration - 2000);
  const resumeLabel = resumeChapter
    ? resumeChapter.title || `Chapter ${resumeChapter.ordinal + 1}`
    : "";

  const finished = chapters.filter((chapter) => {
    const entry = progressByChapter.get(chapter.id);
    return Boolean(entry?.duration && entry.position / entry.duration >= 0.97);
  }).length;

  const heroBackground = `linear-gradient(150deg, hsl(${hue} 55% 32% / 0.75), hsl(${(hue + 40) % 360} 48% 20% / 0.55) 55%, transparent)`;

  return (
    <div className="space-y-6">
      <button
        type="button"
        onClick={onBack}
        className="inline-flex items-center gap-1.5 rounded-full bg-ink-900/80 px-3 py-1.5 text-xs font-semibold text-mist-300 transition-colors hover:bg-ink-800 hover:text-mist-100"
      >
        <ChevronLeft className="h-4 w-4" aria-hidden />
        Back
      </button>

      <header
        className="relative overflow-hidden rounded-2xl border border-white/5 p-5 sm:p-7"
        style={{ background: heroBackground }}
      >
        <div className="flex flex-col gap-5 sm:flex-row sm:items-end">
          <CoverTile
            seed={work.title}
            src={work.cover_url ? mediaUrl(work.cover_url) : null}
            size={176}
            className="hidden rounded-lg text-6xl shadow-2xl sm:grid"
          />
          <CoverTile
            seed={work.title}
            src={work.cover_url ? mediaUrl(work.cover_url) : null}
            size={96}
            className="rounded-lg text-4xl shadow-xl sm:hidden"
          />
          <div className="min-w-0">
            <p className="text-[11px] font-bold uppercase tracking-[0.22em] text-mist-300/80">
              Audiobook
              {work.rights_basis ? ` · ${humanRights(work.rights_basis)}` : ""}
            </p>
            {work.series_title && (
              <p className="mt-2 text-xs font-semibold text-mint-300">
                {work.series_title}
                {work.series_position ? ` · Book ${work.series_position}` : ""}
              </p>
            )}
            <h1 className="mt-2 text-3xl font-black leading-[1.05] tracking-tight sm:text-5xl">
              {work.title}
            </h1>
            <p className="mt-2 text-sm font-medium text-mist-200">
              {work.author || "Unknown author"}
              {work.language ? ` · ${work.language.toUpperCase()}` : ""}
            </p>
            <div className="mt-3 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-mist-300">
              <span>
                {chapters.length} {chapters.length === 1 ? "chapter" : "chapters"}
              </span>
              <span aria-hidden>·</span>
              <span>{formatWords(totalWords)}</span>
              {minutes > 0 && (
                <>
                  <span aria-hidden>·</span>
                  <span>≈ {formatLongDuration(minutes)}</span>
                </>
              )}
              {work.created_at && (
                <>
                  <span aria-hidden>·</span>
                  <span>added {shortDate(work.created_at)}</span>
                </>
              )}
              {finished > 0 && (
                <>
                  <span aria-hidden>·</span>
                  <span className="text-mint-300">
                    {finished}/{chapters.length} finished
                  </span>
                </>
              )}
            </div>
          </div>
        </div>

        <div className="mt-6 flex flex-wrap items-center gap-3">
          <button
            type="button"
            className="grid h-14 w-14 place-items-center rounded-full bg-mint-400 text-ink-950 shadow-lg transition-transform hover:scale-105 hover:bg-mint-300 active:scale-95 disabled:cursor-not-allowed disabled:opacity-50"
            onClick={() => resumeId && onPlay(resumeId)}
            disabled={!resumeId}
            aria-label={resumable ? `Continue ${resumeLabel}` : "Play the first chapter"}
            title={resumable ? `Continue ${resumeLabel}` : "Play"}
          >
            <Play className="ml-0.5 h-6 w-6 fill-current" aria-hidden />
          </button>

          <button
            type="button"
            onClick={onToggleLibrary}
            className={`grid h-11 w-11 place-items-center rounded-full border transition-colors ${
              inLibrary
                ? "border-mint-400 bg-mint-400/10 text-mint-300"
                : "border-mist-500/40 text-mist-300 hover:border-mist-100 hover:text-mist-100"
            }`}
            aria-pressed={inLibrary}
            aria-label={inLibrary ? "Remove from your library" : "Add to your library"}
            title={inLibrary ? "On your shelf" : "Add to your library"}
          >
            {inLibrary ? (
              <BookmarkCheck className="h-5 w-5" aria-hidden />
            ) : (
              <Bookmark className="h-5 w-5" aria-hidden />
            )}
          </button>

          <button
            type="button"
            onClick={onDeleteBook}
            className="grid h-11 w-11 place-items-center rounded-full border border-mist-500/40 text-mist-300 transition-colors hover:border-rose-400/60 hover:text-rose-400"
            aria-label="Delete this book"
            title="Delete book"
          >
            <Trash2 className="h-5 w-5" aria-hidden />
          </button>

          <button
            type="button"
            className="btn-ghost"
            onClick={onGenerate}
            disabled={generating || chapters.length === 0}
            title="Prepare every chapter"
          >
            <RefreshCw className={`h-4 w-4 ${generating ? "animate-spin" : ""}`} aria-hidden />
            {generating ? "Preparing…" : "Prepare all"}
          </button>

          {resumable && resumeChapter && (
            <p className="flex items-center gap-1.5 text-xs text-mist-300">
              <Clock className="h-3.5 w-3.5" aria-hidden />
              Resume {resumeLabel} at {formatMs(progress?.last?.position_ms ?? 0)}
            </p>
          )}
        </div>
      </header>

      {book.engine_mismatch && (
        <div className="rounded-xl border border-amber-400/40 bg-amber-400/5 px-4 py-3 text-sm text-amber-200">
          <p className="font-semibold">The speech engine changed</p>
          <p className="mt-1 text-xs leading-relaxed text-amber-100/80">
            The cast was voiced for {book.voice_model_family ?? "another engine"}, but the
            engine now is {book.active_model_family ?? "different"}. Prepare the chapters
            again to refresh the audio with the current voices.
          </p>
        </div>
      )}

      {failed && (
        <div
          role="alert"
          className="rounded-xl border border-rose-400/40 bg-rose-400/5 px-4 py-3 text-sm text-rose-300"
        >
          <p className="font-semibold">This book couldn’t be prepared.</p>
          {book.error && <p className="mt-1 text-xs">{book.error}</p>}
          <p className="mt-2 text-xs text-mist-300">
            Try uploading it again, or choose a different file.
          </p>
        </div>
      )}

      {!failed && voiceNeedsAttention && (
        <div
          role="status"
          className="rounded-xl border border-amber-400/40 bg-amber-400/5 px-4 py-3 text-sm text-amber-200"
        >
          <p className="font-semibold">Some voices need a review.</p>
          <p className="mt-1 text-xs text-amber-100/80">
            We couldn’t confirm every voice for this book. You can listen now, or prepare
            the audio again later.
          </p>
        </div>
      )}

      {work.description && (
        <section className="rounded-xl bg-ink-900/70 p-5">
          <h2 className="mb-2 flex items-center gap-2 text-sm font-bold text-mist-200">
            <BookOpen className="h-4 w-4 text-mint-400" aria-hidden />
            About this book
          </h2>
          <p className="whitespace-pre-line text-sm leading-relaxed text-mist-300">
            {work.description}
          </p>
        </section>
      )}

      <section aria-labelledby="chapters-heading" className="rounded-xl bg-ink-900/70 p-2 sm:p-4">
        <div className="flex items-baseline justify-between gap-3 px-2 pb-3 pt-2">
          <h2 id="chapters-heading" className="flex items-center gap-2 text-xl font-bold">
            <Headphones className="h-5 w-5 text-mint-400" aria-hidden />
            Chapters
          </h2>
          <span className="text-xs text-mist-500">
            {chapters.length > 0
              ? `${chapters.length} · ${formatLongDuration(minutes)}`
              : "Finding chapters…"}
          </span>
        </div>

        {chapters.length === 0 ? (
          <p className="px-2 pb-3 text-sm text-mist-400">
            {failed
              ? "No chapters were detected."
              : "Finding chapters — they appear as soon as the book has been read."}
          </p>
        ) : (
          <ol className="space-y-0.5">
            {chapters.map((chapter: ChapterState) => {
              const isPlaying = playingId === chapter.id;
              const stateText = chapterStates[chapter.id] ?? chapterLabel(chapter);
              const disabled = chapter.status === "processing" || chapter.status === "empty";
              const entry = progressByChapter.get(chapter.id);
              const pct =
                entry?.duration && entry.duration > 0
                  ? Math.min(100, (100 * entry.position) / entry.duration)
                  : 0;
              return (
                <li key={chapter.id} className="group/row relative">
                  <button
                    type="button"
                    onClick={() => onPlay(chapter.id)}
                    onContextMenu={(event) => {
                      event.preventDefault();
                      setMenu({ chapterId: chapter.id, x: event.clientX, y: event.clientY });
                    }}
                    disabled={disabled}
                    aria-label={`${chapter.title || `Chapter ${chapter.ordinal + 1}`} — ${stateText}`}
                    className={`group flex w-full items-center gap-3 rounded-md px-2 py-2.5 text-left transition-colors hover:bg-ink-800 disabled:cursor-not-allowed disabled:opacity-50 ${
                      isPlaying ? "bg-ink-800" : ""
                    }`}
                  >
                    <span className="relative grid h-9 w-9 shrink-0 place-items-center rounded-md bg-ink-850/80">
                      {isPlaying ? (
                        <span className="flex items-end gap-0.5" aria-hidden>
                          <span className="h-3 w-0.5 animate-pulse rounded bg-mint-400" />
                          <span className="h-4 w-0.5 animate-pulse rounded bg-mint-400 [animation-delay:150ms]" />
                          <span className="h-2 w-0.5 animate-pulse rounded bg-mint-400 [animation-delay:300ms]" />
                        </span>
                      ) : (
                        <>
                          <span className="text-xs tabular-nums text-mist-500 group-hover:opacity-0">
                            {chapter.ordinal + 1}
                          </span>
                          <Play className="absolute h-4 w-4 fill-current text-mist-100 opacity-0 group-hover:opacity-100" aria-hidden />
                        </>
                      )}
                    </span>

                    <span className="min-w-0 flex-1">
                      <span className="flex items-center gap-2">
                        <span
                          className={`truncate text-sm font-semibold ${
                            isPlaying ? "text-mint-300" : "text-mist-100"
                          }`}
                        >
                          {chapter.title || `Chapter ${chapter.ordinal + 1}`}
                        </span>
                        {chapter.audio_stale && (
                          <span
                            className="badge badge-gold shrink-0"
                            title="The voice for this chapter changed. Prepare the audio again to hear it."
                          >
                            Voice changed
                          </span>
                        )}
                      </span>
                      <span className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11px] text-mist-500">
                        {chapter.word_count > 0 && (
                          <span>{formatWords(chapter.word_count)}</span>
                        )}
                        {chapter.pov_label && <span>{chapter.pov_label}</span>}
                        <span
                          className={`rounded-full px-1.5 py-0.5 text-[10px] font-semibold ${
                            STATUS_STYLES[chapter.status] ?? "bg-ink-700 text-mist-300"
                          }`}
                        >
                          {stateText}
                        </span>
                      </span>
                      {pct > 0 && (
                        <span className="mt-1.5 block h-0.5 w-full overflow-hidden rounded-full bg-ink-700">
                          <span
                            className="block h-full rounded-full bg-mint-400"
                            style={{ width: `${pct}%` }}
                          />
                        </span>
                      )}
                    </span>
                  </button>
                  <button
                    type="button"
                    aria-label={`Actions for ${chapter.title || `chapter ${chapter.ordinal + 1}`}`}
                    onClick={(event) => {
                      event.stopPropagation();
                      const box = event.currentTarget.getBoundingClientRect();
                      setMenu({ chapterId: chapter.id, x: box.right, y: box.bottom });
                    }}
                    className="absolute right-1 top-1/2 grid h-8 w-8 -translate-y-1/2 place-items-center rounded-md text-mist-400 opacity-100 transition-opacity hover:bg-ink-700 hover:text-mist-100 focus:opacity-100 sm:opacity-0 sm:group-hover/row:opacity-100 sm:group-focus-within/row:opacity-100"
                  >
                    <MoreVertical className="h-4 w-4" aria-hidden />
                  </button>
                </li>
              );
            })}
          </ol>
        )}
        {menu && (
          <div
            role="menu"
            aria-label="Chapter actions"
            className="fixed z-50 min-w-44 rounded-lg border border-ink-700 bg-ink-850 p-1 shadow-xl"
            style={{ left: Math.min(menu.x, window.innerWidth - 190), top: menu.y }}
            onClick={(event) => event.stopPropagation()}
          >
            <button
              type="button"
              role="menuitem"
              onClick={() => {
                const chapterId = menu.chapterId;
                setMenu(null);
                confirmRerender(chapterId);
              }}
              className="flex w-full items-center gap-2 rounded-md px-3 py-2 text-left text-sm text-mist-100 hover:bg-ink-700"
            >
              <RefreshCw className="h-4 w-4 text-mint-400" aria-hidden />
              Re-render chapter
            </button>
          </div>
        )}
      </section>

      {cast.length > 0 && (
        <details className="group rounded-xl bg-ink-900/70 p-4">
          <summary className="flex cursor-pointer list-none items-center gap-2 text-sm font-bold text-mist-200">
            <Users className="h-4 w-4 text-mint-400" aria-hidden />
            Cast · {cast.length} voices
            <ChevronDown className="ml-auto h-4 w-4 text-mist-500 transition-transform group-open:rotate-180" aria-hidden />
          </summary>
          <div className="mt-3 flex flex-wrap gap-2">
            {cast.map((member, index) => (
              <span
                key={member.character_id ?? `cast-${index}`}
                className="chip"
                title={`${member.role || "character"} · voice ${member.voice || "unknown"}`}
              >
                <Mic2 className="h-3 w-3 text-mint-400" aria-hidden />
                {member.name} · {member.voice || "voice"}
              </span>
            ))}
          </div>
        </details>
      )}

      <details className="group rounded-xl bg-ink-900/70 p-4">
        <summary className="flex cursor-pointer list-none items-center gap-2 text-sm font-bold text-mist-200">
          <Bookmark className="h-4 w-4 text-mint-400" aria-hidden />
          Bookmarks
          {visibleBookmarks.length > 0 && (
            <span className="rounded-full bg-ink-800 px-2 py-0.5 text-[11px] text-mist-300">
              {visibleBookmarks.length}
            </span>
          )}
          <ChevronDown className="ml-auto h-4 w-4 text-mist-500 transition-transform group-open:rotate-180" aria-hidden />
        </summary>
        <div className="mt-3">
          <button
            type="button"
            className="btn-ghost !px-3 !py-1.5 !text-xs"
            onClick={onBookmarkCurrent}
            disabled={!playingId}
          >
            <Bookmark className="h-3.5 w-3.5" aria-hidden />
            Add at current position
          </button>
          {visibleBookmarks.length === 0 ? (
            <p className="mt-2 text-xs text-mist-400">No bookmarks yet.</p>
          ) : (
            <ul className="mt-2 space-y-0.5">
              {visibleBookmarks.map((bm) => {
                const chapter = chapters.find((c) => c.id === bm.chapter_id);
                const label = chapter
                  ? chapter.title || `Chapter ${chapter.ordinal + 1}`
                  : bm.chapter_id.slice(-6);
                return (
                  <li
                    key={bm.id}
                    className="group/row flex items-center gap-2 rounded-md px-2 py-1.5 text-sm transition-colors hover:bg-ink-850"
                  >
                    <button
                      type="button"
                      onClick={() => onOpenBookmark(bm)}
                      className="min-w-0 flex-1 truncate text-left text-mist-100"
                    >
                      {label}
                      <span className="text-mist-400"> · {formatMs(bm.position_ms)}</span>
                      {bm.label ? <span className="text-mist-400"> · {bm.label}</span> : null}
                    </button>
                    <button
                      type="button"
                      aria-label={`Remove bookmark in ${label}`}
                      onClick={() => onDeleteBookmark(bm.chapter_id)}
                      className="shrink-0 rounded-full p-1 text-mist-500 opacity-0 transition-opacity hover:text-rose-400 focus-visible:opacity-100 group-hover/row:opacity-100"
                    >
                      <X className="h-3.5 w-3.5" aria-hidden />
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      </details>
    </div>
  );
}
