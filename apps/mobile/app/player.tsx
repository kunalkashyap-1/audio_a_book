import Slider from "@react-native-community/slider";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useLocalSearchParams, useRouter } from "expo-router";
import {
  ArrowLeft,
  Bookmark,
  BookmarkCheck,
  ChevronDown,
  Moon,
  Pause,
  Play,
  RotateCcw,
  RotateCw,
  SkipBack,
  SkipForward,
  X,
} from "lucide-react-native";
import { useEffect, useMemo, useRef, useState } from "react";
import {
  ActivityIndicator,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from "react-native";
import { audioPlayer } from "@/playback/player";
import type { ChapterState } from "@aab/contracts";

import { api, mediaUrl, messageOf } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import { Badge } from "@/components/Badge";
import { CoverTile } from "@/components/CoverTile";
import { Screen } from "@/components/Screen";
import { chapterLabel, formatMs } from "@/lib/format";
import { usePlayback } from "@/playback/store";
import { colors, radius, spacing, type } from "@/theme/tokens";

const RATES = [1, 1.25, 1.5, 1.75, 2] as const;
const SLEEP_PRESETS = [15, 30, 45, 60, 90] as const;

function playable(chapter: ChapterState): boolean {
  return chapter.status === "ready" || chapter.status === "ready_with_gaps";
}

export default function PlayerScreen() {
  const router = useRouter();
  const queryClient = useQueryClient();
  const { user } = useAuth();
  const params = useLocalSearchParams<{ bookId?: string; chapterId?: string }>();

  const book = usePlayback((state) => state.book);
  const activeChapterId = usePlayback((state) => state.chapterId);
  const status = usePlayback((state) => state.status);
  const message = usePlayback((state) => state.message);
  const error = usePlayback((state) => state.error);
  const rate = usePlayback((state) => state.rate);
  const sleepUntil = usePlayback((state) => state.sleepUntil);
  const playChapter = usePlayback((state) => state.playChapter);
  const toggle = usePlayback((state) => state.toggle);
  const next = usePlayback((state) => state.next);
  const previous = usePlayback((state) => state.previous);
  const setRate = usePlayback((state) => state.setRate);
  const setSleepUntil = usePlayback((state) => state.setSleepUntil);
  const bookmark = usePlayback((state) => state.bookmark);
  const storedPositionMs = usePlayback((state) => state.positionMs);
  const storedDurationMs = usePlayback((state) => state.durationMs);

  const bookId = params.bookId ?? book?.work.id;
  const detail = useQuery({
    queryKey: ["book", bookId],
    queryFn: () => api.book(bookId as string),
    enabled: Boolean(bookId) && book?.work.id !== bookId,
  });

  const loadedBook = book?.work.id === bookId ? book : detail.data ?? book;

  // Opening the player with a chapter parameter starts that chapter exactly once.
  const startedRef = useRef("");
  useEffect(() => {
    if (!loadedBook) return;
    const target = params.chapterId ?? activeChapterId;
    if (!target) return;
    if (book?.work.id === loadedBook.work.id && activeChapterId === target) return;
    const key = `${loadedBook.work.id}:${target}`;
    if (startedRef.current === key) return;
    startedRef.current = key;
    void playChapter(loadedBook, target);
  }, [loadedBook, params.chapterId, activeChapterId, book?.work.id, playChapter]);

  const chapter = loadedBook?.chapters.find((item) => item.id === activeChapterId);
  const index = loadedBook?.chapters.findIndex((item) => item.id === activeChapterId) ?? -1;
  const hasNext = Boolean(loadedBook && index >= 0 && index + 1 < loadedBook.chapters.length);

  const [seeking, setSeeking] = useState(false);
  const [seekValue, setSeekValue] = useState(0);
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 15_000);
    return () => clearInterval(timer);
  }, []);

  const bookmarks = useQuery({
    queryKey: ["bookmarks"],
    queryFn: api.bookmarks,
    enabled: Boolean(user),
  });
  const chapterBookmarks = useMemo(
    () => (bookmarks.data?.items ?? []).filter((item) => item.chapter_id === activeChapterId),
    [bookmarks.data, activeChapterId],
  );

  const addBookmark = useMutation({
    mutationFn: () => bookmark(),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["bookmarks"] }),
  });
  const removeBookmark = useMutation({
    mutationFn: (chapterId: string) => api.deleteBookmark(chapterId),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["bookmarks"] }),
  });

  const duration = seeking ? 0 : storedDurationMs / 1000;
  const position = seeking ? seekValue : storedPositionMs / 1000;
  const currentMs = Math.round(position * 1000);
  const playing = status === "playing";
  const loading = status === "loading";

  const sleepLeft =
    sleepUntil != null ? Math.max(0, Math.ceil((sleepUntil - now) / 60_000)) : null;

  const seekBy = async (seconds: number) => {
    try {
      const target = Math.max(0, Math.min(position + seconds, duration || Infinity));
      await audioPlayer()?.seekTo(target);
      usePlayback.setState({ positionMs: Math.round(target * 1000) });
    } catch {
      // Seeking can be refused while the file is still loading.
    }
  };

  if (!loadedBook) {
    return (
      <Screen>
        <View style={styles.loadingWrap}>
          <ActivityIndicator color={colors.mint400} />
          <Text style={styles.muted}>Opening player…</Text>
        </View>
      </Screen>
    );
  }

  const cover = loadedBook.work.cover_url ? mediaUrl(loadedBook.work.cover_url) : null;

  return (
    <Screen>
      <View style={styles.topBar}>
        <Pressable
          onPress={() => (router.canGoBack() ? router.back() : router.replace("/"))}
          style={styles.iconButton}
          accessibilityRole="button"
          accessibilityLabel="Close player"
        >
          <ChevronDown color={colors.mist300} size={24} />
        </Pressable>
        <View style={styles.topTitle}>
          <Text style={styles.topEyebrow}>Now playing</Text>
          <Text style={styles.topAlbum} numberOfLines={1}>
            {loadedBook.work.title}
          </Text>
        </View>
        <Pressable
          onPress={() => router.push({ pathname: "/book/[id]", params: { id: loadedBook.work.id } })}
          style={styles.iconButton}
          accessibilityRole="button"
          accessibilityLabel="Open book details"
        >
          <ArrowLeft color={colors.mist300} size={20} style={{ transform: [{ rotate: "180deg" }] }} />
        </Pressable>
      </View>

      <ScrollView contentContainerStyle={styles.content} showsVerticalScrollIndicator={false}>
        <View style={styles.coverWrap}>
          <CoverTile seed={loadedBook.work.title} src={cover} style={styles.cover} />
        </View>

        <View style={styles.titleRow}>
          <View style={styles.titleText}>
            <Text style={styles.chapterTitle} numberOfLines={2}>
              {chapter?.title || "Nothing playing"}
            </Text>
            <Text style={styles.author} numberOfLines={1}>
              {loadedBook.work.author || "Unknown author"} ·{" "}
              {chapter ? `Chapter ${chapter.ordinal + 1}` : ""}
            </Text>
          </View>
          <Pressable
            onPress={() => {
              if (!user) {
                router.push("/login");
                return;
              }
              addBookmark.mutate();
            }}
            style={styles.bookmarkButton}
            accessibilityRole="button"
            accessibilityLabel="Bookmark this position"
            disabled={!chapter || addBookmark.isPending}
          >
            {chapterBookmarks.length > 0 ? (
              <BookmarkCheck color={colors.mint400} size={20} />
            ) : (
              <Bookmark color={colors.mist300} size={20} />
            )}
          </Pressable>
        </View>

        {loading || message ? (
          <View style={styles.notice}>
            <ActivityIndicator color={colors.mint400} size="small" />
            <Text style={styles.noticeText}>{message || "Preparing audio…"}</Text>
          </View>
        ) : null}
        {error ? <Text style={styles.error}>{error}</Text> : null}
        {addBookmark.isError ? (
          <Text style={styles.error}>{messageOf(addBookmark.error)}</Text>
        ) : null}

        <View style={styles.seekBlock}>
          <Slider
            style={styles.slider}
            minimumValue={0}
            maximumValue={Math.max(duration, 0.1)}
            value={Math.min(position, Math.max(duration, 0.1))}
            minimumTrackTintColor={colors.mint400}
            maximumTrackTintColor={colors.ink700}
            thumbTintColor={colors.mist100}
            onSlidingStart={() => {
              setSeekValue(position);
              setSeeking(true);
            }}
            onValueChange={(value) => setSeekValue(value)}
            onSlidingComplete={(value) => {
              setSeeking(false);
              void audioPlayer()?.seekTo(value).catch(() => {});
              usePlayback.setState({ positionMs: Math.round(value * 1000) });
            }}
            accessibilityLabel="Seek"
          />
          <View style={styles.times}>
            <Text style={styles.time}>{formatMs(currentMs)}</Text>
            <Text style={styles.time}>{duration > 0 ? formatMs(duration * 1000) : "—:—"}</Text>
          </View>
        </View>

        <View style={styles.transport}>
          <Pressable
            onPress={() => void previous()}
            style={styles.transportSide}
            disabled={index <= 0}
            accessibilityRole="button"
            accessibilityLabel="Previous chapter"
          >
            <SkipBack
              color={index > 0 ? colors.mist300 : colors.ink700}
              fill={index > 0 ? colors.mist300 : colors.ink700}
              size={26}
            />
          </Pressable>
          <Pressable
            onPress={() => void seekBy(-15)}
            style={styles.transportSide}
            accessibilityRole="button"
            accessibilityLabel="Back 15 seconds"
          >
            <RotateCcw color={colors.mist300} size={22} />
          </Pressable>
          <Pressable
            onPress={() => void toggle()}
            style={[styles.playButton, loading && styles.playButtonBusy]}
            disabled={loading}
            accessibilityRole="button"
            accessibilityLabel={playing ? "Pause" : "Play"}
          >
            {loading ? (
              <ActivityIndicator color={colors.ink950} />
            ) : playing ? (
              <Pause color={colors.ink950} fill={colors.ink950} size={30} />
            ) : (
              <Play
                color={colors.ink950}
                fill={colors.ink950}
                size={30}
                style={{ marginLeft: 3 }}
              />
            )}
          </Pressable>
          <Pressable
            onPress={() => void seekBy(30)}
            style={styles.transportSide}
            accessibilityRole="button"
            accessibilityLabel="Forward 30 seconds"
          >
            <RotateCw color={colors.mist300} size={22} />
          </Pressable>
          <Pressable
            onPress={() => void next()}
            style={styles.transportSide}
            disabled={!hasNext}
            accessibilityRole="button"
            accessibilityLabel="Next chapter"
          >
            <SkipForward
              color={hasNext ? colors.mist300 : colors.ink700}
              fill={hasNext ? colors.mist300 : colors.ink700}
              size={26}
            />
          </Pressable>
        </View>

        <View style={styles.options}>
          <View style={styles.optionCard}>
            <Text style={styles.optionLabel}>Speed</Text>
            <View style={styles.chips}>
              {RATES.map((value) => {
                const active = rate === value;
                return (
                  <Pressable
                    key={value}
                    onPress={() => void setRate(value)}
                    style={[styles.chip, active && styles.chipActive]}
                    accessibilityRole="button"
                    accessibilityState={{ selected: active }}
                  >
                    <Text style={[styles.chipText, active && styles.chipTextActive]}>
                      {value}×
                    </Text>
                  </Pressable>
                );
              })}
            </View>
          </View>

          <View style={styles.optionCard}>
            <View style={styles.optionHeader}>
              <Moon color={colors.mint400} size={16} />
              <Text style={styles.optionLabel}>Sleep timer</Text>
              {sleepLeft != null ? (
                <Pressable
                  onPress={() => void setSleepUntil(null)}
                  style={styles.clearSleep}
                  accessibilityRole="button"
                  accessibilityLabel="Turn off sleep timer"
                >
                  <Text style={styles.clearSleepText}>{sleepLeft}m left · off</Text>
                </Pressable>
              ) : null}
            </View>
            <View style={styles.chips}>
              {SLEEP_PRESETS.map((minutes) => (
                <Pressable
                  key={minutes}
                  onPress={() =>
                    void setSleepUntil(
                      sleepUntil != null &&
                        Math.abs((sleepUntil - Date.now()) / 60_000 - minutes) < 1
                        ? null
                        : Date.now() + minutes * 60_000,
                    )
                  }
                  style={[
                    styles.chip,
                    sleepLeft != null && Math.abs(sleepLeft - minutes) < 1 && styles.chipActive,
                  ]}
                  accessibilityRole="button"
                >
                  <Text
                    style={[
                      styles.chipText,
                      sleepLeft != null &&
                        Math.abs(sleepLeft - minutes) < 1 &&
                        styles.chipTextActive,
                    ]}
                  >
                    {minutes}m
                  </Text>
                </Pressable>
              ))}
            </View>
          </View>
        </View>

        {chapterBookmarks.length > 0 ? (
          <View style={styles.bookmarkSection}>
            <Text style={styles.sectionTitle}>Bookmarks</Text>
            {chapterBookmarks.map((item) => (
              <View key={item.id} style={styles.bookmarkRow}>
                <Pressable
                  onPress={() => {
                    void audioPlayer()?.seekTo(item.position_ms / 1000).catch(() => {});
                    usePlayback.setState({ positionMs: item.position_ms });
                  }}
                  style={styles.bookmarkOpen}
                  accessibilityRole="button"
                  accessibilityLabel={`Jump to bookmark at ${formatMs(item.position_ms)}`}
                >
                  <Bookmark color={colors.mint400} size={15} />
                  <Text style={styles.bookmarkTime}>{formatMs(item.position_ms)}</Text>
                  {item.label ? (
                    <Text style={styles.bookmarkLabel} numberOfLines={1}>
                      {item.label}
                    </Text>
                  ) : null}
                </Pressable>
                <Pressable
                  onPress={() => removeBookmark.mutate(item.chapter_id)}
                  hitSlop={8}
                  accessibilityRole="button"
                  accessibilityLabel="Delete bookmark"
                >
                  <X color={colors.mist500} size={16} />
                </Pressable>
              </View>
            ))}
          </View>
        ) : null}

        <View style={styles.chapterSection}>
          <Text style={styles.sectionTitle}>Chapters</Text>
          {loadedBook.chapters.map((item) => {
            const active = item.id === activeChapterId;
            return (
              <Pressable
                key={item.id}
                onPress={() => void playChapter(loadedBook, item.id)}
                style={({ pressed }) => [
                  styles.chapterRow,
                  active && styles.chapterRowActive,
                  pressed && styles.chapterRowPressed,
                ]}
                accessibilityRole="button"
                accessibilityState={{ selected: active }}
              >
                <Text style={[styles.chapterOrdinal, active && styles.chapterOrdinalActive]}>
                  {item.ordinal + 1}
                </Text>
                <View style={styles.chapterText}>
                  <Text
                    style={[styles.chapterName, active && styles.chapterNameActive]}
                    numberOfLines={1}
                  >
                    {item.title || `Chapter ${item.ordinal + 1}`}
                  </Text>
                  {active ? (
                    <Text style={styles.chapterStatus}>
                      {loading ? message || "Preparing audio…" : chapterLabel(item)}
                    </Text>
                  ) : null}
                </View>
                {!playable(item) ? <Badge label={chapterLabel(item)} tone="gold" /> : null}
              </Pressable>
            );
          })}
        </View>

        <Text style={styles.footer}>
          {user
            ? "Your place syncs across devices. Downloads keep playing offline."
            : "Sign in to sync your place across devices."}
        </Text>
      </ScrollView>
    </Screen>
  );
}

