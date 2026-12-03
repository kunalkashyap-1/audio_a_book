import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useLocalSearchParams, useRouter } from "expo-router";
import {
  ArrowLeft,
  BookOpen,
  Check,
  Download,
  Headphones,
  ListMusic,
  Plus,
  RefreshCw,
  Trash2,
} from "lucide-react-native";
import {
  ActivityIndicator,
  Alert,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from "react-native";
import { useState } from "react";
import type { ChapterState } from "@aab/contracts";

import { api, mediaUrl, messageOf } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import { Badge } from "@/components/Badge";
import { CoverTile } from "@/components/CoverTile";
import { EmptyState } from "@/components/EmptyState";
import { Screen } from "@/components/Screen";
import {
  downloadChapter,
  downloadedChapterIds,
  removeAllDownloads,
} from "@/lib/downloads";
import { chapterLabel, formatWords, languageLabel } from "@/lib/format";
import { loadManifest } from "@/playback/player";
import { colors, radius, spacing, type } from "@/theme/tokens";

function chapterTone(chapter: ChapterState): "accent" | "gold" | "rose" | "grey" {
  if (chapter.status === "ready") return "accent";
  if (chapter.status === "ready_with_gaps") return "gold";
  if (chapter.status === "failed") return "rose";
  if (chapter.status === "rendering" || chapter.status === "processing") return "gold";
  return "grey";
}

function isPlayable(chapter: ChapterState): boolean {
  return chapter.status === "ready" || chapter.status === "ready_with_gaps";
}

export default function BookDetailScreen() {
  const router = useRouter();
  const queryClient = useQueryClient();
  const { id } = useLocalSearchParams<{ id: string }>();
  const { user } = useAuth();

  const detail = useQuery({
    queryKey: ["book", id],
    queryFn: () => api.book(id as string),
    enabled: Boolean(id),
    refetchInterval: (query) => {
      const status = query.state.data?.work.status;
      return status && status !== "ready" && status !== "failed" ? 3_000 : false;
    },
  });

  const library = useQuery({
    queryKey: ["library"],
    queryFn: api.library,
    enabled: Boolean(user),
  });
  const inLibrary = Boolean(library.data?.items.some((item) => item.id === id));

  const toggleLibrary = useMutation({
    mutationFn: async () => {
      if (!user) throw new Error("sign in first");
      if (inLibrary) await api.libraryRemove(id as string);
      else await api.libraryAdd(id as string);
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["library"] });
    },
  });

  const generate = useMutation({
    mutationFn: () => api.generate(id as string),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["book", id] });
    },
  });

  const hide = useMutation({
    mutationFn: () => api.hideBook(id as string),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["books"] });
      void queryClient.invalidateQueries({ queryKey: ["library"] });
      void queryClient.invalidateQueries({ queryKey: ["hidden"] });
      router.replace("/");
    },
    onError: (err) => Alert.alert("Could not remove book", messageOf(err)),
  });

  const confirmHide = () => {
    if (!user) {
      router.push("/login");
      return;
    }
    const title = detail.data?.work.title ?? "this book";
    Alert.alert(
      "Remove from your home?",
      `“${title}” disappears from Browse and your shelf. It stays available to other listeners, and you can restore it from your Library. Its audio is kept.`,
      [
        { text: "Cancel", style: "cancel" },
        { text: "Remove", style: "destructive", onPress: () => hide.mutate() },
      ],
    );
  };

  const [downloadStage, setDownloadStage] = useState("");
  const downloads = useQuery({
    queryKey: ["downloads"],
    queryFn: downloadedChapterIds,
    enabled: Boolean(user),
  });
  const downloaded = new Set(downloads.data ?? []);

  const downloadBook = useMutation({
    mutationFn: async () => {
      const chapters = (detail.data?.chapters ?? []).filter(isPlayable);
      if (!chapters.length) throw new Error("No rendered chapters to download yet.");
      let done = 0;
      for (const chapter of chapters) {
        setDownloadStage(`Downloading ${done + 1}/${chapters.length}…`);
        const manifest = await loadManifest(chapter.id);
        await downloadChapter(chapter.id, manifest);
        done += 1;
      }
      return done;
    },
    onSuccess: (count) => {
      setDownloadStage(`${count} ${count === 1 ? "chapter" : "chapters"} saved offline`);
      void queryClient.invalidateQueries({ queryKey: ["downloads"] });
    },
    onError: (err) => setDownloadStage(messageOf(err)),
  });

  const clearDownloads = useMutation({
    mutationFn: removeAllDownloads,
    onSuccess: () => {
      setDownloadStage("Downloads removed");
      void queryClient.invalidateQueries({ queryKey: ["downloads"] });
    },
  });

  const openPlayer = async (chapter: ChapterState) => {
    if (!isPlayable(chapter)) {
      try {
        await api.render(chapter.id);
      } catch {
        // The player polls the manifest and will surface the real error.
      }
    }
    router.push({
      pathname: "/player",
      params: { bookId: id as string, chapterId: chapter.id },
    });
  };

  const playFirst = async () => {
    const chapters = detail.data?.chapters ?? [];
    const first = chapters.find(isPlayable) ?? chapters[0];
    if (first) {
      await openPlayer(first);
      return;
    }
    generate.mutate();
  };

  if (detail.isLoading) {
    return (
      <Screen>
        <View style={styles.loading}>
          <ActivityIndicator color={colors.mint400} />
          <Text style={styles.loadingText}>Opening book…</Text>
        </View>
      </Screen>
    );
  }

  if (detail.isError || !detail.data) {
    return (
      <Screen>
        <Pressable onPress={() => router.back()} style={styles.back} accessibilityLabel="Go back">
          <ArrowLeft color={colors.mist300} size={22} />
        </Pressable>
        <EmptyState
          icon={BookOpen}
          title="Book unavailable"
          body={detail.isError ? messageOf(detail.error) : "This book could not be loaded."}
          action="Retry"
          onAction={() => void detail.refetch()}
        />
      </Screen>
    );
  }

  const { work, chapters, cast, needs_attention: needsAttention } = detail.data;
  const cover = work.cover_url ? mediaUrl(work.cover_url) : null;
  const totalChapters = chapters.length;
  const ready = chapters.filter(isPlayable).length;

  return (
    <Screen>
      <ScrollView contentContainerStyle={styles.content} showsVerticalScrollIndicator={false}>
        <View style={styles.topBar}>
          <Pressable
            onPress={() => router.back()}
            style={styles.back}
            accessibilityRole="button"
            accessibilityLabel="Go back"
          >
            <ArrowLeft color={colors.mist300} size={22} />
          </Pressable>
          <Text style={styles.topLabel}>Book</Text>
          <View style={styles.back} />
        </View>

        <View style={styles.hero}>
          <CoverTile seed={work.title} src={cover} size={150} style={styles.cover} />
          <View style={styles.heroText}>
            <Text style={styles.title}>{work.title}</Text>
            <Text style={styles.author}>{work.author || "Unknown author"}</Text>
            <View style={styles.badges}>
              <Badge label={languageLabel(work.language)} />
              {work.series_title ? (
                <Badge label={`${work.series_title} · ${work.series_position ?? "?"}`} />
              ) : null}
              <Badge label={work.status} tone={work.status === "ready" ? "accent" : "gold"} />
            </View>
            <Text style={styles.meta}>
              {totalChapters} {totalChapters === 1 ? "chapter" : "chapters"} ·{" "}
              {formatWords(
                chapters.reduce((sum, chapter) => sum + chapter.word_count, 0),
              )}{" "}
              · {ready} ready
            </Text>
          </View>
        </View>

        {work.description ? <Text style={styles.description}>{work.description}</Text> : null}

        <View style={styles.actions}>
          <Pressable
            onPress={() => void playFirst()}
            style={styles.playButton}
            accessibilityRole="button"
            disabled={generate.isPending}
          >
            {generate.isPending ? (
              <ActivityIndicator color={colors.ink950} />
            ) : (
              <Headphones color={colors.ink950} size={18} />
            )}
            <Text style={styles.playText}>
              {ready > 0 ? "Play" : "Generate audiobook"}
            </Text>
          </Pressable>
          <Pressable
            onPress={() => {
              if (!user) {
                router.push("/login");
                return;
              }
              toggleLibrary.mutate();
            }}
            style={styles.secondaryButton}
            accessibilityRole="button"
            disabled={toggleLibrary.isPending}
          >
            {inLibrary ? (
              <Check color={colors.mint400} size={17} />
            ) : (
              <Plus color={colors.mist100} size={17} />
            )}
            <Text style={styles.secondaryText}>{inLibrary ? "In library" : "Add"}</Text>
          </Pressable>
          <Pressable
            onPress={() => generate.mutate()}
            style={styles.iconButton}
            accessibilityRole="button"
            accessibilityLabel="Generate all chapters"
            disabled={generate.isPending}
          >
            <RefreshCw color={colors.mist300} size={17} />
          </Pressable>
          <Pressable
            onPress={confirmHide}
            style={styles.iconButton}
            accessibilityRole="button"
            accessibilityLabel="Remove this book from your home"
            disabled={hide.isPending}
          >
            <Trash2 color={colors.mist300} size={17} />
          </Pressable>
        </View>

        <View style={styles.downloadRow}>
          <Pressable
            onPress={() => downloadBook.mutate()}
            disabled={downloadBook.isPending || !ready}
            style={[styles.downloadButton, (!ready || downloadBook.isPending) && styles.downloadDisabled]}
            accessibilityRole="button"
            accessibilityLabel="Download rendered chapters for offline listening"
          >
            {downloadBook.isPending ? (
              <ActivityIndicator color={colors.mint300} size="small" />
            ) : (
              <Download color={colors.mint300} size={17} />
            )}
            <Text style={styles.downloadText}>
              {downloaded.size > 0 ? "Refresh offline copies" : "Download for offline"}
            </Text>
          </Pressable>
          {downloaded.size > 0 ? (
            <Pressable
              onPress={() => clearDownloads.mutate()}
              style={styles.trashButton}
              accessibilityRole="button"
              accessibilityLabel="Remove offline downloads"
              disabled={clearDownloads.isPending}
            >
              <Trash2 color={colors.mist400} size={17} />
            </Pressable>
          ) : null}
        </View>
        {downloadStage ? <Text style={styles.downloadStage}>{downloadStage}</Text> : null}

        {generate.isError ? (
          <Text style={styles.error}>{messageOf(generate.error)}</Text>
        ) : null}
        {needsAttention ? (
          <Text style={styles.warning}>
            Some voices came from the deterministic fallback. Check the cast in the web app
            before sharing this book.
          </Text>
        ) : null}

        <View style={styles.sectionHeader}>
          <ListMusic color={colors.mint400} size={18} />
          <Text style={styles.sectionTitle}>Chapters</Text>
          <Text style={styles.sectionMeta}>{ready}/{totalChapters}</Text>
        </View>

        <View style={styles.chapterList}>
          {chapters.map((chapter) => (
            <Pressable
              key={chapter.id}
              onPress={() => void openPlayer(chapter)}
              style={({ pressed }) => [styles.chapter, pressed && styles.chapterPressed]}
              accessibilityRole="button"
              accessibilityLabel={`${chapter.title || `Chapter ${chapter.ordinal + 1}`}, ${chapterLabel(chapter)}`}
            >
              <View style={styles.chapterOrdinal}>
                <Text style={styles.chapterOrdinalText}>{chapter.ordinal + 1}</Text>
              </View>
              <View style={styles.chapterBody}>
                <Text style={styles.chapterTitle} numberOfLines={1}>
                  {chapter.title || `Chapter ${chapter.ordinal + 1}`}
                </Text>
                <Text style={styles.chapterMeta}>
                  {chapter.word_count ? formatWords(chapter.word_count) : "—"}
                  {chapter.pov_label ? ` · ${chapter.pov_label}` : ""}
                </Text>
              </View>
              {downloaded.has(chapter.id) ? (
                <Download color={colors.mint400} size={15} />
              ) : null}
              <Badge label={chapterLabel(chapter)} tone={chapterTone(chapter)} />
            </Pressable>
          ))}
        </View>

        {cast.length > 0 ? (
          <>
            <View style={styles.sectionHeader}>
              <Text style={styles.sectionTitle}>Cast</Text>
            </View>
            <View style={styles.castList}>
              {cast.slice(0, 8).map((member) => (
                <View key={member.profile_id} style={styles.castRow}>
                  <Text style={styles.castName} numberOfLines={1}>
                    {member.name}
                  </Text>
                  <Text style={styles.castVoice} numberOfLines={1}>
                    {member.voice || member.role || "narrator"}
                  </Text>
                </View>
              ))}
            </View>
          </>
        ) : null}
      </ScrollView>
    </Screen>
  );
}

