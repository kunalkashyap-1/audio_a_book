"use client";

import Link from "next/link";
import { useRef, useState } from "react";
import { ArrowRight, Loader2, Upload } from "lucide-react";
import type { BookMetadataPreview } from "@aab/contracts";
import { api, messageOf, setAdminToken } from "@/lib/api";
import { useAuth } from "@/lib/auth";

const RIGHTS = [
  { value: "public_domain_us", label: "Public domain (US)" },
  { value: "user_owned", label: "I own the rights" },
  { value: "unknown", label: "Unknown / private" },
];

// Base ISO-639-1 codes accepted by the API. The narrator bank is selected from this
// language, so a wrong value here means the wrong voices for the whole book.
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

/** `my_great_book.pdf` → "My Great Book", matching the server's filename fallback. */
function titleFromFilename(name: string): string {
  const stem = name.replace(/\.[^.]+$/, "").replace(/[_-]+/g, " ").trim();
  return stem.replace(/\b\w/g, (letter) => letter.toUpperCase()) || "Untitled";
}

export function UploadForm({ onUploaded }: { onUploaded: (bookId: string) => void }) {
  const fileRef = useRef<HTMLInputElement>(null);
  const inspectSeq = useRef(0);
  const { user, ready, authEnabled } = useAuth();
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<BookMetadataPreview | null>(null);
  const [inspecting, setInspecting] = useState(false);
  const [title, setTitle] = useState("");
  const [author, setAuthor] = useState("");
  const [series, setSeries] = useState("");
  const [seriesPosition, setSeriesPosition] = useState("");
  const [description, setDescription] = useState("");
  const [language, setLanguage] = useState("en");
  const [rights, setRights] = useState(RIGHTS[0].value);
  const [token, setToken] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const onFileChange = (event: React.ChangeEvent<HTMLInputElement>) => {
    const chosen = event.target.files?.[0] ?? null;
    setFile(chosen);
    setPreview(null);
    setError("");
    if (!chosen) return;
    // The name is available instantly; embedded metadata fills in behind it.
    setTitle(titleFromFilename(chosen.name));
    setAuthor("");
    setDescription("");
    const seq = ++inspectSeq.current;
    const form = new FormData();
    form.append("file", chosen);
    form.append("language", language);
    setInspecting(true);
    void api
      .inspectBook(form)
      .then((meta) => {
        if (inspectSeq.current !== seq) return;
        setPreview(meta);
        if (meta.title) setTitle(meta.title);
        if (meta.author) setAuthor(meta.author);
        if (meta.description) setDescription(meta.description);
        if (meta.language) setLanguage(meta.language);
      })
      .catch((err) => {
        if (inspectSeq.current === seq) setError(messageOf(err));
      })
      .finally(() => {
        if (inspectSeq.current === seq) setInspecting(false);
      });
  };

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setError("");
    if (!file) {
      setError("Choose a file first.");
      return;
    }

    // Legacy operator token, held in memory for this session only.
    if (token.trim()) setAdminToken(token.trim());

    const form = new FormData();
    form.append("file", file);
    form.append("title", title);
    form.append("author", author);
    form.append("description", description);
    form.append("rights_basis", rights);
    form.append("language", language);
    if (series.trim()) form.append("series_title", series.trim());
    if (seriesPosition.trim()) form.append("series_position", seriesPosition.trim());

    setBusy(true);
    try {
      const result = await api.upload(form);
      onUploaded(result.book_id);
      setFile(null);
      setPreview(null);
      setTitle("");
      setAuthor("");
      setSeries("");
      setSeriesPosition("");
      setDescription("");
      inspectSeq.current += 1;
      if (fileRef.current) fileRef.current.value = "";
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setBusy(false);
    }
  };

  if (ready && authEnabled && !user) {
    return (
      <div className="rounded-lg border border-ink-800 bg-ink-900/60 p-3 text-xs leading-relaxed text-mist-300">
        <p>Sign in to upload books — uploads are tied to your account.</p>
        <Link href="/login?next=/" className="link mt-2 inline-flex items-center gap-1">
          Sign in to upload
          <ArrowRight className="h-3 w-3" aria-hidden />
        </Link>
      </div>
    );
  }

  return (
    <form onSubmit={submit} className="grid gap-2.5">
      <input
        ref={fileRef}
        className="field text-xs"
        type="file"
        accept=".txt,.md,.html,.htm,.epub,.docx,.pdf"
        aria-label="Select the file to upload"
        onChange={onFileChange}
      />

      {file && (
        <div className="flex items-start gap-3 rounded-lg border border-ink-800 bg-ink-900/50 p-3">
          {preview?.cover_data_url ? (
            // Inline preview from the file itself; nothing is stored until upload.
            <img
              src={preview.cover_data_url}
              alt=""
              className="h-20 w-14 shrink-0 rounded object-cover"
            />
          ) : (
            <div className="flex h-20 w-14 shrink-0 items-center justify-center rounded bg-ink-800 text-mist-500">
              <Upload className="h-5 w-5" aria-hidden />
            </div>
          )}
          <div className="min-w-0 text-xs leading-relaxed text-mist-400">
            <p className="flex items-center gap-1.5 font-semibold text-mist-200">
              {inspecting ? (
                <>
                  <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
                  Reading metadata…
                </>
              ) : (
                "Ready to upload"
              )}
            </p>
            <p className="mt-0.5 truncate">{file.name}</p>
            <p className="mt-1">
              {preview?.title || preview?.author || preview?.description
                ? "We filled what the file declared. Edit anything before uploading."
                : "No embedded metadata found; the name comes from the file name."}
            </p>
          </div>
        </div>
      )}

      <input
        className="field disabled:cursor-not-allowed disabled:opacity-50"
        aria-label="Book title"
        placeholder={file ? "Title" : "Choose a file to name the book"}
        disabled={!file}
        value={title}
        onChange={(event) => setTitle(event.target.value)}
      />
      <input
        className="field"
        aria-label="Author (optional)"
        placeholder="Author (optional)"
        value={author}
        onChange={(event) => setAuthor(event.target.value)}
      />
      <div className="grid grid-cols-[1fr_96px] gap-2">
        <input
          className="field"
          aria-label="Series (optional)"
          placeholder="Series (optional)"
          value={series}
          onChange={(event) => setSeries(event.target.value)}
        />
        <input
          className="field"
          aria-label="Book number in series (optional)"
          placeholder="Book #"
          type="number"
          min="0"
          value={seriesPosition}
          onChange={(event) => setSeriesPosition(event.target.value)}
        />
      </div>
      <textarea
        className="field min-h-16 resize-y"
        aria-label="Description (optional)"
        placeholder="Description (optional) — shown on the book page"
        maxLength={2000}
        value={description}
        onChange={(event) => setDescription(event.target.value)}
      />
      <select
        className="field"
        aria-label="Book language"
        title="Detected from the text when possible; voices are chosen for this language"
        value={language}
        onChange={(event) => setLanguage(event.target.value)}
      >
        {LANGUAGES.map((option) => (
          <option key={option.value} value={option.value}>
            {option.label}
          </option>
        ))}
      </select>
      <select
        className="field"
        aria-label="Rights basis"
        value={rights}
        onChange={(event) => setRights(event.target.value)}
      >
        {RIGHTS.map((option) => (
          <option key={option.value} value={option.value}>
            {option.label}
          </option>
        ))}
      </select>
      {!authEnabled && (
        <input
          className="field"
          type="password"
          aria-label="Access key (if one is required)"
          placeholder="Access key (if one is required)"
          value={token}
          onChange={(event) => setToken(event.target.value)}
        />
      )}
      <button type="submit" className="btn" disabled={busy || !file}>
        <Upload className="h-4 w-4" aria-hidden />
        {busy ? "Uploading…" : "Upload & prepare"}
      </button>
      <p className="text-xs leading-relaxed text-mist-400">
        TXT, Markdown, HTML, EPUB, DOCX or text-based PDF, up to 30&nbsp;MB. Pick the rights
        that apply to the book you upload.
      </p>
      {error && <p className="text-xs text-rose-400">{error}</p>}
    </form>
  );
}
