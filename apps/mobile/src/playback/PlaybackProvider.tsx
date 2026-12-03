import AsyncStorage from "@react-native-async-storage/async-storage";
import { requestNotificationPermissionsAsync } from "expo-audio";
import { useEffect, useRef, type ReactNode } from "react";
import { Platform } from "react-native";

import { api, getAccessToken } from "@/api/client";
import { audioPlayer, ensurePlayer, saveLocalPosition } from "@/playback/player";
import { usePlayback } from "@/playback/store";

/**
 * Bridges expo-audio's status stream into the Zustand store: transport state, progress,
 * cross-device position sync, sleep timer and automatic chapter advance.
 */
export function PlaybackProvider({ children }: { children: ReactNode }) {
  const lastSavedRef = useRef(0);
  const lastLocalRef = useRef(0);
  const lastEndedRef = useRef<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    let unsubscribe: (() => void) | null = null;

    void (async () => {
      try {
        const audio = await ensurePlayer();
        if (cancelled) return;

        if (Platform.OS === "android") {
          void requestNotificationPermissionsAsync().catch(() => {});
        }

        const stored = Number((await AsyncStorage.getItem("aab:rate")) || "");
        if (cancelled) return;
        if ([1, 1.25, 1.5, 1.75, 2].includes(stored)) {
          await usePlayback.getState().setRate(stored);
        }

        const subscription = audio.addListener("playbackStatusUpdate", (status) => {
          const store = usePlayback.getState();
          const { chapterId } = store;
          if (!chapterId) return;

          if (lastEndedRef.current && lastEndedRef.current !== chapterId) {
            lastEndedRef.current = null;
          }

          const positionMs = Math.round((status.currentTime || 0) * 1000);
          const durationMs = Math.round((status.duration || 0) * 1000);
          usePlayback.setState({
            positionMs,
            durationMs: durationMs || store.durationMs,
          });

          if (positionMs - lastLocalRef.current > 5000) {
            lastLocalRef.current = positionMs;
            void saveLocalPosition(chapterId, positionMs);
          }

          if (
            getAccessToken() &&
            durationMs > 0 &&
            Math.abs(positionMs - lastSavedRef.current) > 8000
          ) {
            lastSavedRef.current = positionMs;
            void api
              .saveProgress(chapterId, { position_ms: positionMs, duration_ms: durationMs })
              .catch(() => {});
          }

          if (status.didJustFinish) {
            if (lastEndedRef.current === chapterId) return;
            lastEndedRef.current = chapterId;
            const book = store.book;
            const index =
              book?.chapters.findIndex((chapter) => chapter.id === chapterId) ?? -1;
            if (book && index >= 0 && index + 1 < book.chapters.length) {
              void store.next();
            } else {
              usePlayback.setState({ status: "paused" });
            }
            return;
          }

          if (status.playing) {
            if (store.status !== "playing") usePlayback.setState({ status: "playing" });
          } else if (store.status === "playing" && status.isLoaded) {
            usePlayback.setState({ status: "paused" });
          }
        });

        unsubscribe = () => subscription.remove();
      } catch {
        // The player is created lazily on first play if this fails.
      }
    })();

    const sleepTimer = setInterval(() => {
      const { sleepUntil } = usePlayback.getState();
      if (sleepUntil != null && Date.now() >= sleepUntil) {
        usePlayback.setState({ sleepUntil: null });
        audioPlayer()?.pause();
        usePlayback.setState({ status: "paused" });
      }
    }, 5000);

    return () => {
      cancelled = true;
      unsubscribe?.();
      clearInterval(sleepTimer);
    };
  }, []);

  return <>{children}</>;
}
