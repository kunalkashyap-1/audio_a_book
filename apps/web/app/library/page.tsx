import { redirect } from "next/navigation";

/**
 * The shelf now lives inside the single player shell so navigating to it never stops
 * playback. This route survives for old bookmarks and links.
 */
export default function LibraryPage() {
  redirect("/?view=library");
}
