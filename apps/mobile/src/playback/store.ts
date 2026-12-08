import AsyncStorage from "@react-native-async-storage/async-storage";
import { create } from "zustand";
import type { BookDetail, ChapterManifest, ChapterState } from "@aab/contracts";

import { api, getAccessToken, messageOf } from "@/api/client";
import {
  audioPlayer,
  currentPositionMs,
  startChapter,
} from "@/playback/player";

export type PlaybackStatus = "idle" | "loading" | "playing" | "paused" | "error";

type PlaybackStore = {
  book: BookDetail | null;
  chapterId: string | null;
  manifest: ChapterManifest | null;
  status: PlaybackStatus;
  /** Human-readable rendering stage or error text. */
  message: string;
  error: string;
  positionMs: number;
  durationMs: number;
  rate: number;
  sleepUntil: number | null;
  busy: boolean;

  playChapter: (book: BookDetail, chapterId: string) => Promise<void>;
  playBook: (book: BookDetail) => Promise<void>;
  toggle: () => Promise<void>;
  next: () => Promise<void>;
  previous: () => Promise<void>;
  setRate: (rate: number) => Promise<void>;
  setSleepUntil: (until: number | null) => Promise<void>;
  bookmark: () => Promise<void>;
  clearError: () => void;
};

function firstPlayable(book: BookDetail): ChapterState | undefined {
  return (
    book.chapters.find(
      (chapter) => chapter.status === "ready" || chapter.status === "ready_with_gaps",
    ) ?? book.chapters[0]
  );
}

export const usePlayback = create<PlaybackStore>((set, get) => ({
  book: null,
  chapterId: null,
  manifest: null,
  status: "idle",
  message: "",
  error: "",
  positionMs: 0,
  durationMs: 0,
  rate: 1,
  sleepUntil: null,
  busy: false,

  playChapter: async (book, chapterId) => {
    if (get().busy) return;
    set({
      busy: true,
      book,
      chapterId,
      manifest: null,
      status: "loading",
      message: "",
      error: "",
      positionMs: 0,
      durationMs: 0,
    });
    try {
      const { manifest } = await startChapter(book, chapterId, {
        rate: get().rate,
        signedIn: Boolean(getAccessToken()),
        onStage: (stage, pct) =>
          set({
            message: stage,
            status: "loading",
            durationMs: pct != null ? 0 : get().durationMs,
          }),
      });
      set({
        manifest,
        status: "playing",
        message: manifest.complete ? "" : "Some parts are still being prepared.",
        durationMs: manifest.duration_ms,
      });
    } catch (error) {
      set({ status: "error", error: messageOf(error), message: "" });
    } finally {
      set({ busy: false });
    }
  },

  playBook: async (book) => {
    const chapter = firstPlayable(book);
    if (chapter) await get().playChapter(book, chapter.id);
  },

  toggle: async () => {
    const { status, book, chapterId } = get();
    if (status === "loading") return;
    const player = audioPlayer();
    if (status === "playing") {
      player?.pause();
      set({ status: "paused" });
      return;
    }
    if (book && chapterId) {
      if (status === "paused" || status === "error") {
        if (player) player.play();
        else await get().playChapter(book, chapterId);
        set({ status: "playing" });
        return;
      }
      await get().playChapter(book, chapterId);
      return;
    }
    if (book) await get().playBook(book);
  },

  next: async () => {
    const { book, chapterId } = get();
    if (!book) return;
    const index = book.chapters.findIndex((chapter) => chapter.id === chapterId);
    const target = index >= 0 ? book.chapters[index + 1] : book.chapters[0];
    if (target) await get().playChapter(book, target.id);
  },

  previous: async () => {
    const { book, chapterId } = get();
    if (!book) return;
    const index = book.chapters.findIndex((chapter) => chapter.id === chapterId);
    const target = index > 0 ? book.chapters[index - 1] : undefined;
    if (target) await get().playChapter(book, target.id);
  },

  setRate: async (rate) => {
    set({ rate });
    try {
      await AsyncStorage.setItem("aab:rate", String(rate));
      const player = audioPlayer();
      if (player) player.playbackRate = rate;
    } catch {
      // The player may not be set up yet; the rate is applied on the next track.
    }
  },

  setSleepUntil: async (until) => {
    set({ sleepUntil: until });
  },

  bookmark: async () => {
    const { chapterId, positionMs } = get();
    if (!chapterId) return;
    const position = positionMs || currentPositionMs();
    await api.setBookmark(chapterId, { position_ms: position });
  },

  clearError: () => set({ error: "" }),
}));
