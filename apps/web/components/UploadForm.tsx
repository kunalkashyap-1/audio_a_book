"use client";

import Link from "next/link";
import { useRef, useState } from "react";
import { ArrowRight, Upload } from "lucide-react";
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

export function UploadForm({ onUploaded }: { onUploaded: (bookId: string) => void }) {
  const fileRef = useRef<HTMLInputElement>(null);
  const { user, ready, authEnabled } = useAuth();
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

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setError("");
    const file = fileRef.current?.files?.[0];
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
      setTitle("");
      setAuthor("");
      setSeries("");
      setSeriesPosition("");
      setDescription("");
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
        <p>Sign in to upload books — uploads are private to your account.</p>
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
        className="field"
        aria-label="Book title (optional)"
        placeholder="Title (optional)"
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
        title="The narrator voice bank is chosen from this language"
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
      <input
        ref={fileRef}
        className="field text-xs"
        type="file"
        accept=".txt,.md,.html,.htm,.epub,.docx,.pdf"
        aria-label="Select the file to upload"
      />
      {!authEnabled && (
        <input
          className="field"
          type="password"
          aria-label="Operator token (optional)"
          placeholder="Operator token (if required)"
          value={token}
          onChange={(event) => setToken(event.target.value)}
        />
      )}
      <button type="submit" className="btn" disabled={busy}>
        <Upload className="h-4 w-4" aria-hidden />
        {busy ? "Uploading…" : "Upload & analyse"}
      </button>
      <p className="text-xs leading-relaxed text-mist-400">
        TXT, Markdown, HTML, EPUB, DOCX or text-based PDF. Max 30&nbsp;MB. Scanned PDFs
        need OCR enabled. Files stay on this machine.
      </p>
      {error && <p className="text-xs text-rose-400">{error}</p>}
    </form>
  );
}
