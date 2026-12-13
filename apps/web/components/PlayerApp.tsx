"use client";

/**
 * The listen screen — a typed port of the zero-build player. It owns catalogue selection,
 * generation, render polling, playback and progress persistence, and composes the presentational
 * components. All network calls go through `api`, so API shapes stay generated.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { X } from "lucide-react";
import type {
  BookDetail as BookDetailType,
  BookProgress,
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
import { subscribeEvents } from "@/lib/events";
import { timeUntil } from "@/lib/format";
import { useMediaSession } from "@/lib/useMediaSession";
import { BookDetail } from "./BookDetail";
import { BrowseView } from "./BrowseView";
import { Header } from "./Header";
import { LibraryView } from "./LibraryView";
import { PlayerBar } from "./PlayerBar";
import { Sidebar } from "./Sidebar";

type View = "browse" | "library" | "book";

function pushUrl(url: string): void {
  if (typeof window === "undefined") return;
  const current = `${window.location.pathname}${window.location.search}`;
  if (current === url) return;
  window.history.pushState({}, "", url);
}

function playableChapter(detail: BookDetailType): string | null {
  const first = detail.chapters.find(
    (chapter) => chapter.status !== "processing" && chapter.status !== "empty",
  );
  return first?.id ?? detail.chapters[0]?.id ?? null;
}

export function PlayerApp() {
  const [health, setHealth] = useState<Health | null>(null);
  const [books, setBooks] = useState<BookSummary[]>([]);
  const [booksLoading, setBooksLoading] = useState(true);
  const [libraryIds, setLibraryIds] = useState<Set<string>>(() => new Set());
  const [hiddenBooks, setHiddenBooks] = useState<BookSummary[]>([]);
  const [view, setView] = useState<View>("browse");
  const [bookId, setBookId] = useState<string | null>(null);
  const [book, setBook] = useState<BookDetailType | null>(null);
  const [bookProgress, setBookProgress] = useState<BookProgress | null>(null);
  const [uploadOpen, setUploadOpen] = useState(false);
  const [playingId, setPlayingId] = useState<string | null>(null);
  // The detail for the book that owns the audio: opening another book while
  // listening must not clear the bar or misroute next/previous.
  const [playbackBook, setPlaybackBook] = useState<BookDetailType | null>(null);
  const [manifest, setManifest] = useState<ChapterManifest | null>(null);
  const [nowState, setNowState] = useState("");
  const [progressPct, setProgressPct] = useState(0);
  const [chapterStates, setChapterStates] = useState<Record<string, string>>({});
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [generating, setGenerating] = useState(false);
  const [bookmarks, setBookmarks] = useState<BookmarkOut[]>([]);
  const [prefetched, setPrefetched] = useState<{
    chapterId: string;
    manifest: ChapterManifest;
  } | null>(null);
  const [rate, setRateState] = useState<number>(() => {
    if (typeof window !== "undefined") {
      const stored = Number(localStorage.getItem("aab:rate") || "");
      // Any sane speed is accepted, including the slower-than-1x options.
      if (stored >= 0.5 && stored <= 3) return stored;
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
  // One prefetch attempt per next chapter and book. A 202 (render pending) used to
  // leave `prefetched` null, so every `timeupdate` retried the same request.
  const prefetchAttempted = useRef<Set<string>>(new Set());
  const playbackBookKey = useRef<string | null>(null);
  const listViewRef = useRef<"browse" | "library">("browse");

  useEffect(() => () => {
    if (pollRef.current) clearInterval(pollRef.current);
  }, []);

  const setChapterState = useCallback((id: string, text: string) => {
    setChapterStates((previous) => ({ ...previous, [id]: text }));
  }, []);

  const loadBooks = useCallback(async () => {
    try {
      const page = await api.books();
      setBooks(page.items);
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setBooksLoading(false);
    }
  }, []);

  const loadLibrary = useCallback(async () => {
    if (!getAccessToken()) return;
    try {
      const page = await api.library();
      setLibraryIds(new Set(page.items.map((item) => item.id)));
    } catch {
      // A signed-in user can still browse when the shelf call fails transiently.
    }
  }, []);

  const loadHidden = useCallback(async () => {
    if (!getAccessToken()) return;
    try {
      const page = await api.hiddenBooks();
      setHiddenBooks(page.items);
    } catch {
      // Hidden is a convenience view; a transient failure must not block browsing.
    }
  }, []);

  const loadProgress = useCallback(async (workId: string) => {
    try {
      setBookProgress(await api.bookProgress(workId));
    } catch {
      setBookProgress(null);
    }
  }, []);

  const loadBookmarks = useCallback(async () => {
    try {
      const page = await api.bookmarks();
      setBookmarks(page.items);
    } catch {
      // Best-effort: keep the previous list on transient errors.
    }
  }, []);

  const openBook = useCallback(async (id: string, options?: { push?: boolean }) => {
    try {
      const detail = await api.book(id);
      setBookId(id);
      setBook(detail);
      setView("book");
      setError("");
      if (options?.push !== false) pushUrl(`/?book=${encodeURIComponent(id)}`);
      void loadProgress(id);
    } catch (err) {
      setError(messageOf(err));
    }
  }, [loadProgress]);

  const refreshBook = useCallback(async () => {
    if (!bookId) return;
    try {
      setBook(await api.book(bookId));
    } catch {
      // A transient failure while polling is not worth interrupting playback.
    }
  }, [bookId]);

  // Live updates for this account: ingestion, chapter audio and imports all land
  // while the user is anywhere in the app, so the catalogue and open book refresh
  // without a page reload. Throttled because a render emits many progress events.
  const liveRef = useRef({ loadBooks, loadLibrary, refreshBook, bookId });
  liveRef.current = { loadBooks, loadLibrary, refreshBook, bookId };
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | null = null;
    let pending = false;
    const flush = () => {
      timer = null;
      if (!pending) return;
      pending = false;
      void liveRef.current.loadBooks();
      void liveRef.current.loadLibrary();
      if (liveRef.current.bookId) void liveRef.current.refreshBook();
    };
    const unsubscribe = subscribeEvents(() => {
      pending = true;
      if (!timer) timer = setTimeout(flush, 800);
    });
    return () => {
      unsubscribe();
      if (timer) clearTimeout(timer);
    };
  }, []);

  // Boot: health, catalogue, shelf, bookmarks, and a deep link (?book= / ?view=library).
  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        setHealth(await api.health());
      } catch {
        // health text falls back to "offline"
      }
      await loadBooks();
      void loadLibrary();
      void loadHidden();
      void loadBookmarks();
      if (cancelled || typeof window === "undefined") return;
      const params = new URLSearchParams(window.location.search);
      const requested = params.get("book");
      if (requested) {
        await openBook(requested, { push: false });
      } else if (params.get("view") === "library") {
        listViewRef.current = "library";
        setView("library");
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [loadBooks, loadLibrary, loadHidden, loadBookmarks, openBook]);

  useEffect(() => {
    const timer = setInterval(() => {
      void api.health().then(setHealth).catch(() => {});
    }, 30000);
    return () => clearInterval(timer);
  }, []);

  useEffect(() => {
    const timer = setInterval(() => {
      if (!playingId && !document.hidden) void refreshBook();
    }, 30000);
    return () => clearInterval(timer);
  }, [playingId, refreshBook]);

  useEffect(
    () => () => {
      if (pollRef.current) clearInterval(pollRef.current);
    },
    [],
  );

  // Browser back/forward: keep the visible view in sync with the URL.
  useEffect(() => {
    const onPop = () => {
      const params = new URLSearchParams(window.location.search);
      const requested = params.get("book");
      if (requested) {
        void openBook(requested, { push: false });
        return;
      }
      const next = params.get("view") === "library" ? "library" : "browse";
      listViewRef.current = next;
      setView(next);
    };
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, [openBook]);

  // Start playback from a finished manifest, restoring the saved position first.
  const start = useCallback(
    async (chapterId: string, finished: ChapterManifest) => {
      const audio = audioRef.current;
      if (!audio || !finished.master_url) {
        setNowState("No audio is available for this chapter.");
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
      // The saved position may belong to an older, longer master: a re-render can
      // shorten the chapter. Seeking past the end clamps to the end and fires
      // `ended`, which would immediately advance to the next chapter. A position at
      // (or near) the new end means the chapter is finished: restart it instead.
      const totalMs = finished.duration_ms ?? 0;
      if (totalMs > 0) {
        savedMs = savedMs >= totalMs - 2000 ? 0 : Math.min(savedMs, totalMs - 2000);
      }

      if (savedMs > 2000) {
        audio.addEventListener(
          "loadedmetadata",
          () => {
            try {
              // The decoded media duration is the final authority; the manifest is
              // exact but a container may round slightly differently.
              const cap = Math.max(0, (audio.duration || totalMs / 1000) - 2);
              audio.currentTime = Math.min(savedMs / 1000, cap);
            } catch {
              /* metadata may not be seekable yet */
            }
          },
          { once: true },
        );
      }

      audio.src = mediaUrl(finished.master_url);
      audio.playbackRate = rate;
      void audio.play().catch(() => {});
      lastSavedRef.current = savedMs;

      setManifest(finished);
      setNowState(finished.complete ? "" : "partial");
      setChapterState(chapterId, "playing");
      void refreshBook();
    },
    [rate, refreshBook, setChapterState],
  );

  // Poll a rendering chapter until its manifest is ready. There is deliberately no
  // wall-clock cap: an edge-class CPU can take hours for a long chapter, and a fixed
  // "timeout" only hides a healthy, progressing job. We stop on a manifest, on a
  // terminal job failure, and otherwise keep going; a stall is surfaced as a note.
  const startPolling = useCallback(
    (chapterId: string, minGeneration = 0) => {
      if (pollRef.current) clearInterval(pollRef.current);
      let lastProgress = -1;
      let lastStatus = "";
      let lastChangeAt = Date.now();
      // Back off while nothing changes: a long render must not cost one request
      // every 1.5 s for hours, and a hidden tab costs nothing at all.
      let delay = 1500;
      let lastCheck = 0;
      pollRef.current = setInterval(() => {
        if (document.hidden) return;
        if (Date.now() - lastCheck < delay) return;
        lastCheck = Date.now();
        void (async () => {
          try {
            const { status, data } = await api.renderStatus(chapterId);
            if (status === 200) {
              const ready = data as ChapterManifest;
              // A rebuild keeps the old master published until the new
              // generation lands: don't start playback from the stale one.
              if ((ready.render_generation ?? 1) < minGeneration) {
                setChapterState(chapterId, "Re-rendering…");
                return;
              }
              if (pollRef.current) clearInterval(pollRef.current);
              await start(chapterId, ready);
              return;
            }
            const info = data as RenderPending;
            // A terminal job failure is not a timeout: stop polling and show why.
            if (info.status === "failed" || info.status === "dead"
                || info.status === "cancelled") {
              if (pollRef.current) clearInterval(pollRef.current);
              setChapterState(chapterId, "Couldn’t prepare");
              setNowState(info.job_error
                ? `Couldn’t prepare audio: ${info.job_error}`
                : "We couldn’t prepare this chapter. Try again in a moment.");
              return;
            }
            if (info.progress !== lastProgress || info.status !== lastStatus) {
              lastProgress = info.progress;
              lastStatus = info.status;
              lastChangeAt = Date.now();
              delay = 1500;
            } else {
              delay = Math.min(15000, Math.round(delay * 1.5));
            }
            const idleMin = Math.floor((Date.now() - lastChangeAt) / 60_000);
            const note = idleMin >= 10 ? ` · still working` : "";
            if (info.total) {
              setChapterState(chapterId, `Preparing ${info.progress}/${info.total}`);
              setNowState(`Preparing audio · ${info.progress}/${info.total}${note}`);
              setProgressPct((100 * info.progress) / info.total);
            } else {
              setChapterState(chapterId, "Preparing audio…");
              setNowState(`Preparing audio…${note}`);
            }
          } catch {
            // Keep polling through transient errors.
          }
        })();
      }, 1000);
    },
    [start, setChapterState],
  );

  // Operator/owner action from the chapter menu: replace a master even when the
  // text and voices are unchanged.
  const rerenderChapter = useCallback(
    async (chapterId: string) => {
      try {
        const result = await api.render(chapterId, {
          rebuild: true,
          reason: "manual chapter re-render",
        });
        setChapterState(chapterId, "Re-rendering…");
        startPolling(chapterId, result.render_generation ?? 1);
      } catch {
        setChapterState(chapterId, "Couldn’t re-render");
      }
    },
    [startPolling, setChapterState],
  );

  const playChapter = useCallback(
    async (chapterId: string, fromBook?: BookDetailType) => {
      if (fromBook) {
        const bookKey = fromBook.work.id;
        if (playbackBookKey.current !== bookKey) {
          // New book: allow one prefetch attempt per chapter in this book again, and
          // make any response still in flight from the previous book a no-op.
          playbackBookKey.current = bookKey;
          prefetchAttempted.current.clear();
          prefetchInFlight.current = false;
        }
        setPlaybackBook(fromBook);
      }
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
        setChapterState(chapterId, "Preparing audio…");
        setNowState("Preparing audio…");
        await api.render(chapterId);
        startPolling(chapterId);
      } catch (err) {
        setError(messageOf(err));
        setChapterState(chapterId, "Couldn’t prepare");
      }
    },
    [start, startPolling, setChapterState],
  );

  const prevChapter = useCallback(() => {
    const chapters = playbackBook?.chapters ?? [];
    const index = chapters.findIndex((chapter) => chapter.id === playingId);
    if (index > 0) void playChapter(chapters[index - 1].id, playbackBook ?? undefined);
  }, [playbackBook, playingId, playChapter]);

  const nextChapter = useCallback(() => {
    const chapters = playbackBook?.chapters ?? [];
    const index = chapters.findIndex((chapter) => chapter.id === playingId);
    if (index >= 0 && index + 1 < chapters.length) {
      const nextId = chapters[index + 1].id;
      if (prefetched?.chapterId === nextId) {
        // The manifest was already fetched; skip the render wait entirely. Still move
        // the selection: the footer and the book page read `playingId`, not `start`'s
        // local state, so leaving it behind shows the previous chapter while the next
        // one plays.
        setPrefetched(null);
        setPlayingId(nextId);
        void start(nextId, prefetched.manifest);
        return;
      }
      void playChapter(nextId, playbackBook ?? undefined);
    }
  }, [playbackBook, playingId, prefetched, playChapter, start]);

  // Card play button: open the book and start its first renderable chapter.
  const playBook = useCallback(
    async (id: string) => {
      try {
        const detail = await api.book(id);
        setBookId(id);
        setBook(detail);
        setView("book");
        setError("");
        pushUrl(`/?book=${encodeURIComponent(id)}`);
        let resume: string | null = playableChapter(detail);
        try {
          const progress = await api.bookProgress(id);
          setBookProgress(progress);
          if (progress.last) resume = progress.last.chapter_id;
        } catch {
          // No saved position: start at the first renderable chapter.
        }
        if (resume) void playChapter(resume, detail);
      } catch (err) {
        setError(messageOf(err));
      }
    },
    [loadProgress, playChapter],
  );

  // Card play button: play/resume this book, or pause it when it is the one playing.
  const toggleBookPlayback = useCallback(
    async (id: string) => {
      if (playbackBook?.work.id === id && playingId) {
        const audio = audioRef.current;
        if (!audio) return;
        if (audio.ended) {
          void playChapter(playingId, playbackBook);
          return;
        }
        if (audio.paused) void audio.play().catch(() => {});
        else audio.pause();
        return;
      }
      await playBook(id);
    },
    [playbackBook, playingId, playBook, playChapter],
  );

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
    void playChapter(bm.chapter_id, book ?? undefined);
  }, [book, manifest, playingId, playChapter]);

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
      const chapters = playbackBook?.chapters ?? [];
      const index = chapters.findIndex((chapter) => chapter.id === currentChapterId);
      const next = index >= 0 ? chapters[index + 1] : undefined;
      if (!next || prefetchAttempted.current.has(next.id)) return;
      prefetchAttempted.current.add(next.id);
      const bookKey = playbackBook?.work.id ?? null;
      prefetchInFlight.current = true;
      void (async () => {
        try {
          const { status, data } = await api.renderStatus(next.id);
          // A response that arrives after the user switched books is stale; drop it
          // instead of preloading a chapter for a book that is no longer playing.
          if (status === 200 && playbackBookKey.current === bookKey) {
            setPrefetched((current) => current ?? {
              chapterId: next.id,
              manifest: data as ChapterManifest,
            });
          }
        } catch {
          // Prefetch is best-effort; playing the chapter uses the normal render path.
        }
        prefetchInFlight.current = false;
      })();
    },
    [playbackBook, prefetched],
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
    // Either direction: a backward seek must replace the stored position, not only
    // advance past the previous high-water mark.
    if (getAccessToken() && Math.abs(positionMs - lastSavedRef.current) > 5000) {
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

  // Persist the position now (local always, server when signed in). Used by pause,
  // the debounced seek handler and the pagehide flush.
  const savePosition = useCallback((options?: { keepalive?: boolean }) => {
    const audio = audioRef.current;
    if (!audio || !playingId || !audio.duration) return;
    const positionMs = Math.round(audio.currentTime * 1000);
    try {
      localStorage.setItem(`pos:${playingId}`, String(positionMs));
    } catch {
      // Storage may be unavailable in private mode.
    }
    if (!getAccessToken()) return;
    lastSavedRef.current = positionMs;
    void api
      .saveProgress(
        playingId,
        { position_ms: positionMs, duration_ms: Math.round(audio.duration * 1000) },
        options,
      )
      .catch(() => {});
  }, [playingId]);

  const seekSaveRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const onSeeked = useCallback(() => {
    // A slider drag emits many seeks; save once it settles.
    if (seekSaveRef.current) clearTimeout(seekSaveRef.current);
    seekSaveRef.current = setTimeout(() => savePosition(), 500);
  }, [savePosition]);

  const onEnded = useCallback(() => {
    // Record completion before advancing so the row matches the current master
    // instead of keeping a stale near-end position from an older, longer one.
    savePosition();
    nextChapter();
  }, [savePosition, nextChapter]);

  useEffect(() => {
    const flush = () => savePosition({ keepalive: true });
    window.addEventListener("pagehide", flush);
    return () => {
      window.removeEventListener("pagehide", flush);
      if (seekSaveRef.current) clearTimeout(seekSaveRef.current);
    };
  }, [savePosition]);

  const generateAll = useCallback(async () => {
    if (!book) return;
    setGenerating(true);
    setNotice("");
    try {
      const result = await api.generate(book.work.id);
      if (result.deferred > 0) {
        setNotice(
          `${result.jobs_created} chapter${result.jobs_created === 1 ? "" : "s"} queued. ` +
          `${result.deferred} more can be prepared after your shared-model limit resets` +
          (result.chapter_resets_at ? ` in ${timeUntil(result.chapter_resets_at)}` : "") +
          ". Add your own provider in Settings to remove the limit.",
        );
      }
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
      setUploadOpen(false);
      setTimeout(() => {
        void api
          .book(id)
          .then((detail) => {
            setBook(detail);
            void loadLibrary();
          })
          .catch(() => {});
      }, 2500);
    },
    [loadBooks, loadLibrary, openBook],
  );

  const toggleLibrary = useCallback(async () => {
    const id = book?.work.id;
    if (!id) return;
    const has = libraryIds.has(id);
    try {
      if (has) {
        await api.libraryRemove(id);
        setLibraryIds((previous) => {
          const next = new Set(previous);
          next.delete(id);
          return next;
        });
      } else {
        await api.libraryAdd(id);
        setLibraryIds((previous) => new Set(previous).add(id));
        // A hidden book is absent from the catalogue list; adding it back unhides it.
        void loadBooks();
        void loadHidden();
      }
    } catch (err) {
      setError(messageOf(err));
    }
  }, [book, libraryIds, loadBooks, loadHidden]);

  const removeFromLibrary = useCallback(async (id: string) => {
    try {
      await api.libraryRemove(id);
      setLibraryIds((previous) => {
        const next = new Set(previous);
        next.delete(id);
        return next;
      });
    } catch (err) {
      setError(messageOf(err));
    }
  }, []);

  const goHome = useCallback(() => {
    listViewRef.current = "browse";
    setView("browse");
    pushUrl("/");
  }, []);

  const goLibrary = useCallback(() => {
    listViewRef.current = "library";
    setView("library");
    pushUrl("/?view=library");
  }, []);

  const goBack = useCallback(() => {
    if (listViewRef.current === "library") {
      setView("library");
      pushUrl("/?view=library");
    } else {
      setView("browse");
      pushUrl("/");
    }
  }, []);

  const hideBook = useCallback(async (id: string) => {
    const title =
      books.find((item) => item.id === id)?.title ??
      hiddenBooks.find((item) => item.id === id)?.title ??
      (book?.work.id === id ? book.work.title : "this book");
    if (!window.confirm(
      `Delete “${title}”?\n\n` +
      "The book will be deleted from your library and Browse. " +
      "You can restore it later from My books.",
    )) return;
    try {
      await api.hideBook(id);
      setBooks((previous) => previous.filter((item) => item.id !== id));
      setLibraryIds((previous) => {
        const next = new Set(previous);
        next.delete(id);
        return next;
      });
      void loadHidden();
      if (bookId === id) goBack();
    } catch (err) {
      setError(messageOf(err));
    }
  }, [books, hiddenBooks, book, bookId, goBack, loadHidden]);

  const restoreBook = useCallback(async (id: string) => {
    try {
      await api.unhideBook(id);
      setHiddenBooks((previous) => previous.filter((item) => item.id !== id));
      await loadBooks();
    } catch (err) {
      setError(messageOf(err));
    }
  }, [loadBooks]);

  const playing =
    playbackBook?.chapters.find((chapter) => chapter.id === playingId) ?? null;
  const playingBookId = playing ? playbackBook?.work.id ?? null : null;
  const libraryBooks = books.filter((item) => libraryIds.has(item.id));
  const heroHue = hueFor(book?.work.title ?? playing?.title ?? "Open Audio Book");
  const coverUrl = playbackBook?.work.cover_url
    ? mediaUrl(playbackBook.work.cover_url)
    : null;

  useMediaSession({
    book: playbackBook,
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

  return (
    <div className="flex h-[100dvh] flex-col overflow-hidden bg-ink-950">
      <Header health={health} view={view} onHome={goHome} onLibrary={goLibrary} />

      <div className="flex min-h-0 flex-1">
        <Sidebar
          view={view}
          activeId={view === "book" ? bookId : null}
          libraryBooks={libraryBooks}
          uploadOpen={uploadOpen}
          onUploadOpenChange={setUploadOpen}
          onHome={goHome}
          onLibrary={goLibrary}
          onOpen={(id) => void openBook(id)}
          onUploaded={(id) => void onUploaded(id)}
        />

        <main
          className="hero-tint min-h-0 flex-1 overflow-y-auto transition-[background] duration-700"
          style={{ "--hero-hue": heroHue } as React.CSSProperties}
        >
          <div className={`mx-auto w-full max-w-[1400px] px-4 pt-2 sm:px-6 lg:px-8 ${playingId ? "pb-40" : "pb-10"}`}>
            {error && (
              <div className="sticky top-0 z-20 mb-4 flex items-center justify-between gap-3 rounded-lg border border-rose-400/40 bg-rose-950/90 px-4 py-2 text-sm text-rose-300 backdrop-blur">
                <span>{error}</span>
                <button
                  type="button"
                  aria-label="Dismiss"
                  onClick={() => setError("")}
                  className="rounded-full p-1 hover:bg-rose-400/10"
                >
                  <X className="h-4 w-4" aria-hidden />
                </button>
              </div>
            )}
            {notice && (
              <div className="sticky top-0 z-20 mb-4 flex items-center justify-between gap-3 rounded-lg border border-mint-400/40 bg-ink-900/95 px-4 py-2 text-sm text-mint-300 backdrop-blur">
                <span>{notice}</span>
                <button
                  type="button"
                  aria-label="Dismiss"
                  onClick={() => setNotice("")}
                  className="rounded-full p-1 hover:bg-mint-400/10"
                >
                  <X className="h-4 w-4" aria-hidden />
                </button>
              </div>
            )}

            {view === "library" ? (
              <LibraryView
                books={libraryBooks}
                hiddenBooks={hiddenBooks}
                loading={booksLoading}
                playingBookId={playingBookId}
                onOpen={(id) => void openBook(id)}
                onPlay={(id) => void toggleBookPlayback(id)}
                onRemove={(id) => void removeFromLibrary(id)}
                onHide={(id) => void hideBook(id)}
                onRestore={(id) => void restoreBook(id)}
                onBrowse={goHome}
              />
            ) : view === "book" && book ? (
              <BookDetail
                book={book}
                playingId={playingId}
                chapterStates={chapterStates}
                progress={bookProgress}
                inLibrary={libraryIds.has(book.work.id)}
                onToggleLibrary={() => void toggleLibrary()}
                onDeleteBook={() => void hideBook(book.work.id)}
                onBack={goBack}
                onPlay={(id) => void playChapter(id, book)}
                onGenerate={() => void generateAll()}
                onRerender={(chapterId) => void rerenderChapter(chapterId)}
                generating={generating}
                bookmarks={bookmarks}
                onBookmarkCurrent={bookmarkCurrent}
                onOpenBookmark={openBookmark}
                onDeleteBookmark={deleteBookmark}
              />
            ) : (
              <BrowseView
                books={books}
                loading={booksLoading}
                libraryIds={libraryIds}
                playingBookId={playingBookId}
                onOpen={(id) => void openBook(id)}
                onPlay={(id) => void toggleBookPlayback(id)}
                onHide={(id) => void hideBook(id)}
                onUploaded={(id) => void onUploaded(id)}
                onImported={() => {
                  void loadBooks();
                  void loadLibrary();
                }}
              />
            )}
          </div>
        </main>
      </div>

      <PlayerBar
        playing={playing}
        visible={playingId !== null}
        coverUrl={coverUrl}
        nowState={nowState}
        progressPct={progressPct}
        audioRef={audioRef}
        onTimeUpdate={onTimeUpdate}
        onEnded={onEnded}
        onSeeked={onSeeked}
        onPause={() => savePosition()}
        onNext={nextChapter}
        onPrev={prevChapter}
        rate={rate}
        onRateChange={setRate}
        sleepUntil={sleepUntil}
        onSleepChange={setSleepUntil}
        onBookmark={bookmarkCurrent}
      />
    </div>
  );
}
