import { Pause, Play, Trash2 } from "lucide-react-native";
import { Pressable, StyleSheet, Text, View } from "react-native";

import { mediaUrl } from "@/api/client";
import { estimateMinutes, formatLongDuration, languageLabel } from "@/lib/format";
import { colors, radius, spacing, type } from "@/theme/tokens";
import { Badge } from "./Badge";
import { CoverTile } from "./CoverTile";

type BookCardBook = {
  id: string;
  title: string;
  author: string | null;
  language: string;
  status: string;
  chapters: number;
  rights_basis: string;
  word_count: number;
  description?: string | null;
  cover_url?: string | null;
  series_title?: string | null;
  series_position?: number | null;
};

type Props = {
  book: BookCardBook;
  inLibrary?: boolean;
  playing?: boolean;
  onOpen: () => void;
  onPlay?: () => void;
  onDelete?: () => void;
};

function statusBadge(book: BookCardBook) {
  if (book.status === "ready") return null;
  if (["processing", "rendering", "parsing"].includes(book.status)) {
    return <Badge label={book.status} tone="gold" />;
  }
  if (book.status === "failed") return <Badge label="failed" tone="rose" />;
  return <Badge label={book.status} />;
}

export function BookCard({ book, inLibrary, playing, onOpen, onPlay, onDelete }: Props) {
  const minutes = book.word_count ? estimateMinutes(book.word_count) : 0;
  const cover = book.cover_url ? mediaUrl(book.cover_url) : null;

  return (
    <Pressable
      onPress={onOpen}
      style={({ pressed }) => [styles.card, pressed && styles.pressed]}
      accessibilityRole="button"
      accessibilityLabel={`Open ${book.title}${book.author ? ` by ${book.author}` : ""}`}
    >
      <View>
        <CoverTile seed={book.title} src={cover} style={styles.cover} />
        {onPlay ? (
          <Pressable
            onPress={(event) => {
              event.stopPropagation();
              onPlay();
            }}
            style={styles.play}
            accessibilityRole="button"
            accessibilityLabel={playing ? `Pause ${book.title}` : `Play ${book.title}`}
            hitSlop={8}
          >
            {playing ? (
              <Pause color={colors.ink950} fill={colors.ink950} size={18} />
            ) : (
              <Play color={colors.ink950} fill={colors.ink950} size={18} style={{ marginLeft: 2 }} />
            )}
          </Pressable>
        ) : null}
        {inLibrary ? (
          <View style={styles.shelfDot}>
            <Text style={styles.shelfDotText}>✓</Text>
          </View>
        ) : null}
        {onDelete ? (
          <Pressable
            onPress={(event) => {
              event.stopPropagation();
              onDelete();
            }}
            style={styles.delete}
            accessibilityRole="button"
            accessibilityLabel={`Remove ${book.title} from your home`}
            hitSlop={8}
          >
            <Trash2 color={colors.mist300} size={14} />
          </Pressable>
        ) : null}
      </View>

      <Text numberOfLines={1} style={styles.title}>
        {book.title}
      </Text>
      <Text numberOfLines={1} style={styles.author}>
        {book.author || "Unknown author"}
      </Text>
      <View style={styles.metaRow}>
        <Text style={styles.meta}>
          {book.chapters} {book.chapters === 1 ? "chapter" : "chapters"}
        </Text>
        <Text style={styles.meta}>·</Text>
        <Text style={styles.meta}>{minutes ? formatLongDuration(minutes) : "analysing…"}</Text>
      </View>
      <View style={styles.badges}>
        <Badge label={languageLabel(book.language)} />
        {book.series_title ? <Badge label={`Book ${book.series_position ?? "?"}`} /> : null}
        {statusBadge(book)}
      </View>
    </Pressable>
  );
}

const styles = StyleSheet.create({
  card: {
    flex: 1,
    backgroundColor: colors.ink850,
    borderRadius: radius.lg,
    padding: spacing.md,
  },
  pressed: {
    backgroundColor: colors.ink800,
  },
  cover: {
    width: "100%",
    borderRadius: radius.md,
  },
  play: {
    position: "absolute",
    right: 8,
    bottom: 8,
    width: 40,
    height: 40,
    borderRadius: 20,
    alignItems: "center",
    justifyContent: "center",
    backgroundColor: colors.mint400,
  },
  shelfDot: {
    position: "absolute",
    top: 8,
    left: 8,
    width: 22,
    height: 22,
    borderRadius: 11,
    backgroundColor: "rgba(18, 18, 18, 0.8)",
    alignItems: "center",
    justifyContent: "center",
  },
  shelfDotText: {
    color: colors.mint400,
    fontWeight: "800",
    fontSize: 12,
  },
  delete: {
    position: "absolute",
    top: 8,
    right: 8,
    width: 26,
    height: 26,
    borderRadius: 13,
    backgroundColor: "rgba(18, 18, 18, 0.8)",
    alignItems: "center",
    justifyContent: "center",
  },
  title: {
    color: colors.mist100,
    fontSize: type.body,
    fontWeight: "700",
    marginTop: spacing.md,
  },
  author: {
    color: colors.mist400,
    fontSize: type.small,
    marginTop: 2,
  },
  metaRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: 4,
    marginTop: spacing.sm,
  },
  meta: {
    color: colors.mist500,
    fontSize: type.caption,
  },
  badges: {
    flexDirection: "row",
    flexWrap: "wrap",
    gap: 4,
    marginTop: spacing.sm,
  },
});
