import AsyncStorage from "@react-native-async-storage/async-storage";
import * as FileSystem from "expo-file-system/legacy";
import type { ChapterManifest } from "@aab/contracts";

import { mediaUrl } from "@/api/client";

/**
 * Chapter downloads: the master audio file plus the manifest, so a downloaded chapter is
 * playable with no network at all. Files live in the app's documents directory and are
 * tracked in AsyncStorage.
 */

const DIR = `${FileSystem.documentDirectory ?? ""}aab-audio/`;

async function ensureDir(): Promise<void> {
  const info = await FileSystem.getInfoAsync(DIR);
  if (!info.exists) {
    await FileSystem.makeDirectoryAsync(DIR, { intermediates: true });
  }
}

function fileFor(chapterId: string): string {
  return `${DIR}${chapterId}.audio`;
}

export async function downloadChapter(
  chapterId: string,
  manifest: ChapterManifest,
): Promise<string> {
  if (!manifest.master_url) throw new Error("Chapter has no audio file.");
  await ensureDir();
  const target = fileFor(chapterId);
  await FileSystem.downloadAsync(mediaUrl(manifest.master_url), target);
  await AsyncStorage.multiSet([
    [`dl:${chapterId}`, target],
    [`manifest:${chapterId}`, JSON.stringify(manifest)],
  ]);
  return target;
}

export async function downloadedUri(chapterId: string): Promise<string | null> {
  const stored = await AsyncStorage.getItem(`dl:${chapterId}`);
  if (!stored) return null;
  const info = await FileSystem.getInfoAsync(stored);
  if (info.exists) return stored;
  await removeDownload(chapterId);
  return null;
}

export async function cachedManifest(chapterId: string): Promise<ChapterManifest | null> {
  const stored = await AsyncStorage.getItem(`manifest:${chapterId}`);
  if (!stored) return null;
  try {
    return JSON.parse(stored) as ChapterManifest;
  } catch {
    return null;
  }
}

export async function downloadedChapterIds(): Promise<string[]> {
  const keys = await AsyncStorage.getAllKeys();
  return keys.filter((key) => key.startsWith("dl:")).map((key) => key.slice(3));
}

export async function removeDownload(chapterId: string): Promise<void> {
  const stored = await AsyncStorage.getItem(`dl:${chapterId}`);
  if (stored) {
    await FileSystem.deleteAsync(stored, { idempotent: true });
  }
  await AsyncStorage.multiRemove([`dl:${chapterId}`, `manifest:${chapterId}`]);
}

export async function removeAllDownloads(): Promise<void> {
  const ids = await downloadedChapterIds();
  await Promise.all(ids.map(removeDownload));
  await FileSystem.deleteAsync(DIR, { idempotent: true });
}
