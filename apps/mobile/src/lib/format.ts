import type { ChapterState } from "@aab/contracts";

export function formatMs(ms: number): string {
  const total = Math.max(0, Math.round(ms / 1000));
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
}

export const WORDS_PER_MINUTE = 155;

/** "5 minutes" / "3 hours" / "2 days" until an ISO instant, for quota resets. */
export function timeUntil(value: string | null | undefined): string {
  if (!value) return "";
  const ms = new Date(value).getTime() - Date.now();
  if (Number.isNaN(ms)) return "";
  if (ms <= 0) return "now";
  const minutes = Math.ceil(ms / 60_000);
  if (minutes < 60) return `${minutes} minute${minutes === 1 ? "" : "s"}`;
  const hours = Math.ceil(minutes / 60);
  if (hours < 24) return `${hours} hour${hours === 1 ? "" : "s"}`;
  const days = Math.ceil(hours / 24);
  return `${days} day${days === 1 ? "" : "s"}`;
}

export function estimateMinutes(words: number): number {
  return Math.max(1, Math.round(words / WORDS_PER_MINUTE));
}

export function formatLongDuration(minutes: number): string {
  if (!Number.isFinite(minutes) || minutes <= 0) return "—";
  const hours = Math.floor(minutes / 60);
  const rest = Math.round(minutes % 60);
  if (hours <= 0) return `${rest}m`;
  return rest > 0 ? `${hours}h ${rest}m` : `${hours}h`;
}

export function formatWords(words: number): string {
  if (!words) return "—";
  if (words >= 10000) return `${Math.round(words / 1000)}k words`;
  if (words >= 1000) return `${(words / 1000).toFixed(1)}k words`;
  return `${words} words`;
}

export function chapterLabel(chapter: ChapterState): string {
  switch (chapter.status) {
    case "ready":
      return "Ready";
    case "rendering":
      return chapter.total ? `Preparing ${chapter.progress}/${chapter.total}` : "Preparing audio…";
    case "ready_with_gaps":
      return "Ready · some parts missing";
    case "processing":
      return "Reading…";
    case "empty":
      return "No text found";
    case "not_started":
      return "Not started";
    case "failed":
    case "dead":
    case "cancelled":
      return "Couldn’t prepare";
    default:
      return "Preparing…";
  }
}

/** Friendly badge for a whole book, or null when it is ready and needs no badge. */
export function bookStatusLabel(status: string): string | null {
  switch (status) {
    case "ready":
      return null;
    case "failed":
    case "dead":
    case "cancelled":
      return "Couldn’t prepare";
    default:
      return "Preparing…";
  }
}

export function languageLabel(code: string | null | undefined): string {
  if (!code) return "";
  try {
    return new Intl.DisplayNames(["en"], { type: "language" }).of(code) ?? code.toUpperCase();
  } catch {
    return code.toUpperCase();
  }
}
