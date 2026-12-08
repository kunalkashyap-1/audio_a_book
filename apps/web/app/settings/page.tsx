"use client";

import Link from "next/link";
import { ArrowLeft, CheckCircle2, Loader2, Sparkles, Trash2 } from "lucide-react";
import { useEffect, useState } from "react";
import type { UserLLMConfigSet, UserLLMStatus } from "@aab/contracts";
import { api, messageOf } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { timeUntil } from "@/lib/format";

const KINDS = [
  { value: "openai_compatible", label: "OpenAI-compatible" },
  { value: "ollama", label: "Ollama" },
] as const;

const EMPTY: UserLLMConfigSet = {
  kind: "openai_compatible",
  base_url: "",
  model: "",
  api_key: "",
  timeout_s: 90,
  max_tokens: 1200,
  context_window: null,
};

export default function SettingsPage() {
  const { user, updateProfile } = useAuth();
  const [status, setStatus] = useState<UserLLMStatus | null>(null);
  const [form, setForm] = useState<UserLLMConfigSet>(EMPTY);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [probing, setProbing] = useState(false);
  const [editing, setEditing] = useState(false);
  // Profile: the one user-provided field, kept deliberately small.
  const [name, setName] = useState("");
  const [nameError, setNameError] = useState("");
  const [nameNotice, setNameNotice] = useState("");
  const [savingName, setSavingName] = useState(false);

  useEffect(() => {
    setName(user?.display_name ?? "");
  }, [user?.display_name]);

  const load = async () => {
    try {
      const next = await api.llmStatus();
      setStatus(next);
      if (next.config) {
        setForm({
          kind: next.config.kind as UserLLMConfigSet["kind"],
          base_url: next.config.base_url,
          model: next.config.model,
          api_key: "",
          timeout_s: next.config.timeout_s,
          max_tokens: next.config.max_tokens,
          context_window: next.config.context_window ?? null,
        });
      }
    } catch (err) {
      setError(messageOf(err));
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    setError("");
    setNotice("");
    setBusy(true);
    try {
      const next = await api.saveLlmConfig({
        ...form,
        // Blank means "keep the stored key"; the API uses null for that.
        api_key: form.api_key?.trim() ? form.api_key.trim() : null,
      });
      setStatus(next);
      setEditing(false);
      setNotice("Your provider is saved. New books you prepare will use it.");
      await load();
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setBusy(false);
    }
  };

  const probe = async () => {
    setError("");
    setNotice("");
    setProbing(true);
    try {
      const result = await api.probeLlmConfig();
      if (result.ok) {
        setNotice(
          result.latency_ms
            ? `Connection works (${result.latency_ms} ms).`
            : "Connection works.",
        );
      } else {
        setError(result.error || "We couldn’t reach that provider.");
      }
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setProbing(false);
    }
  };

  const remove = async () => {
    const question = status?.shared_access
      ? "Stop using your own provider and use the shared model?"
      : "Remove your provider? Shared access is off, so add one again before preparing books.";
    if (!window.confirm(question)) return;
    setError("");
    setNotice("");
    setBusy(true);
    try {
      const next = await api.deleteLlmConfig();
      setStatus(next);
      setForm(EMPTY);
      setEditing(false);
      setNotice("Your provider was removed.");
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setBusy(false);
    }
  };

  const configured = Boolean(status?.configured);
  const showForm = !configured || editing;

  const saveName = async (event: React.FormEvent) => {
    event.preventDefault();
    setNameError("");
    setNameNotice("");
    setSavingName(true);
    try {
      await updateProfile({ display_name: name.trim() || null });
      setNameNotice("Saved.");
    } catch (err) {
      setNameError(messageOf(err));
    } finally {
      setSavingName(false);
    }
  };

  return (
    <main className="mx-auto w-full max-w-2xl px-4 py-10 sm:px-6">
      <Link
        href="/"
        className="inline-flex items-center gap-1.5 text-xs text-mist-400 hover:text-mist-100"
      >
        <ArrowLeft className="h-3.5 w-3.5" aria-hidden />
        Back to the catalogue
      </Link>

      <header className="mt-4">
        <p className="flex items-center gap-2 text-xs font-semibold uppercase tracking-[0.2em] text-mint-400">
          <Sparkles className="h-4 w-4" aria-hidden />
          Preferences
        </p>
        <h1 className="mt-1 text-3xl font-black tracking-tight">Narration AI</h1>
        <p className="mt-1 text-sm text-mist-400">
          Choose which AI prepares chapters, voices and narration for the books you add.
        </p>
      </header>

      <section className="panel mt-6 p-5">
        <h2 className="text-sm font-bold">Profile</h2>
        <p className="mt-1 text-xs text-mist-400">
          The name shown on your account. Nothing else about you is stored.
        </p>
        <form className="mt-3 flex flex-wrap gap-2" onSubmit={(event) => void saveName(event)}>
          <input
            className="field flex-1"
            maxLength={120}
            placeholder="Your name"
            autoComplete="name"
            value={name}
            onChange={(event) => setName(event.target.value)}
          />
          <button type="submit" className="btn-ghost" disabled={savingName}>
            {savingName ? "Saving…" : "Save"}
          </button>
        </form>
        {nameError && <p className="mt-2 text-xs text-rose-400">{nameError}</p>}
        {nameNotice && <p className="mt-2 text-xs text-mint-400">{nameNotice}</p>}
      </section>

      {!status ? (
        <p className="mt-8 text-sm text-mist-400">Loading your settings…</p>
      ) : (
        <div className="mt-6 space-y-4">
          <section className="panel p-5">
            <h2 className="text-sm font-bold">Current setup</h2>
            {configured && status.config ? (
              <div className="mt-2 space-y-1 text-sm text-mist-300">
                <p className="flex items-center gap-2 text-mint-300">
                  <CheckCircle2 className="h-4 w-4" aria-hidden />
                  Using your own provider
                </p>
                <p className="text-xs text-mist-400">
                  {status.config.kind === "ollama" ? "Ollama" : "OpenAI-compatible"} ·{" "}
                  {status.config.model} · {status.config.base_url}
                </p>
                <p className="text-xs text-mist-500">
                  {status.config.has_key ? `Key ${status.config.key_hint ?? "saved"}` : "No key"}
                </p>
              </div>
            ) : status.shared_access ? (
              <p className="mt-2 text-sm text-mist-300">
                Using the shared model
                {status.shared_model ? ` · ${status.shared_model}` : ""}.
              </p>
            ) : (
              <div className="mt-2 rounded-lg border border-amber-400/40 bg-amber-400/5 p-3 text-sm text-amber-200">
                <p className="font-semibold">Add a provider to prepare books.</p>
                <p className="mt-1 text-xs text-amber-100/80">
                  Shared access is turned off for this library. Add your own provider below
                  to prepare chapters and narration.
                </p>
              </div>
            )}

            {status.quota.own_provider ? (
              <p className="mt-2 text-xs text-mist-500">
                Your own provider has no shared-model limits.
              </p>
            ) : status.quota.applies ? (
              <div className="mt-3 rounded-lg border border-ink-800 bg-ink-950/40 p-3 text-xs text-mist-300">
                <p className="font-semibold text-mist-200">Shared model allowance</p>
                <p className="mt-1">
                  Books this week: {status.quota.books_used} of {status.quota.book_limit}
                  {status.quota.book_resets_at
                    ? ` · resets in ${timeUntil(status.quota.book_resets_at)}`
                    : ""}
                </p>
                <p>
                  Chapters today: {status.quota.chapters_used} of{" "}
                  {status.quota.chapter_limit}
                  {status.quota.chapter_resets_at
                    ? ` · resets in ${timeUntil(status.quota.chapter_resets_at)}`
                    : ""}
                </p>
                <p className="mt-1 text-mist-500">
                  Add your own provider to remove these limits.
                </p>
              </div>
            ) : null}

            <div className="mt-3 flex flex-wrap gap-2">
              {configured && !editing && (
                <button type="button" className="btn-ghost !py-1.5 !text-xs" onClick={() => setEditing(true)}>
                  Change provider
                </button>
              )}
              {configured && (
                <button
                  type="button"
                  className="btn-ghost !py-1.5 !text-xs"
                  onClick={() => void probe()}
                  disabled={probing}
                >
                  {probing ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden /> : null}
                  Test connection
                </button>
              )}
              {configured && (
                <button
                  type="button"
                  className="btn-ghost !py-1.5 !text-xs !text-rose-400"
                  onClick={() => void remove()}
                  disabled={busy}
                >
                  <Trash2 className="h-3.5 w-3.5" aria-hidden />
                  {status.shared_access ? "Use shared model" : "Remove provider"}
                </button>
              )}
            </div>

            {notice && <p className="mt-3 text-xs text-mint-300">{notice}</p>}
            {error && <p className="mt-3 text-xs text-rose-400">{error}</p>}
          </section>

          {showForm && (
            <form className="panel grid gap-3 p-5" onSubmit={save}>
              <div>
                <h2 className="text-sm font-bold">
                  {configured ? "Your provider" : "Add your own provider"}
                </h2>
                <p className="mt-1 text-xs text-mist-400">
                  It is used only for the books you add. Your API key is stored encrypted and
                  never shown again.
                </p>
              </div>

              <label className="grid gap-1 text-xs text-mist-400">
                Provider type
                <select
                  className="field"
                  value={form.kind}
                  onChange={(event) =>
                    setForm({ ...form, kind: event.target.value as UserLLMConfigSet["kind"] })
                  }
                >
                  {KINDS.map((kind) => (
                    <option key={kind.value} value={kind.value}>
                      {kind.label}
                    </option>
                  ))}
                </select>
              </label>

              <label className="grid gap-1 text-xs text-mist-400">
                Address
                <input
                  className="field"
                  required
                  placeholder="https://api.example.com/v1"
                  value={form.base_url}
                  onChange={(event) => setForm({ ...form, base_url: event.target.value })}
                />
              </label>

              <label className="grid gap-1 text-xs text-mist-400">
                Model
                <input
                  className="field"
                  required
                  placeholder="Model name"
                  value={form.model}
                  onChange={(event) => setForm({ ...form, model: event.target.value })}
                />
              </label>

              <label className="grid gap-1 text-xs text-mist-400">
                API key {configured ? "(leave blank to keep the saved key)" : "(optional)"}
                <input
                  className="field"
                  type="password"
                  autoComplete="off"
                  value={form.api_key ?? ""}
                  onChange={(event) => setForm({ ...form, api_key: event.target.value })}
                />
              </label>

              <div className="grid grid-cols-2 gap-3">
                <label className="grid gap-1 text-xs text-mist-400">
                  Timeout (seconds)
                  <input
                    className="field"
                    type="number"
                    min={1}
                    max={3600}
                    value={form.timeout_s}
                    onChange={(event) =>
                      setForm({ ...form, timeout_s: Number(event.target.value) })
                    }
                  />
                </label>
                <label className="grid gap-1 text-xs text-mist-400">
                  Max reply tokens
                  <input
                    className="field"
                    type="number"
                    min={64}
                    max={32768}
                    value={form.max_tokens}
                    onChange={(event) =>
                      setForm({ ...form, max_tokens: Number(event.target.value) })
                    }
                  />
                </label>
              </div>

              <label className="grid gap-1 text-xs text-mist-400">
                Context window (optional)
                <input
                  className="field"
                  type="number"
                  min={512}
                  max={4000000}
                  placeholder="Detect automatically"
                  value={form.context_window ?? ""}
                  onChange={(event) =>
                    setForm({
                      ...form,
                      context_window: event.target.value
                        ? Number(event.target.value)
                        : null,
                    })
                  }
                />
              </label>

              <div className="flex flex-wrap items-center gap-2 pt-1">
                <button type="submit" className="btn" disabled={busy}>
                  {busy ? "Saving…" : "Save provider"}
                </button>
                {configured && (
                  <button
                    type="button"
                    className="btn-ghost"
                    onClick={() => setEditing(false)}
                    disabled={busy}
                  >
                    Cancel
                  </button>
                )}
              </div>
            </form>
          )}

          <p className="text-center text-xs text-mist-500">
            Manage your password and download your data from{" "}
            <Link href="/account" className="link">
              Account
            </Link>
            .
          </p>
        </div>
      )}
    </main>
  );
}