const styles = StyleSheet.create({
  content: {
    paddingBottom: spacing.xxl,
  },
  topBar: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    paddingVertical: spacing.sm,
  },
  back: {
    width: 40,
    height: 40,
    borderRadius: 20,
    backgroundColor: colors.ink900,
    alignItems: "center",
    justifyContent: "center",
  },
  topLabel: {
    color: colors.mist400,
    fontSize: type.caption,
    fontWeight: "700",
    letterSpacing: 1.4,
    textTransform: "uppercase",
  },
  hero: {
    flexDirection: "row",
    gap: spacing.lg,
    marginTop: spacing.md,
  },
  cover: {
    borderRadius: radius.md,
  },
  heroText: {
    flex: 1,
    justifyContent: "center",
    gap: spacing.xs,
  },
  title: {
    color: colors.mist100,
    fontSize: 22,
    fontWeight: "900",
    letterSpacing: -0.5,
  },
  author: {
    color: colors.mist400,
    fontSize: type.small,
  },
  badges: {
    flexDirection: "row",
    flexWrap: "wrap",
    gap: 4,
    marginTop: spacing.xs,
  },
  meta: {
    color: colors.mist500,
    fontSize: type.caption,
    marginTop: spacing.xs,
  },
  description: {
    color: colors.mist300,
    fontSize: type.small,
    lineHeight: 21,
    marginTop: spacing.lg,
  },
  actions: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.sm,
    marginTop: spacing.lg,
  },
  playButton: {
    flex: 1,
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "center",
    gap: spacing.sm,
    height: 46,
    borderRadius: radius.pill,
    backgroundColor: colors.mint400,
  },
  playText: {
    color: colors.ink950,
    fontSize: type.body,
    fontWeight: "800",
  },
  secondaryButton: {
    flexDirection: "row",
    alignItems: "center",
    gap: 6,
    height: 46,
    paddingHorizontal: spacing.lg,
    borderRadius: radius.pill,
    borderWidth: 1,
    borderColor: colors.ink800,
  },
  secondaryText: {
    color: colors.mist100,
    fontSize: type.small,
    fontWeight: "700",
  },
  iconButton: {
    width: 46,
    height: 46,
    borderRadius: 23,
    borderWidth: 1,
    borderColor: colors.ink800,
    alignItems: "center",
    justifyContent: "center",
  },
  downloadRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.sm,
    marginTop: spacing.sm,
  },
  downloadButton: {
    flex: 1,
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "center",
    gap: spacing.sm,
    height: 42,
    borderRadius: radius.pill,
    backgroundColor: "rgba(30, 215, 96, 0.12)",
  },
  downloadDisabled: {
    opacity: 0.5,
  },
  downloadText: {
    color: colors.mint300,
    fontSize: type.small,
    fontWeight: "700",
  },
  trashButton: {
    width: 42,
    height: 42,
    borderRadius: 21,
    borderWidth: 1,
    borderColor: colors.ink800,
    alignItems: "center",
    justifyContent: "center",
  },
  downloadStage: {
    color: colors.mist400,
    fontSize: type.caption,
    marginTop: spacing.xs,
  },
  error: {
    color: colors.rose400,
    fontSize: type.small,
    marginTop: spacing.sm,
  },
  warning: {
    color: colors.amber200,
    fontSize: type.small,
    lineHeight: 19,
    marginTop: spacing.sm,
  },
  sectionHeader: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.sm,
    marginTop: spacing.xl,
    marginBottom: spacing.sm,
  },
  sectionTitle: {
    color: colors.mist100,
    fontSize: type.section,
    fontWeight: "800",
  },
  sectionMeta: {
    color: colors.mist500,
    fontSize: type.caption,
    marginLeft: "auto",
  },
  chapterList: {
    borderRadius: radius.lg,
    overflow: "hidden",
    backgroundColor: colors.ink900,
  },
  chapter: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.md,
    paddingHorizontal: spacing.md,
    paddingVertical: spacing.md,
    borderBottomWidth: StyleSheet.hairlineWidth,
    borderBottomColor: colors.ink800,
  },
  chapterPressed: {
    backgroundColor: colors.ink850,
  },
  chapterOrdinal: {
    width: 30,
    height: 30,
    borderRadius: 15,
    backgroundColor: colors.ink850,
    alignItems: "center",
    justifyContent: "center",
  },
  chapterOrdinalText: {
    color: colors.mist400,
    fontSize: type.caption,
    fontWeight: "700",
  },
  chapterBody: {
    flex: 1,
  },
  chapterTitle: {
    color: colors.mist100,
    fontSize: type.small,
    fontWeight: "600",
  },
  chapterMeta: {
    color: colors.mist500,
    fontSize: type.caption,
    marginTop: 2,
  },
  castList: {
    backgroundColor: colors.ink900,
    borderRadius: radius.lg,
    paddingHorizontal: spacing.md,
  },
  castRow: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    gap: spacing.md,
    paddingVertical: spacing.md,
    borderBottomWidth: StyleSheet.hairlineWidth,
    borderBottomColor: colors.ink800,
  },
  castName: {
    color: colors.mist100,
    fontSize: type.small,
    fontWeight: "600",
    flex: 1,
  },
  castVoice: {
    color: colors.mist500,
    fontSize: type.caption,
    maxWidth: "45%",
  },
  loading: {
    flex: 1,
    alignItems: "center",
    justifyContent: "center",
    gap: spacing.sm,
  },
  loadingText: {
    color: colors.mist400,
    fontSize: type.small,
  },
});
