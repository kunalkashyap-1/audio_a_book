import type { ChapterState } from "@aab/contracts";

/** Compact status label for a chapter row, matching the zero-build player. */
export function chapterLabel(chapter: ChapterState): string {
  switch (chapter.status) {
    case "ready":
      return "ready";
    case "rendering":
      return chapter.total ? `${chapter.progress}/${chapter.total}` : "rendering";
    case "ready_with_gaps":
      return "ready (gaps)";
    case "processing":
      return "processing…";
    case "empty":
      return "empty";
    case "not_started":
      return "not started";
    default:
      return chapter.status;
  }
}

export function shortDate(value: string | null | undefined): string {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "" : date.toLocaleDateString();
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
