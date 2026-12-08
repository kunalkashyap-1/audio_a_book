import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { AppState } from "react-native";

import { api } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";

/**
 * Foreground polling of the account's activity feed.
 *
 * React Native has no EventSource, so while the app is active we ask the API for job
 * changes since the last cursor and invalidate the affected queries. Everything the
 * worker does for this account (ingest, chapter audio, imports) then appears without
 * the user reopening screens. Backgrounded apps stop polling.
 */
const POLL_MS = 5_000;
const INVALIDATE: string[][] = [
  ["books"], ["book"], ["library"], ["hidden"], ["myBooks"], ["llm"],
];

export function useLiveEvents(): void {
  const queryClient = useQueryClient();
  const { user } = useAuth();
  const cursor = useRef<string | null>(null);

  useEffect(() => {
    if (!user) {
      cursor.current = null;
      return;
    }
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | null = null;

    const schedule = () => {
      if (!cancelled) timer = setTimeout(() => void tick(), POLL_MS);
    };

    const tick = async () => {
      if (cancelled) return;
      if (AppState.currentState !== "active") {
        schedule();
        return;
      }
      try {
        const batch = await api.pollEvents(cursor.current ?? undefined);
        cursor.current = batch.cursor;
        if (batch.events.length) {
          for (const queryKey of INVALIDATE) {
            void queryClient.invalidateQueries({ queryKey });
          }
        }
      } catch {
        // Offline or signed out: keep the last cursor and try again later.
      }
      schedule();
    };

    void tick();
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [queryClient, user]);
}