const styles = StyleSheet.create({
  loadingWrap: {
    flex: 1,
    alignItems: "center",
    justifyContent: "center",
    gap: spacing.sm,
  },
  muted: {
    color: colors.mist400,
    fontSize: type.small,
  },
  topBar: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    paddingVertical: spacing.sm,
    gap: spacing.sm,
  },
  iconButton: {
    width: 40,
    height: 40,
    borderRadius: 20,
    backgroundColor: colors.ink900,
    alignItems: "center",
    justifyContent: "center",
  },
  topTitle: {
    flex: 1,
    alignItems: "center",
  },
  topEyebrow: {
    color: colors.mist500,
    fontSize: type.caption,
    fontWeight: "700",
    letterSpacing: 1.4,
    textTransform: "uppercase",
  },
  topAlbum: {
    color: colors.mist100,
    fontSize: type.small,
    fontWeight: "700",
    marginTop: 1,
  },
  content: {
    paddingTop: spacing.md,
    paddingBottom: spacing.xxl,
  },
  coverWrap: {
    alignItems: "center",
    marginBottom: spacing.xl,
  },
  cover: {
    width: "72%",
    aspectRatio: 1,
    borderRadius: radius.lg,
  },
  titleRow: {
    flexDirection: "row",
    alignItems: "flex-start",
    gap: spacing.md,
  },
  titleText: {
    flex: 1,
  },
  chapterTitle: {
    color: colors.mist100,
    fontSize: 22,
    fontWeight: "900",
    letterSpacing: -0.5,
  },
  author: {
    color: colors.mist400,
    fontSize: type.small,
    marginTop: 3,
  },
  bookmarkButton: {
    width: 44,
    height: 44,
    borderRadius: 22,
    backgroundColor: colors.ink900,
    alignItems: "center",
    justifyContent: "center",
  },
  notice: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.sm,
    marginTop: spacing.md,
    backgroundColor: "rgba(30, 215, 96, 0.1)",
    borderRadius: radius.md,
    paddingHorizontal: spacing.md,
    paddingVertical: spacing.sm,
  },
  noticeText: {
    color: colors.mint300,
    fontSize: type.small,
    flex: 1,
  },
  error: {
    color: colors.rose400,
    fontSize: type.small,
    lineHeight: 19,
    marginTop: spacing.sm,
  },
  seekBlock: {
    marginTop: spacing.lg,
  },
  slider: {
    width: "100%",
    height: 32,
  },
  times: {
    flexDirection: "row",
    justifyContent: "space-between",
    marginTop: -4,
  },
  time: {
    color: colors.mist500,
    fontSize: type.caption,
    fontVariant: ["tabular-nums"],
  },
  transport: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    marginTop: spacing.md,
    paddingHorizontal: spacing.xs,
  },
  transportSide: {
    width: 48,
    height: 48,
    alignItems: "center",
    justifyContent: "center",
  },
  playButton: {
    width: 68,
    height: 68,
    borderRadius: 34,
    backgroundColor: colors.mist100,
    alignItems: "center",
    justifyContent: "center",
  },
  playButtonBusy: {
    opacity: 0.75,
  },
  options: {
    gap: spacing.md,
    marginTop: spacing.xl,
  },
  optionCard: {
    backgroundColor: colors.ink900,
    borderRadius: radius.lg,
    padding: spacing.md,
    gap: spacing.sm,
  },
  optionHeader: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.sm,
  },
  optionLabel: {
    color: colors.mist300,
    fontSize: type.caption,
    fontWeight: "700",
    letterSpacing: 0.8,
    textTransform: "uppercase",
  },
  clearSleep: {
    marginLeft: "auto",
  },
  clearSleepText: {
    color: colors.mint300,
    fontSize: type.caption,
    fontWeight: "700",
  },
  chips: {
    flexDirection: "row",
    flexWrap: "wrap",
    gap: spacing.xs,
  },
  chip: {
    borderRadius: radius.pill,
    borderWidth: 1,
    borderColor: colors.ink700,
    paddingHorizontal: 11,
    paddingVertical: 5,
  },
  chipActive: {
    backgroundColor: colors.mist100,
    borderColor: colors.mist100,
  },
  chipText: {
    color: colors.mist300,
    fontSize: type.caption,
    fontWeight: "700",
  },
  chipTextActive: {
    color: colors.ink950,
  },
  bookmarkSection: {
    marginTop: spacing.xl,
    gap: spacing.xs,
  },
  bookmarkRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.sm,
    backgroundColor: colors.ink900,
    borderRadius: radius.md,
    paddingHorizontal: spacing.md,
    paddingVertical: spacing.sm,
  },
  bookmarkOpen: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.sm,
    flex: 1,
  },
  bookmarkTime: {
    color: colors.mist100,
    fontSize: type.small,
    fontWeight: "700",
    fontVariant: ["tabular-nums"],
  },
  bookmarkLabel: {
    color: colors.mist400,
    fontSize: type.caption,
    flex: 1,
  },
  sectionTitle: {
    color: colors.mist100,
    fontSize: type.section,
    fontWeight: "800",
    marginBottom: spacing.xs,
  },
  chapterSection: {
    marginTop: spacing.xl,
    gap: 2,
  },
  chapterRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.md,
    paddingHorizontal: spacing.md,
    paddingVertical: spacing.md,
    borderRadius: radius.md,
  },
  chapterRowActive: {
    backgroundColor: colors.ink850,
  },
  chapterRowPressed: {
    backgroundColor: colors.ink800,
  },
  chapterOrdinal: {
    color: colors.mist500,
    fontSize: type.small,
    fontWeight: "700",
    width: 24,
    fontVariant: ["tabular-nums"],
  },
  chapterOrdinalActive: {
    color: colors.mint400,
  },
  chapterText: {
    flex: 1,
  },
  chapterName: {
    color: colors.mist300,
    fontSize: type.small,
    fontWeight: "600",
  },
  chapterNameActive: {
    color: colors.mist100,
  },
  chapterStatus: {
    color: colors.mint400,
    fontSize: type.caption,
    marginTop: 1,
  },
  footer: {
    color: colors.mist500,
    fontSize: type.caption,
    lineHeight: 17,
    textAlign: "center",
    marginTop: spacing.xl,
  },
});
