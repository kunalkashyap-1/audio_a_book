"use client";

import Link from "next/link";
import { ArrowLeft, BookOpen, ChevronDown, RotateCcw, Trash2, Volume2 } from "lucide-react";
import { useEffect, useState } from "react";
import type { BookDetail, ChapterState, MyBook } from "@aab/contracts";
import { api, messageOf } from "@/lib/api";
import { bookStatusLabel, shortDate } from "@/lib/format";
import { CoverTile } from "@/components/CoverTile";

export default function MyBooksPage() {
  const [books, setBooks] = useState<MyBook[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const load = async () => {
    try {
      const page = await api.myBooks();
      setBooks(page.items);
      setError("");
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const remove = async (book: MyBook) => {
    if (
      !window.confirm(
        `Delete “${book.title}”?\n\n` +
        "The book will be deleted from your library and Browse. You can restore it here at any time.",
      )
    ) {
      return;
    }
    try {
      await api.hideBook(book.id);
      setError("");
      await load();
    } catch (err) {
      setError(messageOf(err));
    }
  };

  const restore = async (book: MyBook) => {
    try {
      await api.unhideBook(book.id);
      await load();
    } catch (err) {
      setError(messageOf(err));
    }
  };

  const active = books.filter((book) => !book.deleted_at);
  const deleted = books.filter((book) => book.deleted_at);

  return (
    <main className="mx-auto w-full max-w-4xl px-4 py-10 sm:px-6">
      <Link
        href="/"
        className="inline-flex items-center gap-1.5 text-xs text-mist-400 hover:text-mist-100"
      >
        <ArrowLeft className="h-3.5 w-3.5" aria-hidden />
        Back to the catalogue
      </Link>

      <header className="mt-4">
        <p className="flex items-center gap-2 text-xs font-semibold uppercase tracking-[0.2em] text-mint-400">
          <BookOpen className="h-4 w-4" aria-hidden />
          Your uploads
        </p>
        <h1 className="mt-1 text-3xl font-black tracking-tight">My books</h1>
        <p className="mt-1 text-sm text-mist-400">
          Books you added to the catalogue. Delete or restore them here.
        </p>
      </header>

      {error && <p className="mt-4 text-xs text-rose-400">{error}</p>}

      {loading ? (
        <p className="mt-8 text-sm text-mist-400">Loading your books…</p>
      ) : books.length === 0 ? (
        <div className="mt-8 rounded-2xl border border-dashed border-ink-700 px-6 py-14 text-center">
          <h2 className="text-lg font-bold">You haven’t uploaded a book yet</h2>
          <p className="mx-auto mt-1 max-w-sm text-sm text-mist-400">
            Upload a book from the catalogue home and it will appear here.
          </p>
          <Link href="/" className="btn mt-5">
            Go to Browse
          </Link>
        </div>
      ) : (
        <div className="mt-6 space-y-6">
          {active.length > 0 && (
            <section>
              <h2 className="text-sm font-bold uppercase tracking-[0.16em] text-mist-400">
                Available · {active.length}
              </h2>
              <ul className="mt-2 space-y-1">
                {active.map((book) => (
                  <BookRow key={book.id} book={book} onRemove={() => void remove(book)} />
                ))}
              </ul>
            </section>
          )}

          {deleted.length > 0 && (
            <section>
              <h2 className="flex items-center gap-2 text-sm font-bold uppercase tracking-[0.16em] text-mist-400">
                <Trash2 className="h-4 w-4" aria-hidden />
                Deleted · {deleted.length}
              </h2>
              <ul className="mt-2 space-y-1">
                {deleted.map((book) => (
                  <BookRow
                    key={book.id}
                    book={book}
                    deleted
                    onRestore={() => void restore(book)}
                  />
                ))}
              </ul>
            </section>
          )}
        </div>
      )}
    </main>
  );
}

function BookRow({
  book,
  deleted = false,
  onRemove,
  onRestore,
}: {
  book: MyBook;
  deleted?: boolean;
  onRemove?: () => void;
  onRestore?: () => void;
}) {
  const status = bookStatusLabel(book.status);
  const voices = book.voices ?? [];
  const [voicesOpen, setVoicesOpen] = useState(false);
  return (
    <li className="rounded-lg bg-ink-900/70 p-2.5">
      <div className="flex flex-wrap items-center gap-3">
        <CoverTile seed={book.title} size={44} className="rounded" />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <p className="truncate text-sm font-semibold text-mist-100">{book.title}</p>
            {status && (
              <span
                className={
                  status === "Couldn’t prepare"
                    ? "badge !bg-rose-400/15 !text-rose-400"
                    : "badge badge-gold"
                }
              >
                {status}
              </span>
            )}
            {deleted && <span className="badge badge-grey">Deleted</span>}
            {book.engine_mismatch && (
              <span className="badge !bg-amber-400/15 !text-amber-200">
                Speech engine changed
              </span>
            )}
            {book.narration_warning && (
              <span className="badge !bg-amber-400/15 !text-amber-200">
                Narration needs review
              </span>
            )}
          </div>
          <p className="mt-0.5 truncate text-xs text-mist-400">
            {book.author || "Unknown author"} · {book.chapters}{" "}
            {book.chapters === 1 ? "chapter" : "chapters"}
            {book.series_title ? ` · ${book.series_title}` : ""}
            {book.created_at ? ` · added ${shortDate(book.created_at)}` : ""}
          </p>
          {(voices.length > 0 || book.narration_mode) && (
            <p className="mt-0.5 truncate text-xs text-mist-500">
              {voices.length > 0
                ? `Voices: ${voices.slice(0, 4).join(", ")}${
                    voices.length > 4 ? ` +${voices.length - 4}` : ""
                  }`
                : "No voices cast yet"}
              {book.voice_model_family ? ` · ${book.voice_model_family}` : ""}
              {book.narration_mode ? ` · narration: ${book.narration_mode}` : ""}
              {book.narration_character ? ` (${book.narration_character})` : ""}
            </p>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-1.5">
          {!deleted && (
            <button
              type="button"
              className="btn-ghost !px-3 !py-1.5 !text-xs"
              aria-expanded={voicesOpen}
              onClick={() => setVoicesOpen((open) => !open)}
            >
              <Volume2 className="h-3.5 w-3.5" aria-hidden />
              Voices
              <ChevronDown
                className={`h-3.5 w-3.5 transition-transform ${voicesOpen ? "rotate-180" : ""}`}
                aria-hidden
              />
            </button>
          )}
          {!deleted && (
            <Link href={`/?book=${encodeURIComponent(book.id)}`} className="btn-ghost !px-3 !py-1.5 !text-xs">
              Open
            </Link>
          )}
          {deleted && onRestore && (
            <button type="button" className="btn-ghost !px-3 !py-1.5 !text-xs" onClick={onRestore}>
              <RotateCcw className="h-3.5 w-3.5" aria-hidden />
              Restore
            </button>
          )}
          {!deleted && onRemove && (
            <button
              type="button"
              className="btn-ghost !px-2.5 !py-1.5 !text-xs !text-rose-400"
              onClick={onRemove}
              aria-label={`Delete ${book.title}`}
            >
              <Trash2 className="h-3.5 w-3.5" aria-hidden />
              Delete
            </button>
          )}
        </div>
      </div>

      {!deleted && book.engine_mismatch && (
        <p className="mt-2 rounded-lg border border-amber-400/40 bg-amber-400/5 px-3 py-2 text-xs leading-relaxed text-amber-200">
          These voices were cast for{" "}
          <span className="font-semibold">{book.voice_model_family ?? "another engine"}</span>
          , but the speech engine now is{" "}
          <span className="font-semibold">{book.active_model_family ?? "different"}</span>.
          Open the book and prepare the chapters again to refresh the audio.
        </p>
      )}

      {!deleted && voicesOpen && <VoicePanel book={book} />}
    </li>
  );
}

/** Per-chapter narration voices; the account's choice wins over the global default. */
function VoicePanel({ book }: { book: MyBook }) {
  const [detail, setDetail] = useState<BookDetail | null>(null);
  const [error, setError] = useState("");
  const [busyOrdinal, setBusyOrdinal] = useState<number | null>(null);

  useEffect(() => {
    let cancelled = false;
    void api
      .book(book.id)
      .then((next) => {
        if (!cancelled) setDetail(next);
      })
      .catch((err) => {
        if (!cancelled) setError(messageOf(err));
      });
    return () => { cancelled = true; };
  }, [book.id]);

  const change = async (chapter: ChapterState, characterId: string) => {
    setBusyOrdinal(chapter.ordinal);
    setError("");
    try {
      if (characterId) {
        await api.setMyNarration(book.id, chapter.ordinal, characterId);
      } else {
        await api.clearMyNarration(book.id, chapter.ordinal);
      }
      setDetail(await api.book(book.id));
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setBusyOrdinal(null);
    }
  };

  const cast = (detail?.cast ?? []).filter((member) => member.character_id);

  return (
    <div className="mt-3 space-y-2 rounded-lg border border-ink-800 bg-ink-950/40 p-3">
      <p className="text-xs leading-relaxed text-mist-400">
        Who reads the prose of each chapter. Your choice applies only to your account;
        clearing it uses the library default.
      </p>
      {error && <p className="text-xs text-rose-400">{error}</p>}
      {!detail ? (
        <p className="text-xs text-mist-400">Loading chapters…</p>
      ) : detail.chapters.length === 0 ? (
        <p className="text-xs text-mist-400">No chapters yet.</p>
      ) : (
        <ul className="space-y-1.5">
          {detail.chapters.map((chapter) => (
            <li
              key={chapter.id}
              className="flex flex-wrap items-center gap-2 rounded bg-ink-900/70 px-2.5 py-1.5"
            >
              <div className="min-w-0 flex-1">
                <p className="truncate text-xs font-semibold text-mist-200">
                  {chapter.ordinal + 1}. {chapter.title}
                </p>
                <p className="truncate text-[11px] text-mist-500">
                  {chapter.narration_mode ?? "narration not decided"}
                  {chapter.narration_character ? ` · ${chapter.narration_character}` : ""}
                  {chapter.narration_override_source === "user"
                    ? " · your choice"
                    : chapter.narration_override_source === "global"
                      ? " · library default"
                      : ""}
                  {chapter.audio_stale ? " · audio needs re-rendering" : ""}
                </p>
              </div>
              <select
                className="input !w-auto !py-1 !text-xs"
                aria-label={`Narration voice for chapter ${chapter.ordinal + 1}`}
                value={chapter.narration_override_character_id ?? ""}
                disabled={busyOrdinal === chapter.ordinal}
                onChange={(event) => void change(chapter, event.target.value)}
              >
                <option value="">
                  Automatic{chapter.narration_character ? ` · ${chapter.narration_character}` : ""}
                </option>
                {cast.map((member) => (
                  <option key={member.character_id} value={member.character_id ?? ""}>
                    {member.name}
                    {member.voice ? ` · ${member.voice}` : ""}
                  </option>
                ))}
              </select>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
