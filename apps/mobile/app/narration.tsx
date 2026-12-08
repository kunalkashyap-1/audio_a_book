import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "expo-router";
import {
  ArrowLeft,
  CheckCircle2,
  RefreshCw,
  Sparkles,
  Trash2,
} from "lucide-react-native";
import { useEffect, useState } from "react";
import {
  ActivityIndicator,
  Alert,
  KeyboardAvoidingView,
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from "react-native";
import type { UserLLMConfigSet, UserLLMStatus } from "@aab/contracts";

import { api, messageOf } from "@/api/client";
import { timeUntil } from "@/lib/format";
import { Screen } from "@/components/Screen";
import { colors, radius, spacing, type } from "@/theme/tokens";

const KINDS = [
  { value: "openai_compatible", label: "OpenAI-compatible" },
  { value: "ollama", label: "Ollama" },
] as const;

type Draft = {
  kind: UserLLMConfigSet["kind"];
  base_url: string;
  model: string;
  api_key: string;
  timeout_s: string;
  max_tokens: string;
};

const EMPTY: Draft = {
  kind: "openai_compatible",
  base_url: "",
  model: "",
  api_key: "",
  timeout_s: "90",
  max_tokens: "1200",
};

function draftFrom(status: UserLLMStatus | undefined): Draft {
  const config = status?.config;
  if (!config) return EMPTY;
  return {
    kind: config.kind === "ollama" ? "ollama" : "openai_compatible",
    base_url: config.base_url,
    model: config.model,
    api_key: "",
    timeout_s: String(config.timeout_s),
    max_tokens: String(config.max_tokens),
  };
}

export default function NarrationScreen() {
  const router = useRouter();
  const queryClient = useQueryClient();
  const statusQuery = useQuery({ queryKey: ["llm"], queryFn: api.llmStatus });

  const [draft, setDraft] = useState<Draft>(EMPTY);
  const [editing, setEditing] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [hydrated, setHydrated] = useState(false);

  useEffect(() => {
    if (hydrated || !statusQuery.data) return;
    setDraft(draftFrom(statusQuery.data));
    setHydrated(true);
  }, [hydrated, statusQuery.data]);

  const save = useMutation({
    mutationFn: () => {
      if (!draft.base_url.trim() || !draft.model.trim()) {
        throw new Error("Enter the address and model for your provider.");
      }
      const payload: UserLLMConfigSet = {
        kind: draft.kind,
        base_url: draft.base_url.trim(),
        model: draft.model.trim(),
        api_key: draft.api_key.trim() ? draft.api_key.trim() : null,
        timeout_s: Number(draft.timeout_s) || 90,
        max_tokens: Number(draft.max_tokens) || 1200,
        context_window: null,
      };
      return api.saveLlmConfig(payload);
    },
    onSuccess: (status) => {
      queryClient.setQueryData(["llm"], status);
      setDraft(draftFrom(status));
      setEditing(false);
      setError("");
      setNotice("Your provider is saved. New books you prepare will use it.");
    },
    onError: (err) => setError(messageOf(err)),
  });

  const probe = useMutation({
    mutationFn: api.probeLlmConfig,
    onSuccess: (result) => {
      setError(result.ok ? "" : result.error || "We couldn’t reach that provider.");
      setNotice(
        result.ok
          ? result.latency_ms
            ? `Connection works (${result.latency_ms} ms).`
            : "Connection works."
          : "",
      );
    },
    onError: (err) => setError(messageOf(err)),
  });

  const remove = useMutation({
    mutationFn: api.deleteLlmConfig,
    onSuccess: (status) => {
      queryClient.setQueryData(["llm"], status);
      setDraft(EMPTY);
      setEditing(false);
      setError("");
      setNotice("Your provider was removed.");
    },
    onError: (err) => setError(messageOf(err)),
  });

  const status = statusQuery.data;
  const configured = Boolean(status?.configured);
  const showForm = !configured || editing;
  const busy = save.isPending || remove.isPending;

  const confirmRemove = () => {
    const shared = status?.shared_access;
    Alert.alert(
      shared ? "Use the shared model?" : "Remove your provider?",
      shared
        ? "Your provider will be removed and books you prepare will use the shared model instead."
        : "Your provider will be removed. Shared access is off, so add a provider again before preparing books.",
      [
        { text: "Cancel", style: "cancel" },
        {
          text: "Remove",
          style: "destructive",
          onPress: () => {
            setNotice("");
            remove.mutate();
          },
        },
      ],
    );
  };

  return (
    <Screen>
      <KeyboardAvoidingView
        style={styles.flex}
        behavior={Platform.OS === "ios" ? "padding" : undefined}
      >
        <ScrollView contentContainerStyle={styles.content} keyboardShouldPersistTaps="handled">
          <View style={styles.topBar}>
            <Pressable
              onPress={() => (router.canGoBack() ? router.back() : router.replace("/"))}
              style={styles.iconButton}
              accessibilityRole="button"
              accessibilityLabel="Go back"
            >
              <ArrowLeft color={colors.mist300} size={22} />
            </Pressable>
            <Text style={styles.topLabel}>Narration AI</Text>
            <View style={styles.iconButton} />
          </View>

          <View style={styles.eyebrowRow}>
            <Sparkles color={colors.mint400} size={15} />
            <Text style={styles.eyebrow}>Preferences</Text>
          </View>
          <Text style={styles.hero}>Narration AI</Text>
          <Text style={styles.subtitle}>
            Choose which AI prepares chapters, voices and narration for the books you add.
          </Text>

          {statusQuery.isLoading ? (
            <View style={styles.loading}>
              <ActivityIndicator color={colors.mint400} />
              <Text style={styles.loadingText}>Loading your settings…</Text>
            </View>
          ) : statusQuery.isError ? (
            <View style={styles.card}>
              <Text style={styles.error}>{messageOf(statusQuery.error)}</Text>
              <Pressable
                onPress={() => void statusQuery.refetch()}
                style={styles.secondaryButton}
                accessibilityRole="button"
              >
                <RefreshCw color={colors.mist100} size={16} />
                <Text style={styles.secondaryText}>Try again</Text>
              </Pressable>
            </View>
          ) : (
            <>
              <View style={styles.card}>
                <Text style={styles.cardHeading}>Current setup</Text>
                {configured && status?.config ? (
                  <>
                    <View style={styles.currentRow}>
                      <CheckCircle2 color={colors.mint300} size={17} />
                      <Text style={styles.currentTitle}>Using your own provider</Text>
                    </View>
                    <Text style={styles.secondary}>
                      {status.config.kind === "ollama" ? "Ollama" : "OpenAI-compatible"} ·{" "}
                      {status.config.model}
                    </Text>
                    <Text style={styles.meta}>{status.config.base_url}</Text>
                    <Text style={styles.meta}>
                      {status.config.has_key
                        ? `API key saved (${status.config.key_hint ?? "set"})`
                        : "No API key saved"}
                    </Text>
                  </>
                ) : status?.shared_access ? (
                  <Text style={styles.secondary}>
                    Using the shared model
                    {status.shared_model ? ` · ${status.shared_model}` : ""}.
                  </Text>
                ) : (
                  <View style={styles.warning}>
                    <Text style={styles.warningTitle}>Add a provider to prepare books.</Text>
                    <Text style={styles.warningText}>
                      Shared access is turned off for this library. Add your own provider below
                      to prepare chapters and narration.
                    </Text>
                  </View>
                )}

                {status?.quota?.own_provider ? (
                  <Text style={styles.meta}>
                    Your own provider has no shared-model limits.
                  </Text>
                ) : status?.quota?.applies ? (
                  <View style={styles.quota}>
                    <Text style={styles.quotaTitle}>Shared model allowance</Text>
                    <Text style={styles.meta}>
                      Books this week: {status.quota.books_used} of{" "}
                      {status.quota.book_limit}
                      {status.quota.book_resets_at
                        ? ` · resets in ${timeUntil(status.quota.book_resets_at)}`
                        : ""}
                    </Text>
                    <Text style={styles.meta}>
                      Chapters today: {status.quota.chapters_used} of{" "}
                      {status.quota.chapter_limit}
                      {status.quota.chapter_resets_at
                        ? ` · resets in ${timeUntil(status.quota.chapter_resets_at)}`
                        : ""}
                    </Text>
                    <Text style={styles.meta}>
                      Add your own provider to remove these limits.
                    </Text>
                  </View>
                ) : null}

                <View style={styles.rowButtons}>
                  {configured && !editing ? (
                    <Pressable
                      onPress={() => {
                        setEditing(true);
                        setNotice("");
                        setError("");
                      }}
                      style={styles.secondaryButton}
                      accessibilityRole="button"
                    >
                      <Text style={styles.secondaryText}>Change provider</Text>
                    </Pressable>
                  ) : null}
                  {configured ? (
                    <Pressable
                      onPress={() => {
                        setNotice("");
                        setError("");
                        probe.mutate();
                      }}
                      disabled={probe.isPending}
                      style={[styles.secondaryButton, probe.isPending && styles.disabled]}
                      accessibilityRole="button"
                    >
                      {probe.isPending ? (
                        <ActivityIndicator color={colors.mist100} size="small" />
                      ) : (
                        <RefreshCw color={colors.mist100} size={16} />
                      )}
                      <Text style={styles.secondaryText}>Test connection</Text>
                    </Pressable>
                  ) : null}
                  {configured ? (
                    <Pressable
                      onPress={confirmRemove}
                      disabled={busy}
                      style={[styles.secondaryButton, busy && styles.disabled]}
                      accessibilityRole="button"
                    >
                      <Trash2 color={colors.rose400} size={16} />
                      <Text style={[styles.secondaryText, styles.danger]}>
                        {status?.shared_access ? "Use shared model" : "Remove provider"}
                      </Text>
                    </Pressable>
                  ) : null}
                </View>

                {notice ? <Text style={styles.notice}>{notice}</Text> : null}
                {error ? <Text style={styles.error}>{error}</Text> : null}
              </View>

              {showForm ? (
                <View style={styles.form}>
                  <View>
                    <Text style={styles.cardHeading}>
                      {configured ? "Your provider" : "Add your own provider"}
                    </Text>
                    <Text style={styles.secondary}>
                      It is used only for the books you add. Your API key is stored securely and
                      never shown again.
                    </Text>
                  </View>

                  <Text style={styles.label}>Provider type</Text>
                  <View style={styles.chips}>
                    {KINDS.map((option) => {
                      const active = draft.kind === option.value;
                      return (
                        <Pressable
                          key={option.value}
                          onPress={() => setDraft({ ...draft, kind: option.value })}
                          style={[styles.chip, active && styles.chipActive]}
                          accessibilityRole="button"
                          accessibilityState={{ selected: active }}
                        >
                          <Text style={[styles.chipText, active && styles.chipTextActive]}>
                            {option.label}
                          </Text>
                        </Pressable>
                      );
                    })}
                  </View>

                  <Text style={styles.label}>Address</Text>
                  <TextInput
                    value={draft.base_url}
                    onChangeText={(value) => setDraft({ ...draft, base_url: value })}
                    placeholder="https://api.example.com/v1"
                    placeholderTextColor={colors.mist500}
                    autoCapitalize="none"
                    autoCorrect={false}
                    keyboardType="url"
                    style={styles.input}
                    accessibilityLabel="Provider address"
                  />

                  <Text style={styles.label}>Model</Text>
                  <TextInput
                    value={draft.model}
                    onChangeText={(value) => setDraft({ ...draft, model: value })}
                    placeholder="Model name"
                    placeholderTextColor={colors.mist500}
                    autoCapitalize="none"
                    autoCorrect={false}
                    style={styles.input}
                    accessibilityLabel="Model name"
                  />

                  <Text style={styles.label}>
                    {configured ? "API key (leave blank to keep the saved key)" : "API key"}
                  </Text>
                  <TextInput
                    value={draft.api_key}
                    onChangeText={(value) => setDraft({ ...draft, api_key: value })}
                    placeholder={configured ? "Saved key" : "Optional"}
                    placeholderTextColor={colors.mist500}
                    autoCapitalize="none"
                    autoCorrect={false}
                    secureTextEntry
                    style={styles.input}
                    accessibilityLabel="API key"
                  />

                  <View style={styles.row}>
                    <View style={styles.flex}>
                      <Text style={styles.label}>Wait time (seconds)</Text>
                      <TextInput
                        value={draft.timeout_s}
                        onChangeText={(value) => setDraft({ ...draft, timeout_s: value })}
                        keyboardType="number-pad"
                        style={styles.input}
                        accessibilityLabel="Wait time in seconds"
                      />
                    </View>
                    <View style={styles.flex}>
                      <Text style={styles.label}>Longest reply</Text>
                      <TextInput
                        value={draft.max_tokens}
                        onChangeText={(value) => setDraft({ ...draft, max_tokens: value })}
                        keyboardType="number-pad"
                        style={styles.input}
                        accessibilityLabel="Longest reply in tokens"
                      />
                    </View>
                  </View>

                  <Pressable
                    onPress={() => {
                      setNotice("");
                      setError("");
                      save.mutate();
                    }}
                    disabled={save.isPending}
                    style={[styles.primaryButton, save.isPending && styles.disabled]}
                    accessibilityRole="button"
                  >
                    {save.isPending ? (
                      <ActivityIndicator color={colors.ink950} />
                    ) : (
                      <Text style={styles.primaryText}>Save provider</Text>
                    )}
                  </Pressable>
                  {configured ? (
                    <Pressable
                      onPress={() => {
                        setEditing(false);
                        setDraft(draftFrom(status));
                        setError("");
                      }}
                      disabled={save.isPending}
                      style={styles.cancel}
                      accessibilityRole="button"
                    >
                      <Text style={styles.cancelText}>Cancel</Text>
                    </Pressable>
                  ) : null}
                </View>
              ) : null}
            </>
          )}
        </ScrollView>
      </KeyboardAvoidingView>
    </Screen>
  );
}

const styles = StyleSheet.create({
  flex: { flex: 1 },
  content: {
    paddingBottom: spacing.xxl,
  },
  topBar: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    paddingVertical: spacing.sm,
  },
  iconButton: {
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
  eyebrowRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.sm,
    marginTop: spacing.md,
  },
  eyebrow: {
    color: colors.mint400,
    fontSize: type.caption,
    fontWeight: "800",
    letterSpacing: 1.6,
    textTransform: "uppercase",
  },
  hero: {
    color: colors.mist100,
    fontSize: 30,
    fontWeight: "900",
    letterSpacing: -0.8,
    marginTop: spacing.xs,
  },
  subtitle: {
    color: colors.mist400,
    fontSize: type.small,
    lineHeight: 20,
    marginTop: spacing.xs,
  },
  loading: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.sm,
    marginTop: spacing.xl,
  },
  loadingText: {
    color: colors.mist400,
    fontSize: type.small,
  },
  card: {
    backgroundColor: colors.ink900,
    borderRadius: radius.lg,
    padding: spacing.lg,
    gap: spacing.sm,
    marginTop: spacing.lg,
  },
  form: {
    backgroundColor: colors.ink900,
    borderRadius: radius.lg,
    padding: spacing.lg,
    gap: spacing.sm,
    marginTop: spacing.md,
  },
  cardHeading: {
    color: colors.mist100,
    fontSize: type.body,
    fontWeight: "800",
  },
  currentRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.sm,
  },
  currentTitle: {
    color: colors.mint300,
    fontSize: type.body,
    fontWeight: "700",
  },
  secondary: {
    color: colors.mist400,
    fontSize: type.small,
    lineHeight: 20,
  },
  meta: {
    color: colors.mist500,
    fontSize: type.caption,
  },
  quota: {
    borderWidth: 1,
    borderColor: colors.ink700,
    backgroundColor: colors.ink850,
    borderRadius: radius.md,
    padding: spacing.md,
    gap: spacing.xs,
  },
  quotaTitle: {
    color: colors.mist300,
    fontSize: type.caption,
    fontWeight: "800",
  },
  warning: {
    borderWidth: 1,
    borderColor: "rgba(255, 164, 43, 0.4)",
    backgroundColor: "rgba(255, 164, 43, 0.06)",
    borderRadius: radius.md,
    padding: spacing.md,
    gap: spacing.xs,
  },
  warningTitle: {
    color: colors.amber200,
    fontSize: type.small,
    fontWeight: "800",
  },
  warningText: {
    color: colors.amber200,
    fontSize: type.caption,
    lineHeight: 17,
    opacity: 0.85,
  },
  rowButtons: {
    flexDirection: "row",
    flexWrap: "wrap",
    gap: spacing.sm,
    marginTop: spacing.xs,
  },
  row: {
    flexDirection: "row",
    gap: spacing.sm,
  },
  secondaryButton: {
    flexDirection: "row",
    alignItems: "center",
    gap: 6,
    minHeight: 40,
    paddingHorizontal: spacing.md,
    borderRadius: radius.pill,
    borderWidth: 1,
    borderColor: colors.ink700,
  },
  secondaryText: {
    color: colors.mist100,
    fontSize: type.small,
    fontWeight: "700",
  },
  danger: {
    color: colors.rose400,
  },
  notice: {
    color: colors.mint300,
    fontSize: type.small,
    lineHeight: 19,
  },
  error: {
    color: colors.rose400,
    fontSize: type.small,
    lineHeight: 19,
  },
  label: {
    color: colors.mist300,
    fontSize: type.caption,
    fontWeight: "700",
    letterSpacing: 0.8,
    textTransform: "uppercase",
    marginTop: spacing.sm,
  },
  input: {
    backgroundColor: colors.ink850,
    borderWidth: 1,
    borderColor: colors.ink800,
    borderRadius: radius.md,
    paddingHorizontal: spacing.md,
    paddingVertical: 12,
    color: colors.mist100,
    fontSize: type.body,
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
    paddingHorizontal: 12,
    paddingVertical: 7,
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
  primaryButton: {
    minHeight: 48,
    borderRadius: radius.pill,
    backgroundColor: colors.mint400,
    alignItems: "center",
    justifyContent: "center",
    marginTop: spacing.md,
  },
  primaryText: {
    color: colors.ink950,
    fontSize: type.body,
    fontWeight: "800",
  },
  cancel: {
    alignItems: "center",
    paddingVertical: spacing.sm,
  },
  cancelText: {
    color: colors.mist400,
    fontSize: type.small,
    fontWeight: "700",
  },
  disabled: {
    opacity: 0.55,
  },
});
