"use client";

/**
 * The listen screen — a typed port of the zero-build player. It owns catalogue selection,
 * generation, render polling, playback and progress persistence, and composes the presentational
 * components. All network calls go through `api`, so API shapes stay generated.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import type {
  BookDetail as BookDetailType,
  BookSummary,
  BookmarkOut,
  ChapterManifest,
  Health,
  RenderPending,
} from "@aab/contracts";
import {
  api,
  getAccessToken,
  mediaUrl,
  messageOf,
} from "@/lib/api";
import { hueFor } from "@/lib/cover";
import { useMediaSession } from "@/lib/useMediaSession";
import { BookDetail } from "./BookDetail";
import { Header } from "./Header";
import { PlayerBar } from "./PlayerBar";
import { Sidebar } from "./Sidebar";

export function PlayerApp() {
  const [health, setHealth] = useState<Health | null>(null);
  const [books, setBooks] = useState<BookSummary[]>([]);
  const [bookId, setBookId] = useState<string | null>(null);
  const [book, setBook] = useState<BookDetailType | null>(null);
  const [playingId, setPlayingId] = useState<string | null>(null);
  const [manifest, setManifest] = useState<ChapterManifest | null>(null);
  const [nowState, setNowState] = useState("");
  const [progressPct, setProgressPct] = useState(0);
  const [chapterStates, setChapterStates] = useState<Record<string, string>>({});
  const [search, setSearch] = useState("");
  const [error, setError] = useState("");
  const [generating, setGenerating] = useState(false);
  const [bookmarks, setBookmarks] = useState<BookmarkOut[]>([]);
  const [prefetched, setPrefetched] = useState<{
    chapterId: string;
    manifest: ChapterManifest;
  } | null>(null);
  const [rate, setRateState] = useState<number>(() => {
    if (typeof window !== "undefined") {
      const stored = Number(localStorage.getItem("aab:rate") || "");
      if (stored === 1 || stored === 1.25 || stored === 1.5 ||
          stored === 1.75 || stored === 2) {
        return stored;
      }
    }
    return 1;
  });
  const [sleepUntil, setSleepUntilState] = useState<number | null>(() => {
    if (typeof window !== "undefined") {
      const until = Number(localStorage.getItem("aab:sleepUntil") || "");
      if (until > Date.now()) return until;
    }
    return null;
  });

  const audioRef = useRef<HTMLAudioElement | null>(null);
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const lastSavedRef = useRef(0);
  const prefetchInFlight = useRef(false);

  const setChapterState = useCallback((id: string, text: string) => {
    setChapterStates((previous) => ({ ...previous, [id]: text }));
  }, []);

  const loadBooks = useCallback(async () => {
    try {
      const page = await api.books();
      setBooks(page.items);
    } catch (err) {
      setError(messageOf(err));
    }
  }, []);

  const openBook = useCallback(async (id: string) => {
    try {
      const detail = await api.book(id);
      setBookId(id);
      setBook(detail);
      setError("");
    } catch (err) {
      setError(messageOf(err));
    }
  }, []);

  const refreshBook = useCallback(async () => {
    if (!bookId) return;
    try {
      setBook(await api.book(bookId));
    } catch {
      // A transient failure while polling is not worth interrupting playback.
    }
  }, [bookId]);

  // Boot: health, catalogue, and an optional ?book=<id> deep link from the library.
  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        setHealth(await api.health());
      } catch {
        // health text falls back to "offline"
      }
      await loadBooks();
      void loadBookmarks();
      const requested =
        typeof window !== "undefined"
          ? new URLSearchParams(window.location.search).get("book")
          : null;
      if (requested && !cancelled) await openBook(requested);
    })();
    return () => {
      cancelled = true;
    };
  }, [loadBooks, openBook]);

  useEffect(() => {
    const timer = setInterval(() => {
      void api.health().then(setHealth).catch(() => {});
    }, 30000);
    return () => clearInterval(timer);
  }, []);

  useEffect(() => {
    const timer = setInterval(() => {
      if (!playingId) void refreshBook();
    }, 12000);
    return () => clearInterval(timer);
  }, [playingId, refreshBook]);

  useEffect(
    () => () => {
      if (pollRef.current) clearInterval(pollRef.current);
    },
    [],
  );

  // Start playback from a finished manifest, restoring the saved position first.
  const start = useCallback(
    async (chapterId: string, finished: ChapterManifest) => {
      const audio = audioRef.current;
      if (!audio || !finished.master_url) {
        setNowState("no audio");
        return;
      }

      let savedMs = 0;
      if (getAccessToken()) {
        try {
          const progress = await api.progress(chapterId);
          savedMs = progress?.position_ms ?? 0;
        } catch {
          // Fall through to the local position.
        }
      }
      if (!savedMs && typeof window !== "undefined") {
        savedMs = Number(localStorage.getItem(`pos:${chapterId}`) || 0);
      }

      if (savedMs > 2000) {
        audio.addEventListener(
          "loadedmetadata",
          () => {
            try {
              audio.currentTime = savedMs / 1000;
            } catch {
              /* metadata may not be seekable yet */
            }
          },
          { once: true },
        );
      }

      audio.src = mediaUrl(finished.master_url);
      void audio.play().catch(() => {});
      lastSavedRef.current = savedMs;

      setManifest(finished);
      setNowState(finished.complete ? "" : "partial");
      setChapterState(chapterId, "playing");
      void refreshBook();
    },
    [refreshBook, setChapterState],
  );

  // poll a rendering chapter until its manifest is ready.
  const startPolling = useCallback(
    (chapterId: string) => {
      if (pollRef.current) clearInterval(pollRef.current);
      let attempts = 0;
      pollRef.current = setInterval(() => {
        attempts += 1;
        if (attempts > 400) {
          if (pollRef.current) clearInterval(pollRef.current);
          setNowState("render timed out");
          return;
        }
        void (async () => {
          try {
            const { status, data } = await api.renderStatus(chapterId);
            if (status === 200) {
              if (pollRef.current) clearInterval(pollRef.current);
              await start(chapterId, data as ChapterManifest);
              return;
            }
            const info = data as RenderPending;
            if (info.total) {
              setChapterState(chapterId, `${info.progress}/${info.total}`);
              setNowState(`rendering ${info.progress}/${info.total}`);
              setProgressPct((100 * info.progress) / info.total);
            } else {
              setChapterState(chapterId, info.status || "queued");
              setNowState(info.status || "queued");
            }
          } catch {
            // Keep polling through transient errors.
          }
        })();
      }, 1500);
    },
    [start, setChapterState],
  );

  const playChapter = useCallback(
    async (chapterId: string) => {
      if (pollRef.current) clearInterval(pollRef.current);
      const audio = audioRef.current;
      if (audio) {
        audio.pause();
        audio.removeAttribute("src");
        audio.load();
      }
      setPlayingId(chapterId);
      setManifest(null);
      setNowState("");
      setProgressPct(0);
      setPrefetched(null);

      try {
        const { status, data } = await api.renderStatus(chapterId);
        if (status === 200) {
          await start(chapterId, data as ChapterManifest);
          return;
        }
        setChapterState(chapterId, "queued…");
        setNowState("queued…");
        await api.render(chapterId);
        startPolling(chapterId);
      } catch (err) {
        setError(messageOf(err));
        setChapterState(chapterId, "error");
      }
    },
    [start, startPolling, setChapterState],
  );

  const prevChapter = useCallback(() => {
    const chapters = book?.chapters ?? [];
    const index = chapters.findIndex((chapter) => chapter.id === playingId);
    if (index > 0) void playChapter(chapters[index - 1].id);
  }, [book, playingId, playChapter]);

  const nextChapter = useCallback(() => {
    const chapters = book?.chapters ?? [];
    const index = chapters.findIndex((chapter) => chapter.id === playingId);
    if (index >= 0 && index + 1 < chapters.length) {
      const nextId = chapters[index + 1].id;
      if (prefetched?.chapterId === nextId) {
        // The manifest was already fetched; skip the render wait entirely.
        setPrefetched(null);
        void start(nextId, prefetched.manifest);
        return;
      }
      void playChapter(nextId);
    }
  }, [book, playingId, prefetched, playChapter, start]);

  const setRate = useCallback((value: number) => {
    setRateState(value);
    try {
      localStorage.setItem("aab:rate", String(value));
    } catch {
      /* storage may be unavailable */
    }
    const audio = audioRef.current;
    if (audio) audio.playbackRate = value;
  }, []);

  const setSleepUntil = useCallback((until: number | null) => {
    setSleepUntilState(until);
    try {
      localStorage.setItem("aab:sleepUntil", until == null ? "" : String(until));
    } catch {
      /* storage may be unavailable */
    }
  }, []);

  useEffect(() => {
    const timer = setInterval(() => {
      if (sleepUntil != null && Date.now() >= sleepUntil) {
        setSleepUntil(null);
        audioRef.current?.pause();
      }
    }, 5000);
    return () => clearInterval(timer);
  }, [sleepUntil, setSleepUntil]);

  const loadBookmarks = useCallback(async () => {
    try {
      const page = await api.bookmarks();
      setBookmarks(page.items);
    } catch {
      // Best-effort: keep the previous list on transient errors.
    }
  }, []);

  const bookmarkCurrent = useCallback(() => {
    const chapterId = playingId ?? book?.chapters[0]?.id;
    if (!chapterId) return;
    const audio = audioRef.current;
    const pos = playingId && audio && audio.currentTime > 0
      ? Math.round(audio.currentTime * 1000)
      : Number(localStorage.getItem(`pos:${chapterId}`) || 0);
    void api
      .saveBookmark(chapterId, { position_ms: pos })
      .then(loadBookmarks)
      .catch(() => {});
  }, [playingId, book, loadBookmarks]);

  const openBookmark = useCallback((bm: BookmarkOut) => {
    const audio = audioRef.current;
    if (audio && manifest && playingId === bm.chapter_id) {
      try {
        audio.currentTime = bm.position_ms / 1000;
        void audio.play();
      } catch {
        /* seek may be refused before metadata loads */
      }
      return;
    }
    void playChapter(bm.chapter_id);
  }, [manifest, playingId, playChapter]);

  const deleteBookmark = useCallback((chapterId: string) => {
    void api
      .deleteBookmark(chapterId)
      .then(loadBookmarks)
      .catch(() => {});
  }, [loadBookmarks]);

  // Spec 05 §8: prefetch the next chapter once the current one is mostly played —
  // adaptive: only while the audio buffer has healthy headroom ahead of playback.
  const shouldPrefetch = useCallback(
    (audio: HTMLAudioElement) => {
      if (!playingId || !audio.duration || !audio.buffered.length) return false;
      if (audio.buffered.end(audio.buffered.length - 1) - audio.currentTime < 15) return false;
      const frac = audio.currentTime / audio.duration;
      const remainingMs = (audio.duration - audio.currentTime) * 1000;
      return frac >= 0.55 || remainingMs <= 120_000;
    },
    [playingId],
  );

  const prefetchNext = useCallback(
    (currentChapterId: string) => {
      if (prefetchInFlight.current || prefetched) return;
      const chapters = book?.chapters ?? [];
      const index = chapters.findIndex((chapter) => chapter.id === currentChapterId);
      const next = index >= 0 ? chapters[index + 1] : undefined;
      if (!next) return;
      prefetchInFlight.current = true;
      void (async () => {
        try {
          const { status, data } = await api.renderStatus(next.id);
          if (status === 200 && !prefetched) {
            setPrefetched({ chapterId: next.id, manifest: data as ChapterManifest });
          }
        } catch {
          // Prefetch is best-effort; the normal play path retries on the next tick.
        }
        prefetchInFlight.current = false;
      })();
    },
    [book, prefetched],
  );

  const onTimeUpdate = useCallback(() => {
    const audio = audioRef.current;
    if (!audio || !audio.duration || !playingId) return;
    setProgressPct((100 * audio.currentTime) / audio.duration);
    const positionMs = Math.round(audio.currentTime * 1000);
    try {
      localStorage.setItem(`pos:${playingId}`, String(positionMs));
    } catch {
      // Storage may be unavailable in private mode.
    }
    if (getAccessToken() && positionMs - lastSavedRef.current > 5000) {
      lastSavedRef.current = positionMs;
      void api
        .saveProgress(playingId, {
          position_ms: positionMs,
          duration_ms: Math.round(audio.duration * 1000),
        })
        .catch(() => {});
    }
    if (shouldPrefetch(audio)) void prefetchNext(playingId);
  }, [playingId, shouldPrefetch, prefetchNext]);

  const generateAll = useCallback(async () => {
    if (!book) return;
    setGenerating(true);
    try {
      await api.generate(book.work.id);
      setTimeout(() => {
        void refreshBook();
      }, 800);
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setGenerating(false);
    }
  }, [book, refreshBook]);

  const onUploaded = useCallback(
    async (id: string) => {
      await loadBooks();
      await openBook(id);
      setTimeout(() => {
        void api
          .book(id)
          .then(setBook)
          .catch(() => {});
      }, 2500);
    },
    [loadBooks, openBook],
  );

  const playing = book?.chapters.find((chapter) => chapter.id === playingId) ?? null;

  useMediaSession({
    book,
    playing,
    audioRef,
    onNext: nextChapter,
    onPrev: prevChapter,
  });

  // Spotify-style keyboard shortcuts. Never fire while typing in a field.
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      if (
        target &&
        (target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.tagName === "SELECT" ||
          target.isContentEditable)
      ) {
        return;
      }
      const audio = audioRef.current;
      if (!audio || !playing) return;

      switch (event.key) {
        case " ":
          event.preventDefault();
          if (audio.paused) void audio.play().catch(() => {});
          else audio.pause();
          break;
        case "ArrowLeft":
          event.preventDefault();
          audio.currentTime = Math.max(0, audio.currentTime - 5);
          break;
        case "ArrowRight":
          event.preventDefault();
          if (isFinite(audio.duration)) {
            audio.currentTime = Math.min(audio.duration, audio.currentTime + 5);
          }
          break;
        case "ArrowUp":
          event.preventDefault();
          audio.volume = Math.min(1, audio.volume + 0.05);
          break;
        case "ArrowDown":
          event.preventDefault();
          audio.volume = Math.max(0, audio.volume - 0.05);
          break;
        case "n":
        case "N":
          nextChapter();
          break;
        case "p":
        case "P":
          prevChapter();
          break;
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [playing, audioRef, nextChapter, prevChapter]);

  const heroHue = hueFor(book?.work.title ?? playing?.title ?? "Open Audio Book");

  return (
    <div
      className="hero-tint min-h-screen transition-[background] duration-700"
      style={{ "--hero-hue": heroHue } as React.CSSProperties}
    >
      <Header health={health} />

      {error && (
        <div className="mx-5 mt-3 flex items-center justify-between gap-3 rounded-lg border border-rose-400/40 bg-rose-400/10 px-4 py-2 text-sm text-rose-400">
          <span>{error}</span>
          <button type="button" aria-label="Dismiss" onClick={() => setError("")}>
            ✕
          </button>
        </div>
      )}

      <main className="grid pb-28 lg:grid-cols-[300px_minmax(0,1fr)] lg:pb-32">
        <Sidebar
          books={books}
          activeId={bookId}
          search={search}
          onSearch={setSearch}
          onRefresh={() => void loadBooks()}
          onOpen={(id) => void openBook(id)}
          onUploaded={(id) => void onUploaded(id)}
        />

        <section className="min-w-0 max-w-5xl p-4 sm:p-6 lg:p-8">
          {book ? (
            <BookDetail
              book={book}
              playingId={playingId}
              chapterStates={chapterStates}
              onPlay={(id) => void playChapter(id)}
              onGenerate={() => void generateAll()}
              generating={generating}
              bookmarks={bookmarks}
              onBookmarkCurrent={bookmarkCurrent}
              onOpenBookmark={openBookmark}
              onDeleteBookmark={deleteBookmark}
            />
          ) : (
            <p className="text-mist-400">Choose a book to begin.</p>
          )}

          <PlayerBar
            playing={playing}
            nowState={nowState}
            progressPct={progressPct}
            audioRef={audioRef}
            onTimeUpdate={onTimeUpdate}
            onEnded={nextChapter}
            onNext={nextChapter}
            onPrev={prevChapter}
            rate={rate}
            onRateChange={setRate}
            sleepUntil={sleepUntil}
            onSleepChange={setSleepUntil}
            onBookmark={bookmarkCurrent}
          />
        </section>
      </main>
    </div>
  );
}
