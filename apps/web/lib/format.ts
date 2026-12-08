import type { ChapterState } from "@aab/contracts";

/** Friendly status label for a chapter row. */
export function chapterLabel(chapter: ChapterState): string {
  switch (chapter.status) {
    case "ready":
      return "Ready";
    case "rendering":
      return chapter.total ? `Preparing ${chapter.progress}/${chapter.total}` : "Preparing audio…";
    case "ready_with_gaps":
      return "Ready · some parts missing";
    case "processing":
      return "Reading the book…";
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

export function shortDate(value: string | null | undefined): string {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "" : date.toLocaleDateString();
}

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

/** Compact "m:ss" clock label used by bookmark rows and the sleep timer. */
export function formatMs(ms: number): string {
  const total = Math.max(0, Math.round(ms / 1000));
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
}

/** Rough narration pace used to estimate listening time before audio exists. */
export const WORDS_PER_MINUTE = 155;

export function estimateMinutes(words: number): number {
  return Math.max(1, Math.round(words / WORDS_PER_MINUTE));
}

/** "7h 42m" / "42m" — the summary line on catalogue cards. */
export function formatLongDuration(minutes: number): string {
  if (!Number.isFinite(minutes) || minutes <= 0) return "—";
  const hours = Math.floor(minutes / 60);
  const rest = Math.round(minutes % 60);
  if (hours <= 0) return `${rest}m`;
  return rest > 0 ? `${hours}h ${rest}m` : `${hours}h`;
}

/** "12.4k words" / "980 words" */
export function formatWords(words: number): string {
  if (!words) return "—";
  if (words >= 10000) return `${Math.round(words / 1000)}k words`;
  if (words >= 1000) return `${(words / 1000).toFixed(1)}k words`;
  return `${words} words`;
}

export function humanRights(value: string | null | undefined): string {
  if (!value) return "";
  switch (value) {
    case "public_domain_us":
      return "Public domain (US)";
    case "public_domain_global":
      return "Public domain";
    case "user_owned":
      return "Owned copy";
    case "licensed":
      return "Licensed";
    case "user_upload_private":
      return "Private upload";
    default:
      return value.replaceAll("_", " ");
  }
}
