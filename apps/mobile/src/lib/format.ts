import type { ChapterState } from "@aab/contracts";

export function formatMs(ms: number): string {
  const total = Math.max(0, Math.round(ms / 1000));
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
}

export const WORDS_PER_MINUTE = 155;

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

export function languageLabel(code: string | null | undefined): string {
  if (!code) return "";
  try {
    return new Intl.DisplayNames(["en"], { type: "language" }).of(code) ?? code.toUpperCase();
  } catch {
    return code.toUpperCase();
  }
}
