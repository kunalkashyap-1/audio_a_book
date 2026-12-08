"use client";

/**
 * Live activity stream (Server-Sent Events over `fetch`).
 *
 * `EventSource` cannot send an Authorization header, so the stream is read from a
 * normal fetch response and parsed here. Reconnects with backoff; the caller receives
 * one callback per job change, which is enough to refresh the affected views.
 */
import { getAccessToken, getAdminToken } from "./api";

export type LiveEvent = {
  id: string;
  kind: string;
  state: string;
  progress: number;
  total: number;
  target_type: string;
  target_id: string;
  updated_at: string;
  error?: string | null;
};

const ENDPOINT = "/api/v1/events";

function authHeaders(): Record<string, string> {
  const token = getAccessToken();
  if (token) return { Authorization: `Bearer ${token}` };
  const admin = getAdminToken();
  return admin ? { "x-admin-token": admin } : {};
}

export function subscribeEvents(onEvent: (event: LiveEvent) => void): () => void {
  const controller = new AbortController();
  let retryMs = 3000;

  const run = async () => {
    while (!controller.signal.aborted) {
      try {
        const response = await fetch(ENDPOINT, {
          headers: { Accept: "text/event-stream", ...authHeaders() },
          credentials: "include",
          signal: controller.signal,
        });
        if (!response.ok || !response.body) {
          throw new Error(`events: ${response.status}`);
        }
        retryMs = 3000;
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";
        for (;;) {
          const { value, done } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          let boundary = buffer.indexOf("\n\n");
          while (boundary >= 0) {
            const frame = buffer.slice(0, boundary);
            buffer = buffer.slice(boundary + 2);
            const data = frame
              .split("\n")
              .filter((line) => line.startsWith("data:"))
              .map((line) => line.slice(5).trim())
              .join("\n");
            if (data) {
              try {
                onEvent(JSON.parse(data) as LiveEvent);
              } catch {
                // Ignore a malformed frame; the next one is independent.
              }
            }
            boundary = buffer.indexOf("\n\n");
          }
        }
      } catch {
        if (controller.signal.aborted) return;
      }
      if (controller.signal.aborted) return;
      await new Promise((resolve) => setTimeout(resolve, retryMs));
      retryMs = Math.min(retryMs * 2, 30_000);
    }
  };

  void run();
  return () => controller.abort();
}
