"use client";

/**
 * Spotify-style fixed bottom player. Now-playing on the left, transport + seek in the
 * center, extras on the right. The hidden <audio> element is driven imperatively;
 * progress/seek are mirrored into React state for a smooth scrub bar.
 *
 * Responsive: on small screens the bar wraps — now-playing + extras on the first row,
 * transport + seek full-width below — and respects the device safe-area inset.
 */
import { useEffect, useRef, useState } from "react";
import { Bookmark, Pause, Play, SkipBack, SkipForward, Volume1, Volume2, VolumeX } from "lucide-react";

import type { ChapterState } from "@aab/contracts";
import { CoverTile } from "./CoverTile";

const RATES = [0.5, 0.75, 1, 1.25, 1.5, 1.75, 2] as const;
const SLEEP_PRESETS_MIN = [30, 45, 60, 90, 120];

type Props = {
  playing: ChapterState | null;
  /** The footer is the playback surface: hide it until something is loaded. */
  visible?: boolean;
  nowState: string;
  progressPct: number;
  audioRef: React.RefObject<HTMLAudioElement | null>;
  onTimeUpdate: () => void;
  onEnded: () => void;
  onSeeked?: () => void;
  onPause?: () => void;
  onNext?: () => void;
  onPrev?: () => void;
  rate: number;
  onRateChange: (rate: number) => void;
  sleepUntil: number | null;
  onSleepChange: (until: number | null) => void;
  onBookmark: () => void;
  coverUrl?: string | null;
};

function sleepMinutesLeft(until: number): number {
  return Math.max(0, Math.ceil((until - Date.now()) / 60000));
}

function fmt(seconds: number): string {
  if (!isFinite(seconds) || seconds < 0) return "0:00";
  const s = Math.floor(seconds % 60);
  const m = Math.floor(seconds / 60) % 60;
  const h = Math.floor(seconds / 3600);
  const mm = h > 0 ? String(m).padStart(2, "0") : String(m);
  return `${h > 0 ? `${h}:` : ""}${mm}:${String(s).padStart(2, "0")}`;
}

