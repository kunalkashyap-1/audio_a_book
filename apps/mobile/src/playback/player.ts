import AsyncStorage from "@react-native-async-storage/async-storage";
import { createAudioPlayer, setAudioModeAsync, type AudioPlayer } from "expo-audio";
import type { BookDetail, ChapterManifest, RenderPending } from "@aab/contracts";

import { api, mediaUrl } from "@/api/client";
import { cachedManifest, downloadedUri } from "@/lib/downloads";

/**
 * Playback primitives built on expo-audio.
 *
 * Expo Audio is an Expo module (New Architecture native), which matters here: the project
 * runs on SDK 58 / RN 0.88, where the legacy architecture and react-native-track-player v4
 * are no longer supported. Background playback and lock-screen controls come from the
 * `expo-audio` config plugin plus `setAudioModeAsync` / `setActiveForLockScreen`.
 *
 * The player itself is a process-wide singleton so navigation never interrupts audio.
 */

let player: AudioPlayer | null = null;
let setup: Promise<AudioPlayer> | null = null;

export function audioPlayer(): AudioPlayer | null {
  return player;
}

export function ensurePlayer(): Promise<AudioPlayer> {
  if (player) return Promise.resolve(player);
  if (!setup) {
    setup = (async () => {
      await setAudioModeAsync({
        playsInSilentMode: true,
        shouldPlayInBackground: true,
        interruptionMode: "doNotMix",
        allowsRecording: false,
      });
      player = createAudioPlayer(null, {
        updateInterval: 1000,
        keepAudioSessionActive: true,
        preferredForwardBufferDuration: 20,
      });
      return player;
    })().catch((error) => {
      setup = null;
      throw error;
    });
  }
  return setup;
}

const delay = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

/** Poll a rendering chapter until its master file exists.
 *
 * There is deliberately no wall-clock cap: an edge-class CPU can take hours for a long
 * chapter, and a fixed client timeout only hides a healthy, progressing job. We stop on
 * a manifest or a terminal job failure; a long stall is reported in the stage text.
 */
export async function loadManifest(
  chapterId: string,
  onStage?: (stage: string, progress?: number) => void,
): Promise<ChapterManifest> {
  const first = await api.renderStatus(chapterId);
  if (first.status === 200) return first.data as ChapterManifest;

  const pending = first.data as RenderPending;
  await api.render(chapterId);
  onStage?.(pending.status || "queued", pending.total ? 0 : undefined);

  let lastProgress = -1;
  let lastStatus = "";
  let lastChangeAt = Date.now();
  for (;;) {
    await delay(1500);
    let response: { status: number; data: ChapterManifest | RenderPending };
    try {
      response = await api.renderStatus(chapterId);
    } catch {
      // A network blip must not abandon a healthy render.
      continue;
    }
    if (response.status === 200) return response.data as ChapterManifest;
    const info = response.data as RenderPending;
    // A terminal failure will never produce a manifest; surface the worker's message.
    if (info.status === "failed" || info.status === "dead"
        || info.status === "cancelled") {
      throw new Error(info.job_error
        ? `Rendering failed: ${info.job_error}`
        : "Rendering failed. Try again from the book page.");
    }
    if (info.progress !== lastProgress || info.status !== lastStatus) {
      lastProgress = info.progress;
      lastStatus = info.status;
      lastChangeAt = Date.now();
    }
    const idleMin = Math.floor((Date.now() - lastChangeAt) / 60_000);
    const stage = (info.total
      ? `rendering ${info.progress}/${info.total}`
      : info.status || "queued")
      + (idleMin >= 10 ? ` · no change for ${idleMin} min` : "");
    const pct = info.total ? info.progress / info.total : undefined;
    onStage?.(stage, pct);
  }
}

async function localPosition(chapterId: string): Promise<number> {
  try {
    return Number((await AsyncStorage.getItem(`pos:${chapterId}`)) || 0);
  } catch {
    return 0;
  }
}

export async function savedPosition(chapterId: string, signedIn: boolean): Promise<number> {
  if (signedIn) {
    try {
      const progress = await api.progress(chapterId);
      if (progress?.position_ms) return progress.position_ms;
    } catch {
      // Fall through to the device-local position.
    }
  }
  return localPosition(chapterId);
}

export async function saveLocalPosition(chapterId: string, positionMs: number): Promise<void> {
  try {
    await AsyncStorage.setItem(`pos:${chapterId}`, String(Math.round(positionMs)));
  } catch {
    // Storage is best-effort.
  }
}

type StartResult = { manifest: ChapterManifest; resumedMs: number };

/** Load a chapter's master audio and begin playback, restoring the saved position. */
export async function startChapter(
  book: BookDetail,
  chapterId: string,
  options: { rate?: number; signedIn?: boolean; onStage?: (stage: string, pct?: number) => void } = {},
): Promise<StartResult> {
  const audio = await ensurePlayer();
  let manifest: ChapterManifest;
  try {
    manifest = await loadManifest(chapterId, options.onStage);
  } catch (error) {
    const cached = await cachedManifest(chapterId);
    if (!cached) throw error;
    manifest = cached;
    options.onStage?.("offline");
  }
  if (!manifest.master_url) throw new Error("This chapter has no audio file yet.");

  const chapter = book.chapters.find((item) => item.id === chapterId);
  const title = chapter?.title || manifest.chapter_title || "Untitled chapter";
  const resumedMs = await savedPosition(chapterId, Boolean(options.signedIn));

  const local = await downloadedUri(chapterId);
  audio.replace({ uri: local ?? mediaUrl(manifest.master_url), name: title });
  audio.playbackRate = options.rate ?? 1;
  audio.loop = false;
  audio.setActiveForLockScreen(
    true,
    {
      title,
      artist: book.work.author || "Unknown author",
      albumTitle: book.work.title,
      artworkUrl: book.work.cover_url ? mediaUrl(book.work.cover_url) : undefined,
    },
    {
      showSeekForward: true,
      showSeekBackward: true,
      seekForwardIntervalSeconds: 30,
      seekBackwardIntervalSeconds: 15,
      // Chapter skipping is chapter-manifest driven, so the OS buttons stay hidden.
      showNextTrack: false,
      showPreviousTrack: false,
    },
  );

  if (resumedMs > 2000) {
    const seek = () => {
      void audio.seekTo(resumedMs / 1000).catch(() => {});
    };
    const subscription = audio.addListener("playbackStatusUpdate", (status) => {
      if (!status.isLoaded) return;
      seek();
      subscription.remove();
    });
    // If the source is already cached the listener may not fire again.
    setTimeout(() => {
      if (audio.isLoaded) seek();
      subscription.remove();
    }, 1500);
  }

  audio.play();
  return { manifest, resumedMs };
}

export function currentPositionMs(): number {
  return Math.round((player?.currentTime ?? 0) * 1000);
}
