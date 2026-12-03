import { useRouter } from "expo-router";
import { Pause, Play, SkipForward } from "lucide-react-native";
import { Pressable, StyleSheet, Text, View } from "react-native";

import { mediaUrl } from "@/api/client";
import { CoverTile } from "@/components/CoverTile";
import { usePlayback } from "@/playback/store";
import { colors, radius, spacing, type } from "@/theme/tokens";

/** Compact now-playing bar that floats above the tab bar, like the web player. */
export function MiniPlayer() {
  const router = useRouter();
  const { book, chapterId, status, message, toggle, next } = usePlayback();

  if (!book || !chapterId) return null;
  const chapter = book.chapters.find((item) => item.id === chapterId);
  if (!chapter) return null;

  const title = chapter.title || `Chapter ${chapter.ordinal + 1}`;
  const playing = status === "playing";
  const loading = status === "loading";

  return (
    <Pressable
      onPress={() => router.push("/player")}
      style={styles.bar}
      accessibilityRole="button"
      accessibilityLabel={`Now playing ${title}. Open player.`}
    >
      <CoverTile
        seed={book.work.title}
        src={book.work.cover_url ? mediaUrl(book.work.cover_url) : null}
        size={40}
        style={styles.cover}
      />
      <View style={styles.body}>
        <Text style={styles.title} numberOfLines={1}>
          {title}
        </Text>
        <Text style={styles.subtitle} numberOfLines={1}>
          {loading ? message || "preparing…" : book.work.title}
        </Text>
        {loading ? <View style={styles.progress} /> : null}
      </View>
      <Pressable
        onPress={(event) => {
          event.stopPropagation();
          void toggle();
        }}
        style={styles.control}
        accessibilityRole="button"
        accessibilityLabel={playing ? "Pause" : "Play"}
        disabled={loading}
        hitSlop={8}
      >
        {playing ? (
          <Pause color={colors.mist100} fill={colors.mist100} size={20} />
        ) : (
          <Play color={colors.mist100} fill={colors.mist100} size={20} />
        )}
      </Pressable>
      <Pressable
        onPress={(event) => {
          event.stopPropagation();
          void next();
        }}
        style={styles.control}
        accessibilityRole="button"
        accessibilityLabel="Next chapter"
        hitSlop={8}
      >
        <SkipForward color={colors.mist300} fill={colors.mist300} size={19} />
      </Pressable>
    </Pressable>
  );
}

const styles = StyleSheet.create({
  bar: {
    position: "absolute",
    left: spacing.sm,
    right: spacing.sm,
    bottom: 68,
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.sm,
    padding: 6,
    paddingRight: spacing.md,
    borderRadius: radius.lg,
    backgroundColor: colors.ink800,
    borderWidth: StyleSheet.hairlineWidth,
    borderColor: colors.ink700,
  },
  cover: {
    borderRadius: radius.sm,
  },
  body: {
    flex: 1,
  },
  title: {
    color: colors.mist100,
    fontSize: type.small,
    fontWeight: "700",
  },
  subtitle: {
    color: colors.mist400,
    fontSize: type.caption,
    marginTop: 1,
  },
  progress: {
    position: "absolute",
    left: 0,
    right: 0,
    bottom: -2,
    height: 2,
    backgroundColor: colors.mint400,
    borderRadius: 1,
    opacity: 0.6,
  },
  control: {
    width: 36,
    height: 36,
    alignItems: "center",
    justifyContent: "center",
  },
});