export function PlayerBar({
  playing,
  visible = true,
  nowState,
  progressPct,
  audioRef,
  onTimeUpdate,
  onEnded,
  onSeeked,
  onPause,
  onNext,
  onPrev,
  rate,
  onRateChange,
  sleepUntil,
  onSleepChange,
  onBookmark,
  coverUrl,
}: Props) {
  const [isPlaying, setIsPlaying] = useState(false);
  const [current, setCurrent] = useState(0);
  const [duration, setDuration] = useState(0);
  const [volume, setVolume] = useState(1);
  const [remainingMinutes, setRemainingMinutes] = useState<number | null>(() =>
    sleepUntil ? sleepMinutesLeft(sleepUntil) : null,
  );
  const lastVolumeRef = useRef(1);

  const title = playing ? playing.title || `Chapter ${playing.ordinal + 1}` : "Nothing playing";
  const subtitle = playing ? `Chapter ${playing.ordinal + 1}` : "";

  // Mirror <audio> events. Re-attach when the chapter changes.
  useEffect(() => {
    const el = audioRef.current;
    if (!el) return;
    const onPlay = () => setIsPlaying(true);
    const onPause = () => setIsPlaying(false);
    const onTime = () => { setCurrent(el.currentTime || 0); setDuration(el.duration || 0); };
    const onMeta = () => setDuration(el.duration || 0);
    const onVol = () => setVolume(el.volume);
    el.addEventListener("play", onPlay);
    el.addEventListener("pause", onPause);
    el.addEventListener("timeupdate", onTime);
    el.addEventListener("loadedmetadata", onMeta);
    el.addEventListener("durationchange", onMeta);
    el.addEventListener("volumechange", onVol);
    el.addEventListener("ended", onPause);
    return () => {
      el.removeEventListener("play", onPlay);
      el.removeEventListener("pause", onPause);
      el.removeEventListener("timeupdate", onTime);
      el.removeEventListener("loadedmetadata", onMeta);
      el.removeEventListener("durationchange", onMeta);
      el.removeEventListener("volumechange", onVol);
      el.removeEventListener("ended", onPause);
    };
  }, [audioRef, playing?.id]);

  // sleep timer countdown
  useEffect(() => {
    const sync = () => setRemainingMinutes(sleepUntil == null ? null : sleepMinutesLeft(sleepUntil));
    sync();
    const timer = setInterval(sync, 15000);
    return () => clearInterval(timer);
  }, [sleepUntil]);

  const minutesLeft = remainingMinutes ?? 0;

  const togglePlay = () => {
    const el = audioRef.current;
    if (!el) return;
    if (el.paused) void el.play().catch(() => {});
    else el.pause();
  };

  const seek = (t: number) => {
    const el = audioRef.current;
    if (!el || !isFinite(el.duration)) return;
    el.currentTime = Math.max(0, Math.min(t, el.duration));
    setCurrent(el.currentTime);
  };

  const changeVolume = (v: number) => {
    const el = audioRef.current;
    setVolume(v);
    if (el) el.volume = v;
    if (v > 0) lastVolumeRef.current = v;
  };

  const toggleMute = () => {
    const el = audioRef.current;
    if (!el) return;
    if (el.volume > 0) {
      lastVolumeRef.current = el.volume;
      el.volume = 0;
    } else {
      el.volume = lastVolumeRef.current || 0.8;
    }
  };

  const handleSleepChange = (value: string) => {
    const minutes = Number(value);
    onSleepChange(minutes > 0 ? Date.now() + minutes * 60000 : null);
  };

  const pct = Math.min(100, Math.max(0, progressPct));

  const VolumeIcon = volume === 0 ? VolumeX : volume < 0.5 ? Volume1 : Volume2;

  return (
    <>
      {/* src is set imperatively by the player so seeking and re-play are reliable. */}
      <audio
        ref={audioRef}
        className="hidden"
        preload="metadata"
        aria-label="Chapter audio"
        onTimeUpdate={onTimeUpdate}
        onEnded={onEnded}
        onSeeked={onSeeked}
        onPause={onPause}
      />

      {visible && (
      <footer className="safe-bottom fixed inset-x-0 bottom-0 z-40 border-t border-ink-800 bg-ink-900/95 px-3 pb-2 pt-2 backdrop-blur sm:flex sm:h-20 sm:items-center sm:gap-4 sm:px-4 sm:pb-0 sm:pt-0">
        {/* left: now playing */}
        <div className="order-1 flex min-w-0 flex-1 basis-44 items-center gap-3">
          <CoverTile seed={title} src={coverUrl} size={44} />
          <div className="min-w-0">
            <div className="truncate text-sm font-semibold text-mist-100">{title}</div>
            <div className="truncate text-xs text-mist-400">{subtitle}</div>
            <div role="status" aria-live="polite" className="truncate text-[11px] text-mint-400">
              {nowState}
            </div>
          </div>
          <button
            type="button"
            aria-label="Add bookmark at current position"
            title="Add bookmark"
            className="shrink-0 rounded-full p-1.5 text-mist-400 transition-colors hover:text-mint-400 disabled:opacity-40"
            onClick={onBookmark}
            disabled={!playing}
          >
            <Bookmark className="h-4 w-4" aria-hidden />
          </button>
        </div>

        {/* right: extras — sits beside now-playing on mobile, far right on desktop */}
        <div className="order-2 ml-auto flex items-center gap-1 text-xs text-mist-400 sm:order-none sm:flex-1 sm:justify-end sm:gap-3">
          {/* A <select> wrapped in a <label> focuses but does not open its popup
              on a mouse click in some browsers; keep the text in a plain span. */}
          <span className="flex items-center gap-1" title="Playback speed">
            <span className="hidden lg:inline">Speed</span>
            <select
              className="rounded-md border border-ink-700 bg-ink-800 px-2 py-1 text-xs text-mist-200"
              aria-label="Playback speed"
              value={String(rate)}
              onChange={(e) => onRateChange(Number(e.target.value))}
            >
              {RATES.map((r) => <option key={r} value={r}>{r}×</option>)}
            </select>
          </span>
          <span className="flex items-center gap-1" title="Sleep timer">
            <span className="hidden lg:inline">Sleep</span>
            <select
              className="rounded-md border border-ink-700 bg-ink-800 px-2 py-1 text-xs text-mist-200"
              aria-label="Sleep timer"
              value={sleepUntil == null ? "0" : String(minutesLeft)}
              onChange={(e) => handleSleepChange(e.target.value)}
            >
              <option value="0">off</option>
              {sleepUntil != null && minutesLeft > 0 && !SLEEP_PRESETS_MIN.includes(minutesLeft) && (
                <option value={minutesLeft}>{minutesLeft}m left</option>
              )}
              {SLEEP_PRESETS_MIN.map((m) => <option key={m} value={m}>{m}m</option>)}
            </select>
          </span>
          <button
            type="button"
            aria-label={volume === 0 ? "Unmute" : "Mute"}
            title={volume === 0 ? "Unmute" : "Mute"}
            className="rounded-full p-1.5 transition-colors hover:text-mist-100"
            onClick={toggleMute}
          >
            <VolumeIcon className="h-4 w-4" aria-hidden />
          </button>
          <input
            type="range"
            className="seek w-14 sm:w-20"
            min={0}
            max={1}
            step={0.01}
            value={volume}
            onChange={(e) => changeVolume(Number(e.target.value))}
            aria-label="Volume"
          />
        </div>

        {/* center: transport + seek — full-width second row on mobile */}
        <div className="order-3 flex w-full basis-full flex-col items-center gap-1 sm:order-none sm:w-auto sm:basis-auto sm:max-w-xl sm:flex-1">
          <div className="flex items-center gap-5 sm:gap-6">
            <button
              type="button"
              aria-label="Previous chapter"
              className="text-lg text-mist-300 transition-transform hover:scale-110 hover:text-white disabled:opacity-40"
              onClick={onPrev}
              disabled={!onPrev || !playing}
            >
              <SkipBack className="h-5 w-5 fill-current" aria-hidden />
            </button>
            <button
              type="button"
              aria-label={isPlaying ? "Pause" : "Play"}
              className="grid h-10 w-10 place-items-center rounded-full bg-white text-lg text-ink-950 transition-transform hover:scale-110 disabled:opacity-50"
              onClick={togglePlay}
              disabled={!playing}
            >
              {isPlaying
                ? <Pause className="h-5 w-5 fill-current" aria-hidden />
                : <Play className="ml-0.5 h-5 w-5 fill-current" aria-hidden />}
            </button>
            <button
              type="button"
              aria-label="Next chapter"
              className="text-lg text-mist-300 transition-transform hover:scale-110 hover:text-white disabled:opacity-40"
              onClick={onNext ?? onEnded}
              disabled={!playing}
            >
              <SkipForward className="h-5 w-5 fill-current" aria-hidden />
            </button>
          </div>
          <div className="flex w-full items-center gap-2 text-[11px] tabular-nums text-mist-400">
            <span className="w-9 text-right sm:w-10">{fmt(current)}</span>
            <input
              type="range"
              className="seek"
              min={0}
              max={duration || 0}
              step={0.1}
              value={Math.min(current, duration || 0)}
              onChange={(e) => seek(Number(e.target.value))}
              aria-label="Seek"
            />
            <span className="w-9 sm:w-10">{fmt(duration)}</span>
          </div>
          {/* fallback progress for accessibility when no duration yet */}
          <div className="sr-only" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(pct)} />
        </div>
      </footer>
      )}
    </>
  );
}
