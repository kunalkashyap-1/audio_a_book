import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "expo-router";
import { BookOpen, Search, Sparkles, Upload, X } from "lucide-react-native";
import { useMemo, useState } from "react";
import {
  ActivityIndicator,
  Alert,
  FlatList,
  Image,
  Pressable,
  RefreshControl,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from "react-native";
import type { BookSummary, CatalogueResult } from "@aab/contracts";

import { api, messageOf, API_BASE } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import { BookCard } from "@/components/BookCard";
import { EmptyState } from "@/components/EmptyState";
import { Header } from "@/components/Header";
import { Screen } from "@/components/Screen";
import { colors, radius, spacing, type } from "@/theme/tokens";

type Filter = "all" | "public" | "shelf" | "processing";

const FILTERS: { id: Filter; label: string }[] = [
  { id: "all", label: "All" },
  { id: "public", label: "Public domain" },
  { id: "shelf", label: "On your shelf" },
  { id: "processing", label: "Preparing" },
];

function matchesFilter(book: BookSummary, filter: Filter, shelf: Set<string>): boolean {
  switch (filter) {
    case "public":
      return book.rights_basis.startsWith("public_domain");
    case "shelf":
      return shelf.has(book.id);
    case "processing":
      return book.status !== "ready";
    default:
      return true;
  }
}

export default function BrowseScreen() {
  const router = useRouter();
  const queryClient = useQueryClient();
  const { user } = useAuth();
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const [sourceQuery, setSourceQuery] = useState("");
  const [sourceResults, setSourceResults] = useState<CatalogueResult[]>([]);
  const [sourceBusy, setSourceBusy] = useState(false);
  const [importing, setImporting] = useState("");

  const health = useQuery({
    queryKey: ["health"],
    queryFn: api.health,
    refetchInterval: 15_000,
  });
  const books = useQuery({ queryKey: ["books"], queryFn: () => api.books() });
  const highlights = useQuery({
    queryKey: ["highlights"],
    queryFn: api.catalogueHighlights,
  });
  const library = useQuery({
    queryKey: ["library"],
    queryFn: api.library,
    enabled: Boolean(user),
  });

  const shelfIds = useMemo(
    () => new Set((library.data?.items ?? []).map((item) => item.id)),
    [library.data],
  );

  const hide = useMutation({
    mutationFn: (workId: string) => api.hideBook(workId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["books"] });
      void queryClient.invalidateQueries({ queryKey: ["library"] });
      void queryClient.invalidateQueries({ queryKey: ["hidden"] });
    },
    onError: (err) => Alert.alert("Couldn’t delete book", messageOf(err)),
  });

  const confirmHide = (book: BookSummary) => {
    if (!user) {
      router.push("/login");
      return;
    }
    Alert.alert(
      "Delete this book?",
      `“${book.title}” will be deleted from your library and Browse. You can restore it later from your Library.`,
      [
        { text: "Cancel", style: "cancel" },
        {
          text: "Delete",
          style: "destructive",
          onPress: () => hide.mutate(book.id),
        },
      ],
    );
  };

  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return (books.data?.items ?? []).filter((book) => {
      if (!matchesFilter(book, filter, shelfIds)) return false;
      if (!needle) return true;
      return `${book.title} ${book.author ?? ""} ${book.description ?? ""}`
        .toLowerCase()
        .includes(needle);
    });
  }, [books.data, filter, query, shelfIds]);

  const shelf = useMemo(
    () => (books.data?.items ?? []).filter((book) => shelfIds.has(book.id)).slice(0, 8),
    [books.data, shelfIds],
  );

  const uploads = useMemo(
    () => (books.data?.items ?? []).filter((book) => book.mine).slice(0, 8),
    [books.data],
  );

  const latest = useMemo(
    () => (books.data?.items ?? []).slice(0, 8),
    [books.data],
  );

  const searchSources = async () => {
    const term = sourceQuery.trim();
    if (!term) return;
    setSourceBusy(true);
    try {
      setSourceResults((await api.catalogueSearch(term)).results);
    } catch (err) {
      Alert.alert("Couldn’t search public sources", messageOf(err));
    } finally {
      setSourceBusy(false);
    }
  };

  const importSource = async (result: CatalogueResult) => {
    setImporting(result.identifier);
    try {
      await api.importCatalogue(result.source, result.identifier, {
        title: result.title,
        author: result.author,
        language: result.language,
      });
      Alert.alert(
        "Importing",
        `“${result.title}” is being added. It will appear in Browse shortly.`,
      );
      setTimeout(() => {
        void queryClient.invalidateQueries({ queryKey: ["books"] });
        void queryClient.invalidateQueries({ queryKey: ["library"] });
      }, 1500);
    } catch (err) {
      Alert.alert("Couldn’t import book", messageOf(err));
    } finally {
      setImporting("");
    }
  };

  const status = health.data
    ? health.data.status === "ok"
      ? "Ready"
      : "Limited"
    : health.isError
      ? "Offline"
      : "Connecting…";

  const openBook = (id: string) => {
    router.push({ pathname: "/book/[id]", params: { id } });
  };

  const header = (
    <View style={styles.headerBlock}>
      <Header
        status={status}
        right={
          <View style={styles.headerActions}>
            <Pressable
              onPress={() => router.push(user ? "/upload" : "/login")}
              style={styles.avatar}
              accessibilityRole="button"
              accessibilityLabel="Upload a book"
            >
              <Upload color={colors.mist100} size={16} />
            </Pressable>
            <Pressable
              onPress={() => router.push("/settings")}
              style={styles.avatar}
              accessibilityRole="button"
              accessibilityLabel="Account settings"
            >
              <Text style={styles.avatarText}>
                {(user?.email?.[0] ?? "?").toUpperCase()}
              </Text>
            </Pressable>
          </View>
        }
      />

      <Text style={styles.eyebrow}>
        {books.data?.total
          ? `${books.data.total} ${books.data.total === 1 ? "title" : "titles"}`
          : "Your catalogue"}
      </Text>
      <Text style={styles.hero}>Browse</Text>
      <Text style={styles.subtitle}>
        Public-domain books and your own uploads, turned into full-cast audiobooks.
      </Text>

      <View style={styles.searchWrap}>
        <Search color={colors.mist500} size={17} style={styles.searchIcon} />
        <TextInput
          value={query}
          onChangeText={setQuery}
          placeholder="Search title, author…"
          placeholderTextColor={colors.mist500}
          style={styles.searchInput}
          autoCorrect={false}
          returnKeyType="search"
          accessibilityLabel="Search the catalogue"
        />
        {query ? (
          <Pressable onPress={() => setQuery("")} hitSlop={8} accessibilityLabel="Clear search">
            <X color={colors.mist400} size={16} />
          </Pressable>
        ) : null}
      </View>

      <View style={styles.filters}>
        {FILTERS.map((item) => {
          const active = filter === item.id;
          return (
            <Pressable
              key={item.id}
              onPress={() => setFilter(item.id)}
              style={[styles.chip, active && styles.chipActive]}
              accessibilityRole="button"
              accessibilityState={{ selected: active }}
            >
              <Text style={[styles.chipText, active && styles.chipTextActive]}>
                {item.label}
              </Text>
            </Pressable>
          );
        })}
      </View>

      {shelf.length > 0 && filter === "all" && !query.trim() ? (
        <View style={styles.shelf}>
          <View style={styles.sectionTitleRow}>
            <Sparkles color={colors.mint400} size={18} />
            <Text style={styles.sectionTitle}>Jump back in</Text>
          </View>
          <ScrollView
            horizontal
            showsHorizontalScrollIndicator={false}
            contentContainerStyle={styles.rail}
          >
            {shelf.map((book) => (
              <View key={book.id} style={styles.railCard}>
                <BookCard book={book} inLibrary onOpen={() => openBook(book.id)} />
              </View>
            ))}
          </ScrollView>
        </View>
      ) : null}
      {uploads.length > 0 && filter === "all" && !query.trim() ? (
        <View style={styles.shelf}>
          <View style={styles.sectionTitleRow}>
            <Upload color={colors.mint400} size={18} />
            <Text style={styles.sectionTitle}>Your uploads</Text>
          </View>
          <ScrollView
            horizontal
            showsHorizontalScrollIndicator={false}
            contentContainerStyle={styles.rail}
          >
            {uploads.map((book) => (
              <View key={book.id} style={styles.railCard}>
                <BookCard
                  book={book}
                  inLibrary={shelfIds.has(book.id)}
                  onOpen={() => openBook(book.id)}
                />
              </View>
            ))}
          </ScrollView>
        </View>
      ) : null}

      {latest.length > 0 && filter === "all" && !query.trim() ? (
        <View style={styles.shelf}>
          <View style={styles.sectionTitleRow}>
            <Sparkles color={colors.mint400} size={18} />
            <Text style={styles.sectionTitle}>Latest additions</Text>
          </View>
          <ScrollView
            horizontal
            showsHorizontalScrollIndicator={false}
            contentContainerStyle={styles.rail}
          >
            {latest.map((book) => (
              <View key={book.id} style={styles.railCard}>
                <BookCard
                  book={book}
                  inLibrary={shelfIds.has(book.id)}
                  onOpen={() => openBook(book.id)}
                />
              </View>
            ))}
          </ScrollView>
        </View>
      ) : null}

      <View style={styles.sources}>
        <View style={styles.sectionTitleRow}>
          <BookOpen color={colors.mint400} size={18} />
          <Text style={styles.sectionTitle}>Public sources</Text>
        </View>
        <Text style={styles.sourceHint}>
          Books in this library are ready to listen. Internet results come from Project
          Gutenberg, Open Library and the Internet Archive and are imported first.
        </Text>
        {[
          ...(highlights.data?.hot ?? []).slice(0, 2).map((result) => ({ result, label: "Hot" })),
          ...(highlights.data?.trending ?? []).slice(0, 2).map((result) => ({ result, label: "Trending" })),
        ].map(({ result, label }) => (
          <View key={`${label}:${result.source}:${result.identifier}`} style={styles.sourceRow}>
              {result.cover_url ? (
                <Image
                  source={{
                    uri: result.cover_url.startsWith("/")
                      ? `${API_BASE}${result.cover_url}`
                      : result.cover_url,
                  }}
                  style={styles.sourceCover}
                  accessibilityLabel=""
                />
              ) : null}
            <View style={styles.sourceText}>
              <Text numberOfLines={1} style={styles.sourceTitle}>
                {result.title}
              </Text>
              <Text numberOfLines={1} style={styles.sourceMeta}>
                {label} · {result.source_name} · {result.author || "Unknown author"}
              </Text>
              {result.description ? (
                <Text numberOfLines={2} style={styles.sourceMeta}>
                  {result.description}
                </Text>
              ) : null}
            </View>
            <Pressable
              onPress={() => void importSource(result)}
              disabled={importing === result.identifier}
              style={styles.sourceImport}
              accessibilityRole="button"
              accessibilityLabel={`Import ${result.title}`}
            >
              {importing === result.identifier ? (
                <ActivityIndicator color={colors.ink950} size="small" />
              ) : (
                <Text style={styles.sourceImportText}>Import</Text>
              )}
            </Pressable>
          </View>
        ))}
        <View style={styles.searchWrap}>
          <Search color={colors.mist500} size={17} style={styles.searchIcon} />
          <TextInput
            value={sourceQuery}
            onChangeText={setSourceQuery}
            placeholder="Search public book sources…"
            placeholderTextColor={colors.mist500}
            style={styles.searchInput}
            autoCorrect={false}
            returnKeyType="search"
            onSubmitEditing={() => void searchSources()}
            accessibilityLabel="Search public book sources"
          />
          <Pressable
            onPress={() => void searchSources()}
            disabled={sourceBusy || !sourceQuery.trim()}
            hitSlop={8}
            accessibilityRole="button"
            accessibilityLabel="Search public sources"
          >
            {sourceBusy ? (
              <ActivityIndicator color={colors.mint400} size="small" />
            ) : (
              <Text style={styles.sourceGo}>Go</Text>
            )}
          </Pressable>
        </View>
        {sourceResults.slice(0, 5).map((result) => (
          <View key={`${result.source}:${result.identifier}`} style={styles.sourceRow}>
            <View style={styles.sourceText}>
              <Text numberOfLines={1} style={styles.sourceTitle}>
                {result.title}
              </Text>
              <Text numberOfLines={1} style={styles.sourceMeta}>
                {result.source_name} · {result.author || "Unknown author"}
              </Text>
            </View>
            <Pressable
              onPress={() => void importSource(result)}
              disabled={importing === result.identifier}
              style={styles.sourceImport}
              accessibilityRole="button"
              accessibilityLabel={`Import ${result.title}`}
            >
              {importing === result.identifier ? (
                <ActivityIndicator color={colors.ink950} size="small" />
              ) : (
                <Text style={styles.sourceImportText}>Import</Text>
              )}
            </Pressable>
          </View>
        ))}
      </View>
    </View>
  );

  return (
    <Screen>
      <FlatList
        data={filtered}
        keyExtractor={(book) => book.id}
        numColumns={2}
        columnWrapperStyle={styles.row}
        contentContainerStyle={styles.list}
        ListHeaderComponent={header}
        renderItem={({ item }) => (
          <BookCard
            book={item}
            inLibrary={shelfIds.has(item.id)}
            onOpen={() => openBook(item.id)}
            onPlay={() => openBook(item.id)}
            onDelete={() => confirmHide(item)}
          />
        )}
        ListEmptyComponent={
          books.isLoading ? (
            <View style={styles.loading}>
              <ActivityIndicator color={colors.mint400} />
              <Text style={styles.loadingText}>Loading catalogue…</Text>
            </View>
          ) : books.isError ? (
            <EmptyState
              icon={BookOpen}
              title="The catalogue is unreachable"
              body={messageOf(books.error)}
              action="Retry"
              onAction={() => void books.refetch()}
            />
          ) : (
            <EmptyState
              icon={BookOpen}
              title={query || filter !== "all" ? "No matches" : "No books yet"}
              body={
                query || filter !== "all"
                  ? "Try a different search or filter."
                  : "Upload a book from the web app and it will appear here."
              }
            />
          )
        }
        refreshControl={
          <RefreshControl
            refreshing={books.isRefetching}
            onRefresh={() => {
              void books.refetch();
              void library.refetch();
            }}
            tintColor={colors.mint400}
          />
        }
      />
    </Screen>
  );
}

