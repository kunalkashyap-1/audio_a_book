import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "expo-router";
import { BookOpen, EyeOff, LogIn, RotateCcw, Trash2, X } from "lucide-react-native";
import {
  Alert,
  FlatList,
  Pressable,
  RefreshControl,
  StyleSheet,
  Text,
  View,
} from "react-native";

import { api, messageOf } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import { BookCard } from "@/components/BookCard";
import { EmptyState } from "@/components/EmptyState";
import { Header } from "@/components/Header";
import { Screen } from "@/components/Screen";
import { colors, spacing, type } from "@/theme/tokens";

export default function LibraryScreen() {
  const router = useRouter();
  const queryClient = useQueryClient();
  const { user } = useAuth();

  const library = useQuery({
    queryKey: ["library"],
    queryFn: api.library,
    enabled: Boolean(user),
  });

  const hidden = useQuery({
    queryKey: ["hidden"],
    queryFn: api.hiddenBooks,
    enabled: Boolean(user),
  });

  const remove = useMutation({
    mutationFn: (workId: string) => api.libraryRemove(workId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["library"] });
    },
  });

  const hide = useMutation({
    mutationFn: (workId: string) => api.hideBook(workId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["library"] });
      void queryClient.invalidateQueries({ queryKey: ["books"] });
      void queryClient.invalidateQueries({ queryKey: ["hidden"] });
    },
    onError: (err) => Alert.alert("Could not remove book", messageOf(err)),
  });

  const restore = useMutation({
    mutationFn: (workId: string) => api.unhideBook(workId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["hidden"] });
      void queryClient.invalidateQueries({ queryKey: ["books"] });
    },
    onError: (err) => Alert.alert("Could not restore book", messageOf(err)),
  });

  const confirmHide = (workId: string, title: string) => {
    Alert.alert(
      "Remove from your home?",
      `“${title}” disappears from Browse and your shelf. It stays available to other listeners, and you can restore it here later. Its audio is kept.`,
      [
        { text: "Cancel", style: "cancel" },
        { text: "Remove", style: "destructive", onPress: () => hide.mutate(workId) },
      ],
    );
  };

  const hiddenItems = hidden.data?.items ?? [];

  if (!user) {
    return (
      <Screen>
        <Header status="Your shelf" />
        <Text style={styles.eyebrow}>Collection</Text>
        <Text style={styles.hero}>Your Library</Text>
        <EmptyState
          icon={LogIn}
          title="Sign in to keep a shelf"
          body="Your library, listening positions and bookmarks sync with the web player."
          action="Sign in"
          onAction={() => router.push("/login")}
        />
      </Screen>
    );
  }

  return (
    <Screen>
      <FlatList
        data={library.data?.items ?? []}
        keyExtractor={(item) => item.id}
        numColumns={2}
        columnWrapperStyle={styles.row}
        contentContainerStyle={styles.list}
        ListHeaderComponent={
          <View style={styles.header}>
            <Header status={`${library.data?.total ?? 0} books on your shelf`} />
            <Text style={styles.eyebrow}>Collection</Text>
            <Text style={styles.hero}>Your Library</Text>
            <Text style={styles.subtitle}>
              Pick up where you left off. Removing a book keeps its progress on the server;
              deleting it from your home also keeps it for other listeners.
            </Text>
          </View>
        }
        renderItem={({ item }) => (
          <View style={styles.cell}>
            <BookCard
              book={item}
              inLibrary
              onOpen={() => router.push({ pathname: "/book/[id]", params: { id: item.id } })}
              onPlay={() =>
                router.push({ pathname: "/book/[id]", params: { id: item.id } })
              }
            />
            <View style={styles.actions}>
              <Pressable
                onPress={() => confirmHide(item.id, item.title)}
                style={styles.actionButton}
                accessibilityRole="button"
                accessibilityLabel={`Remove ${item.title} from your home`}
                hitSlop={8}
              >
                <Trash2 color={colors.mist400} size={15} />
              </Pressable>
              <Pressable
                onPress={() => remove.mutate(item.id)}
                style={styles.actionButton}
                accessibilityRole="button"
                accessibilityLabel={`Remove ${item.title} from your library`}
                hitSlop={8}
              >
                <X color={colors.mist400} size={15} />
              </Pressable>
            </View>
          </View>
        )}
        ListEmptyComponent={
          library.isLoading ? (
            <Text style={styles.loading}>Loading your shelf…</Text>
          ) : library.isError ? (
            <EmptyState
              icon={BookOpen}
              title="Could not load your shelf"
              body={messageOf(library.error)}
              action="Retry"
              onAction={() => void library.refetch()}
            />
          ) : (
            <EmptyState
              icon={BookOpen}
              title="Nothing saved yet"
              body="Open a book and add it to your library. Your place is saved automatically."
              action="Browse the catalogue"
              onAction={() => router.push("/")}
            />
          )
        }
        refreshControl={
          <RefreshControl
            refreshing={library.isRefetching}
            onRefresh={() => {
              void library.refetch();
              void hidden.refetch();
            }}
            tintColor={colors.mint400}
          />
        }
        ListFooterComponent={
          hiddenItems.length > 0 ? (
            <View style={styles.hiddenBlock}>
              <View style={styles.hiddenHeader}>
                <EyeOff color={colors.mist400} size={16} />
                <Text style={styles.hiddenTitle}>
                  Hidden from your home · {hiddenItems.length}
                </Text>
              </View>
              <Text style={styles.hiddenNote}>
                Hidden books stay available to other listeners. Restoring one puts it back in
                Browse; add it to your shelf again whenever you like.
              </Text>
              {hiddenItems.map((book) => (
                <View key={book.id} style={styles.hiddenRow}>
                  <Text numberOfLines={1} style={styles.hiddenBookTitle}>
                    {book.title}
                  </Text>
                  <Pressable
                    onPress={() => restore.mutate(book.id)}
                    style={styles.restore}
                    accessibilityRole="button"
                    accessibilityLabel={`Restore ${book.title} to your catalogue`}
                  >
                    <RotateCcw color={colors.mint300} size={14} />
                    <Text style={styles.restoreText}>Restore</Text>
                  </Pressable>
                </View>
              ))}
            </View>
          ) : undefined
        }
      />
    </Screen>
  );
}

