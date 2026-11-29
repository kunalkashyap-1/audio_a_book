"use client";

/**
 * Wires the playing chapter into the browser/OS media session (lock screen,
 * hardware media keys, notification controls). No-op where unsupported.
 */
import { useEffect, useRef, useState } from "react";
import type { BookDetail, ChapterState } from "@aab/contracts";

type Options = {
  book: BookDetail | null;
  playing: ChapterState | null;
  audioRef: React.RefObject<HTMLAudioElement | null>;
  onNext: () => void;
  onPrev: () => void;
};

function supportsMediaSession(): boolean {
  return (
    typeof navigator !== "undefined" &&
    "mediaSession" in navigator &&
    typeof navigator.mediaSession.setActionHandler === "function"
  );
}

export function useMediaSession({ book, playing, audioRef, onNext, onPrev }: Options): void {
  const handlers = useRef({ onNext, onPrev });
  handlers.current = { onNext, onPrev };
  const [isPlaying, setIsPlaying] = useState(false);

  // Track play/pause off the <audio> element itself (it is driven imperatively).
  useEffect(() => {
    const el = audioRef.current;
    if (!el) return;
    const onPlay = () => setIsPlaying(true);
    const onPause = () => setIsPlaying(false);
    el.addEventListener("play", onPlay);
    el.addEventListener("pause", onPause);
    setIsPlaying(!el.paused);
    return () => {
      el.removeEventListener("play", onPlay);
      el.removeEventListener("pause", onPause);
    };
  }, [audioRef, playing?.id]);

  const title = playing ? playing.title || `Chapter ${playing.ordinal + 1}` : "";
  const artist = book?.work.title ?? "";

  // Metadata + action handlers — rebind when the chapter or book changes.
  useEffect(() => {
    if (!supportsMediaSession() || !playing) return;
    const session = navigator.mediaSession;

    session.metadata = new MediaMetadata({
      title,
      artist,
      album: "Open Audio Book",
    });

    session.setActionHandler("play", () => void audioRef.current?.play().catch(() => {}));
    session.setActionHandler("pause", () => audioRef.current?.pause());
    session.setActionHandler("previoustrack", () => handlers.current.onPrev());
    session.setActionHandler("nexttrack", () => handlers.current.onNext());
    session.setActionHandler("seekbackward", (details) => {
      const el = audioRef.current;
      if (el) el.currentTime = Math.max(0, el.currentTime - (details.seekOffset ?? 10));
    });
    session.setActionHandler("seekforward", (details) => {
      const el = audioRef.current;
      if (el && isFinite(el.duration)) {
        el.currentTime = Math.min(el.duration, el.currentTime + (details.seekOffset ?? 10));
      }
    });
    session.setActionHandler("seekto", (details) => {
      const el = audioRef.current;
      if (el && typeof details.seekTime === "number" && isFinite(el.duration)) {
        el.currentTime = Math.max(0, Math.min(details.seekTime, el.duration));
      }
    });

    return () => {
      session.metadata = null;
      for (const action of [
        "play", "pause", "previoustrack", "nexttrack",
        "seekbackward", "seekforward", "seekto",
      ] as const) {
        try { session.setActionHandler(action, null); } catch { /* unsupported action */ }
      }
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [playing?.id, book?.work.id]);

  // Playback state.
  useEffect(() => {
    if (!supportsMediaSession()) return;
    navigator.mediaSession.playbackState = isPlaying ? "playing" : "paused";
  }, [isPlaying]);

  // Position state for lock-screen progress.
  useEffect(() => {
    if (!supportsMediaSession() || !playing) return;
    const el = audioRef.current;
    if (!el) return;
    const update = () => {
      if (!isFinite(el.duration) || el.duration <= 0) return;
      try {
        navigator.mediaSession.setPositionState({
          duration: el.duration,
          playbackRate: el.playbackRate || 1,
          position: Math.min(el.currentTime, el.duration),
        });
      } catch {
        // setPositionState throws if position > duration mid-seek; skip that tick.
      }
    };
    el.addEventListener("timeupdate", update);
    el.addEventListener("durationchange", update);
    update();
    return () => {
      el.removeEventListener("timeupdate", update);
      el.removeEventListener("durationchange", update);
    };
  }, [playing?.id, audioRef]);
}