const styles = StyleSheet.create({
  list: {
    paddingBottom: spacing.xxl,
  },
  row: {
    gap: spacing.md,
    marginBottom: spacing.md,
  },
  headerBlock: {
    gap: spacing.sm,
  },
  avatar: {
    width: 34,
    height: 34,
    borderRadius: 17,
    backgroundColor: colors.ink800,
    alignItems: "center",
    justifyContent: "center",
  },
  headerActions: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.sm,
  },
  avatarText: {
    color: colors.mist100,
    fontWeight: "800",
    fontSize: 14,
  },
  eyebrow: {
    color: colors.mist400,
    fontSize: type.caption,
    fontWeight: "700",
    letterSpacing: 1.6,
    textTransform: "uppercase",
    marginTop: spacing.md,
  },
  hero: {
    color: colors.mist100,
    fontSize: type.hero,
    fontWeight: "900",
    letterSpacing: -0.8,
  },
  subtitle: {
    color: colors.mist400,
    fontSize: type.small,
    lineHeight: 20,
    marginBottom: spacing.sm,
  },
  searchWrap: {
    flexDirection: "row",
    alignItems: "center",
    backgroundColor: colors.ink850,
    borderRadius: radius.pill,
    paddingHorizontal: spacing.md,
    height: 44,
    gap: spacing.sm,
    marginTop: spacing.sm,
  },
  searchIcon: {
    marginLeft: 2,
  },
  searchInput: {
    flex: 1,
    color: colors.mist100,
    fontSize: type.body,
    paddingVertical: 0,
  },
  filters: {
    flexDirection: "row",
    flexWrap: "wrap",
    gap: spacing.sm,
    marginTop: spacing.sm,
  },
  chip: {
    backgroundColor: colors.ink850,
    borderRadius: radius.pill,
    paddingHorizontal: 13,
    paddingVertical: 6,
  },
  chipActive: {
    backgroundColor: colors.mist100,
  },
  chipText: {
    color: colors.mist300,
    fontSize: type.caption,
    fontWeight: "700",
  },
  chipTextActive: {
    color: colors.ink950,
  },
  shelf: {
    marginTop: spacing.lg,
  },
  sectionTitleRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.sm,
    marginBottom: spacing.md,
  },
  sectionTitle: {
    color: colors.mist100,
    fontSize: type.section,
    fontWeight: "800",
  },
  rail: {
    gap: spacing.md,
    paddingRight: spacing.lg,
  },
  railCard: {
    width: 156,
  },
  sources: {
    marginTop: spacing.lg,
    gap: spacing.sm,
  },
  sourceHint: {
    color: colors.mist500,
    fontSize: type.caption,
    lineHeight: 18,
  },
  sourceGo: {
    color: colors.mint300,
    fontSize: type.small,
    fontWeight: "800",
  },
  sourceRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.md,
    backgroundColor: colors.ink900,
    borderRadius: radius.md,
    padding: spacing.sm,
  },
  sourceText: {
    flex: 1,
  },
  sourceCover: {
    width: 36,
    height: 52,
    borderRadius: radius.sm,
    backgroundColor: colors.ink850,
  },
  sourceTitle: {
    color: colors.mist100,
    fontSize: type.small,
    fontWeight: "700",
  },
  sourceMeta: {
    color: colors.mist500,
    fontSize: type.caption,
    marginTop: 2,
  },
  sourceImport: {
    backgroundColor: colors.mint400,
    borderRadius: radius.pill,
    paddingHorizontal: spacing.md,
    paddingVertical: 6,
    minWidth: 64,
    alignItems: "center",
  },
  sourceImportText: {
    color: colors.ink950,
    fontSize: type.caption,
    fontWeight: "800",
  },
  loading: {
    alignItems: "center",
    gap: spacing.sm,
    paddingVertical: 48,
  },
  loadingText: {
    color: colors.mist400,
    fontSize: type.small,
  },
});
