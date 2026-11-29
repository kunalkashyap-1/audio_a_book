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