const styles = StyleSheet.create({
  list: {
    paddingBottom: spacing.xxl,
  },
  header: {
    marginBottom: spacing.md,
  },
  row: {
    gap: spacing.md,
    marginBottom: spacing.md,
  },
  cell: {
    flex: 1,
  },
  actions: {
    position: "absolute",
    top: 6,
    right: 6,
    flexDirection: "row",
    gap: 6,
  },
  actionButton: {
    width: 30,
    height: 30,
    borderRadius: 15,
    backgroundColor: "rgba(18, 18, 18, 0.8)",
    alignItems: "center",
    justifyContent: "center",
  },
  eyebrow: {
    color: colors.mist400,
    fontSize: type.caption,
    fontWeight: "700",
    letterSpacing: 1.6,
    textTransform: "uppercase",
  },
  hero: {
    color: colors.mist100,
    fontSize: type.hero,
    fontWeight: "900",
    letterSpacing: -0.8,
    marginTop: 2,
  },
  subtitle: {
    color: colors.mist400,
    fontSize: type.small,
    lineHeight: 20,
    marginTop: spacing.xs,
  },
  loading: {
    color: colors.mist400,
    textAlign: "center",
    paddingVertical: spacing.xl,
  },
  hiddenBlock: {
    marginTop: spacing.xl,
    backgroundColor: colors.ink900,
    borderRadius: 16,
    padding: spacing.md,
    gap: spacing.sm,
  },
  hiddenHeader: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.sm,
  },
  hiddenTitle: {
    color: colors.mist100,
    fontSize: type.small,
    fontWeight: "800",
  },
  hiddenNote: {
    color: colors.mist400,
    fontSize: type.caption,
    lineHeight: 18,
  },
  hiddenRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.sm,
    paddingVertical: spacing.xs,
  },
  hiddenBookTitle: {
    flex: 1,
    color: colors.mist100,
    fontSize: type.small,
  },
  restore: {
    flexDirection: "row",
    alignItems: "center",
    gap: 4,
    paddingHorizontal: spacing.sm,
    paddingVertical: 6,
    borderRadius: 999,
    backgroundColor: colors.ink800,
  },
  restoreText: {
    color: colors.mint300,
    fontSize: type.caption,
    fontWeight: "700",
  },
});
