import * as DocumentPicker from "expo-document-picker";
import { useQueryClient } from "@tanstack/react-query";
import { useRouter } from "expo-router";
import { ArrowLeft, FileText, Upload } from "lucide-react-native";
import { useState } from "react";
import {
  ActivityIndicator,
  Image,
  KeyboardAvoidingView,
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from "react-native";
import type { BookMetadataPreview } from "@aab/contracts";

import { api, messageOf } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import { EmptyState } from "@/components/EmptyState";
import { Screen } from "@/components/Screen";
import { colors, radius, spacing, type } from "@/theme/tokens";

const LANGUAGES = [
  { value: "en", label: "English" },
  { value: "es", label: "Spanish" },
  { value: "fr", label: "French" },
  { value: "de", label: "German" },
  { value: "it", label: "Italian" },
  { value: "pt", label: "Portuguese" },
  { value: "nl", label: "Dutch" },
  { value: "pl", label: "Polish" },
  { value: "ru", label: "Russian" },
  { value: "uk", label: "Ukrainian" },
  { value: "tr", label: "Turkish" },
  { value: "ar", label: "Arabic" },
  { value: "hi", label: "Hindi" },
  { value: "sa", label: "Sanskrit" },
  { value: "ja", label: "Japanese" },
  { value: "zh", label: "Chinese" },
  { value: "ko", label: "Korean" },
  { value: "vi", label: "Vietnamese" },
  { value: "id", label: "Indonesian" },
  { value: "sv", label: "Swedish" },
  { value: "da", label: "Danish" },
  { value: "fi", label: "Finnish" },
  { value: "no", label: "Norwegian" },
  { value: "cs", label: "Czech" },
  { value: "ro", label: "Romanian" },
  { value: "hu", label: "Hungarian" },
  { value: "el", label: "Greek" },
  { value: "he", label: "Hebrew" },
  { value: "th", label: "Thai" },
];

const RIGHTS = [
  { value: "public_domain_us", label: "Public domain (US)" },
  { value: "user_owned", label: "I own the rights" },
  { value: "unknown", label: "Unknown / private" },
];

const ACCEPTED = [
  "text/plain",
  "text/markdown",
  "text/html",
  "application/epub+zip",
  "application/pdf",
  "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
];

type Picked = { uri: string; name: string; mimeType: string; size?: number };

/** `my_great_book.pdf` → "My Great Book", matching the server's filename fallback. */
function titleFromFilename(name: string): string {
  const stem = name.replace(/\.[^.]+$/, "").replace(/[_-]+/g, " ").trim();
  return stem.replace(/\b\w/g, (letter) => letter.toUpperCase()) || "Untitled";
}

export default function UploadScreen() {
  const router = useRouter();
  const queryClient = useQueryClient();
  const { user } = useAuth();

  const [file, setFile] = useState<Picked | null>(null);
  const [title, setTitle] = useState("");
  const [author, setAuthor] = useState("");
  const [series, setSeries] = useState("");
  const [seriesPosition, setSeriesPosition] = useState("");
  const [description, setDescription] = useState("");
  const [language, setLanguage] = useState("en");
  const [rights, setRights] = useState(RIGHTS[0]?.value ?? "public_domain_us");
  const [busy, setBusy] = useState(false);
  const [inspecting, setInspecting] = useState(false);
  const [preview, setPreview] = useState<BookMetadataPreview | null>(null);
  const [error, setError] = useState("");

  const inspect = async (picked: Picked) => {
    setInspecting(true);
    try {
      const form = new FormData();
      form.append("file", {
        uri: picked.uri,
        name: picked.name,
        type: picked.mimeType,
      } as unknown as Blob);
      form.append("language", language);
      const meta = await api.inspectBook(form);
      setPreview(meta);
      if (meta.title) setTitle(meta.title);
      if (meta.author) setAuthor(meta.author);
      if (meta.description) setDescription(meta.description);
      if (meta.language) setLanguage(meta.language);
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setInspecting(false);
    }
  };

  const pick = async () => {
    const result = await DocumentPicker.getDocumentAsync({
      type: ACCEPTED,
      copyToCacheDirectory: true,
      multiple: false,
    });
    if (result.canceled) return;
    const asset = result.assets[0];
    if (!asset) return;
    const picked = {
      uri: asset.uri,
      name: asset.name,
      mimeType: asset.mimeType || "application/octet-stream",
      size: asset.size,
    };
    setFile(picked);
    setPreview(null);
    setTitle(titleFromFilename(picked.name));
    setAuthor("");
    setDescription("");
    setError("");
    void inspect(picked);
  };

  const submit = async () => {
    setError("");
    if (!file) {
      setError("Choose a file first.");
      return;
    }
    if (file.size && file.size > 30 * 1024 * 1024) {
      setError("Files must be 30 MB or smaller.");
      return;
    }
    if (!user) {
      router.push("/login");
      return;
    }

    const form = new FormData();
    form.append("file", {
      uri: file.uri,
      name: file.name,
      type: file.mimeType,
    } as unknown as Blob);
    form.append("title", title.trim());
    form.append("author", author.trim());
    form.append("description", description.trim());
    form.append("rights_basis", rights);
    form.append("language", language);
    if (series.trim()) form.append("series_title", series.trim());
    if (seriesPosition.trim()) form.append("series_position", seriesPosition.trim());

    setBusy(true);
    try {
      const result = await api.uploadBook(form);
      await queryClient.invalidateQueries({ queryKey: ["books"] });
      await queryClient.invalidateQueries({ queryKey: ["library"] });
      router.replace({ pathname: "/book/[id]", params: { id: result.book_id } });
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setBusy(false);
    }
  };

  if (!user) {
    return (
      <Screen>
        <View style={styles.topBar}>
          <Pressable
            onPress={() => (router.canGoBack() ? router.back() : router.replace("/"))}
            style={styles.iconButton}
            accessibilityRole="button"
            accessibilityLabel="Go back"
          >
            <ArrowLeft color={colors.mist300} size={22} />
          </Pressable>
        </View>
        <EmptyState
          icon={Upload}
          title="Sign in to upload"
          body="Your shelf and listening place stay with your account."
          action="Sign in"
          onAction={() => router.push("/login")}
        />
      </Screen>
    );
  }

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
            <Text style={styles.topLabel}>Upload</Text>
            <View style={styles.iconButton} />
          </View>

          <Text style={styles.eyebrow}>Add to the catalogue</Text>
          <Text style={styles.hero}>New book</Text>
          <Text style={styles.subtitle}>
            TXT, Markdown, HTML, EPUB, DOCX or text-based PDF. Max 30 MB. The language is
            detected from the text when possible; pick it for Latin-script books so the
            right voices are chosen.
          </Text>

          <Pressable
            onPress={() => void pick()}
            style={[styles.picker, file && styles.pickerChosen]}
            accessibilityRole="button"
            accessibilityLabel="Choose a book file"
          >
            <View style={styles.pickerIcon}>
              <FileText color={file ? colors.mint400 : colors.mist400} size={22} />
            </View>
            <View style={styles.pickerText}>
              <Text style={styles.pickerTitle} numberOfLines={1}>
                {file ? file.name : "Choose a file"}
              </Text>
              <Text style={styles.pickerMeta}>
                {file?.size ? `${(file.size / 1024 / 1024).toFixed(1)} MB` : "Tap to browse"}
              </Text>
            </View>
          </Pressable>

          {file ? (
            <View style={styles.previewRow}>
              {preview?.cover_data_url ? (
                <Image
                  source={{ uri: preview.cover_data_url }}
                  style={styles.coverPreview}
                  accessibilityLabel="Cover found in the file"
                />
              ) : null}
              <Text style={styles.pickerMeta}>
                {inspecting
                  ? "Reading metadata…"
                  : preview?.title || preview?.author || preview?.description
                    ? "Metadata found in the file. Edit anything before uploading."
                    : "No embedded metadata; the title comes from the file name."}
              </Text>
            </View>
          ) : null}

          <View style={styles.fieldGroup}>
            <TextInput
              value={title}
              onChangeText={setTitle}
              editable={Boolean(file)}
              placeholder={file ? "Title" : "Choose a file to name the book"}
              placeholderTextColor={colors.mist500}
              style={[styles.input, !file && styles.inputDisabled]}
              accessibilityLabel="Book title"
            />
            <TextInput
              value={author}
              onChangeText={setAuthor}
              placeholder="Author (optional)"
              placeholderTextColor={colors.mist500}
              style={styles.input}
              accessibilityLabel="Author"
            />
            <View style={styles.row}>
              <TextInput
                value={series}
                onChangeText={setSeries}
                placeholder="Series (optional)"
                placeholderTextColor={colors.mist500}
                style={[styles.input, styles.flex]}
                accessibilityLabel="Series"
              />
              <TextInput
                value={seriesPosition}
                onChangeText={setSeriesPosition}
                placeholder="Book #"
                placeholderTextColor={colors.mist500}
                keyboardType="number-pad"
                style={[styles.input, styles.positionInput]}
                accessibilityLabel="Book number in series"
              />
            </View>
            <TextInput
              value={description}
              onChangeText={setDescription}
              placeholder="Description (optional)"
              placeholderTextColor={colors.mist500}
              multiline
              maxLength={2000}
              style={[styles.input, styles.multiline]}
              accessibilityLabel="Description"
            />
          </View>

          <Text style={styles.label}>Language</Text>
          <View style={styles.chips}>
            {LANGUAGES.map((option) => {
              const active = language === option.value;
              return (
                <Pressable
                  key={option.value}
                  onPress={() => setLanguage(option.value)}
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

          <Text style={styles.label}>Rights</Text>
          <View style={styles.chips}>
            {RIGHTS.map((option) => {
              const active = rights === option.value;
              return (
                <Pressable
                  key={option.value}
                  onPress={() => setRights(option.value)}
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

          {error ? <Text style={styles.error}>{error}</Text> : null}

          <Pressable
            onPress={() => void submit()}
            disabled={busy || !file}
            style={[styles.submit, (busy || !file) && styles.submitBusy]}
            accessibilityRole="button"
          >
            {busy ? (
              <>
                <ActivityIndicator color={colors.ink950} />
                <Text style={styles.submitText}>Uploading and preparing…</Text>
              </>
            ) : (
              <>
                <Upload color={colors.ink950} size={18} />
                <Text style={styles.submitText}>Upload & prepare</Text>
              </>
            )}
          </Pressable>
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
  eyebrow: {
    color: colors.mint400,
    fontSize: type.caption,
    fontWeight: "800",
    letterSpacing: 1.6,
    textTransform: "uppercase",
    marginTop: spacing.md,
  },
  hero: {
    color: colors.mist100,
    fontSize: 30,
    fontWeight: "900",
    letterSpacing: -0.8,
  },
  subtitle: {
    color: colors.mist400,
    fontSize: type.small,
    lineHeight: 20,
    marginTop: spacing.xs,
    marginBottom: spacing.md,
  },
  picker: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.md,
    borderWidth: 1,
    borderStyle: "dashed",
    borderColor: colors.ink700,
    borderRadius: radius.lg,
    padding: spacing.md,
  },
  pickerChosen: {
    borderStyle: "solid",
    borderColor: colors.mint900,
    backgroundColor: "rgba(30, 215, 96, 0.06)",
  },
  pickerIcon: {
    width: 44,
    height: 44,
    borderRadius: 22,
    backgroundColor: colors.ink850,
    alignItems: "center",
    justifyContent: "center",
  },
  pickerText: {
    flex: 1,
  },
  pickerTitle: {
    color: colors.mist100,
    fontSize: type.small,
    fontWeight: "700",
  },
  pickerMeta: {
    color: colors.mist500,
    fontSize: type.caption,
    marginTop: 2,
  },
  fieldGroup: {
    gap: spacing.sm,
    marginTop: spacing.md,
  },
  row: {
    flexDirection: "row",
    gap: spacing.sm,
  },
  input: {
    backgroundColor: colors.ink900,
    borderWidth: 1,
    borderColor: colors.ink800,
    borderRadius: radius.md,
    paddingHorizontal: spacing.md,
    paddingVertical: 12,
    color: colors.mist100,
    fontSize: type.body,
  },
  inputDisabled: {
    opacity: 0.5,
  },
  previewRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.md,
    marginTop: spacing.md,
  },
  coverPreview: {
    width: 48,
    height: 68,
    borderRadius: radius.sm,
    backgroundColor: colors.ink850,
  },
  positionInput: {
    width: 88,
  },
  multiline: {
    minHeight: 84,
    textAlignVertical: "top",
  },
  label: {
    color: colors.mist300,
    fontSize: type.caption,
    fontWeight: "700",
    letterSpacing: 0.8,
    textTransform: "uppercase",
    marginTop: spacing.lg,
    marginBottom: spacing.sm,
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
  error: {
    color: colors.rose400,
    fontSize: type.small,
    lineHeight: 19,
    marginTop: spacing.md,
  },
  submit: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "center",
    gap: spacing.sm,
    height: 52,
    borderRadius: radius.pill,
    backgroundColor: colors.mint400,
    marginTop: spacing.xl,
  },
  submitBusy: {
    opacity: 0.75,
  },
  submitText: {
    color: colors.ink950,
    fontSize: type.body,
    fontWeight: "800",
  },
});
