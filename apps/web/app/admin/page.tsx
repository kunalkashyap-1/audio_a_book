"use client";

/**
 * Phase D admin plane. Every tab reads its data from the typed admin API client; mutations
 * always require a typed reason and are recorded in the server's append-only audit trail.
 */
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import type {
  AdminAction,
  AdminCharacter,
  AdminJob,
  AdminOverview,
  AdminWork,
  BookDetail,
  FeatureFlag,
  JobEvent,
  LLMConfigPage,
  LLMProbeResult,
  TTSConfigPage,
  ProviderInfo,
} from "@aab/contracts";
import { Header } from "@/components/Header";
import { api, getAdminToken, messageOf, setAdminToken } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { shortDate } from "@/lib/format";
import { useHealth } from "@/lib/useHealth";

type Tab = "overview" | "jobs" | "books" | "flags" | "providers" | "models" | "speech";

const TABS: Array<{ id: Tab; label: string }> = [
  { id: "overview", label: "Overview" },
  { id: "jobs", label: "Jobs" },
  { id: "books", label: "Books" },
  { id: "flags", label: "Flags" },
  { id: "providers", label: "Providers" },
  { id: "models", label: "Language models" },
  { id: "speech", label: "Speech synthesis" },
];

function fmtValue(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "string") return value;
  return JSON.stringify(value);
}

function isUnauthorized(error: unknown): boolean {
  return Boolean(
    error && typeof error === "object" && "status" in error &&
      (error as { status?: number }).status === 401,
  );
}

function Notice({ error }: { error: string }) {
  if (!error) return null;
  return (
    <p className="mt-4 rounded-lg border border-rose-400/40 bg-rose-400/5 px-4 py-3 text-sm text-rose-300">
      {error}
    </p>
  );
}

function StatusChip({ value }: { value: string }) {
  const tone =
    value === "queued" || value === "running"
      ? "bg-mint-900 text-mint-300"
      : value === "failed" || value === "dead"
        ? "bg-rose-400/20 text-rose-300"
        : "bg-ink-700 text-mist-400";
  return <span className={`inline-flex rounded-full px-2 py-0.5 text-[11px] ${tone}`}>{value}</span>;
}

/** Destructive actions require an explicitly typed reason before the button enables. */
function ConfirmAction({
  title,
  detail,
  busy,
  onConfirm,
  onCancel,
}: {
  title: string;
  detail: string;
  busy: boolean;
  onConfirm: (reason: string) => void;
  onCancel: () => void;
}) {
  const [reason, setReason] = useState("");
  return (
    <div className="panel mt-3 border-gold-400/40 p-4">
      <p className="text-sm font-semibold">{title}</p>
      <p className="mt-1 text-xs text-mist-400">{detail}</p>
      <input
        className="field mt-3"
        value={reason}
        onChange={(event) => setReason(event.target.value)}
        placeholder="Type a reason to confirm"
        aria-label="Reason"
      />
      <div className="mt-3 flex gap-2">
        <button
          type="button"
          className="btn !bg-rose-400 !text-ink-950 hover:!bg-rose-300"
          disabled={busy || !reason.trim()}
          onClick={() => onConfirm(reason.trim())}
        >
          Confirm
        </button>
        <button type="button" className="btn-ghost" onClick={onCancel} disabled={busy}>
          Cancel
        </button>
      </div>
    </div>
  );
}

function Counts({ label, counts }: { label: string; counts: Record<string, number> }) {
  const entries = Object.entries(counts);
  return (
    <div className="panel p-5">
      <h3 className="text-sm font-semibold">{label}</h3>
      {entries.length === 0 ? (
        <p className="mt-2 text-xs text-mist-400">none</p>
      ) : (
        <ul className="mt-3 space-y-1.5 text-sm">
          {entries.map(([key, value]) => (
            <li key={key} className="flex justify-between gap-4">
              <span className="text-mist-400">{key}</span>
              <span className="font-semibold tabular-nums">{value}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- overview

function OverviewTab() {
  const [overview, setOverview] = useState<AdminOverview | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let cancelled = false;
    void api.adminOverview().then((value) => {
      if (!cancelled) setOverview(value);
    }).catch((err) => {
      if (!cancelled) setError(isUnauthorized(err)
        ? "Admin access required. Sign in as an admin or set an operator token."
        : messageOf(err));
    });
    return () => { cancelled = true; };
  }, []);

  if (error && !overview) return <Notice error={error} />;
  if (!overview) return <p className="mt-6 text-sm text-mist-400">Loading overview…</p>;

  return (
    <div className="mt-6 space-y-4">
      <div className="grid gap-4 sm:grid-cols-2">
        <Counts label="Queue" counts={overview.queue} />
        <Counts label="Jobs by state" counts={overview.jobs_by_state} />
        <Counts label="Works by status" counts={overview.works_by_status} />
        <div className="panel p-5">
          <h3 className="text-sm font-semibold">Accounts</h3>
          <p className="mt-3 text-2xl font-semibold tabular-nums">{overview.users}</p>
          <p className="mt-1 text-xs text-mist-400">registered users</p>
        </div>
      </div>

      <div className="panel p-5">
        <h3 className="text-sm font-semibold">Active provider</h3>
        <p className="mt-2 text-sm">
          {overview.provider.id} · {overview.provider.model_id} v{overview.provider.model_version}
        </p>
        <p className="mt-1 text-xs text-mist-400">{overview.provider.note}</p>
      </div>

      <div className="panel divide-y divide-ink-800 px-5">
        <h3 className="py-4 text-sm font-semibold">Recent admin actions</h3>
        {overview.recent_actions.length === 0 ? (
          <p className="py-4 text-sm text-mist-400">No mutations recorded yet.</p>
        ) : (
          overview.recent_actions.map((action) => (
            <AuditRow key={action.id} action={action} />
          ))
        )}
      </div>
    </div>
  );
}

function AuditRow({ action }: { action: AdminAction }) {
  return (
    <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 py-3 text-sm">
      <span className="font-mono text-xs text-mint-400">{action.action}</span>
      <span className="truncate text-xs text-mist-400">{action.target_id}</span>
      <span className="ml-auto text-xs text-mist-400">
        {action.actor} · {shortDate(action.created_at)}
      </span>
      {action.reason && <span className="w-full text-xs text-mist-300">“{action.reason}”</span>}
    </div>
  );
}

// ---------------------------------------------------------------- jobs

type JobActionKind = "retry" | "cancel";

function JobsTab() {
  const [jobs, setJobs] = useState<AdminJob[]>([]);
  const [total, setTotal] = useState(0);
  const [state, setState] = useState("");
  const [kind, setKind] = useState("");
  const [detailId, setDetailId] = useState<string | null>(null);
  const [events, setEvents] = useState<JobEvent[]>([]);
  const [confirm, setConfirm] = useState<{ job: AdminJob; action: JobActionKind } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const page = await api.adminJobs({
        state: state || undefined,
        kind: kind || undefined,
        limit: 100,
      });
      setJobs(page.items);
      setTotal(page.total);
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setLoading(false);
    }
  }, [state, kind]);

  useEffect(() => {
    void load();
  }, [load]);

  const openDetail = async (jobId: string) => {
    setDetailId(jobId);
    setError("");
    try {
      const detail = await api.adminJob(jobId);
      setEvents(detail.events);
    } catch (err) {
      setError(messageOf(err));
    }
  };

  const act = async (reason: string) => {
    if (!confirm) return;
    setBusy(true);
    setError("");
    try {
      if (confirm.action === "retry") {
        await api.adminRetryJob(confirm.job.id, { reason });
      } else {
        await api.adminCancelJob(confirm.job.id, { reason });
      }
      setConfirm(null);
      setDetailId(null);
      await load();
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="mt-6">
      <form
        className="flex flex-wrap gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          void load();
        }}
      >
        <input
          className="field max-w-40"
          value={state}
          onChange={(event) => setState(event.target.value)}
          placeholder="state (e.g. failed)"
          aria-label="Filter by state"
        />
        <input
          className="field max-w-40"
          value={kind}
          onChange={(event) => setKind(event.target.value)}
          placeholder="kind (e.g. render)"
          aria-label="Filter by kind"
        />
        <button type="submit" className="btn-ghost">Apply filters</button>
        <button
          type="button"
          className="btn-ghost"
          onClick={() => { setState(""); setKind(""); }}
        >
          Clear
        </button>
        <span className="ml-auto self-center text-xs text-mist-400">{total} job(s)</span>
      </form>

      <Notice error={error} />
      {loading ? (
        <p className="mt-6 text-sm text-mist-400">Loading jobs…</p>
      ) : jobs.length === 0 ? (
        <p className="mt-6 text-sm text-mist-400">No jobs match these filters.</p>
      ) : (
        <div className="panel mt-4 divide-y divide-ink-800 px-5">
          {jobs.map((job) => (
            <div key={job.id} className="flex flex-wrap items-center gap-3 py-3 text-sm">
              <button
                type="button"
                className="min-w-0 flex-1 text-left"
                onClick={() => void openDetail(job.id)}
              >
                <span className="font-mono text-xs text-mint-400">{job.id}</span>
                <span className="ml-2 text-mist-300">{job.kind}</span>
                <span className="ml-2 text-xs text-mist-400">{job.target_id}</span>
              </button>
              <StatusChip value={job.state} />
              <span className="text-xs text-mist-400">
                {job.progress}/{job.total} · {job.attempts}/{job.max_attempts}
              </span>
              {(job.state === "failed" || job.state === "cancelled" || job.state === "dead") && (
                <button
                  type="button"
                  className="btn-ghost !px-2 !py-1 !text-xs"
                  onClick={() => setConfirm({ job, action: "retry" })}
                >
                  Retry
                </button>
              )}
              {(job.state === "queued" || job.state === "failed" || job.state === "dead") && (
                <button
                  type="button"
                  className="btn-ghost !px-2 !py-1 !text-xs hover:!text-rose-300"
                  onClick={() => setConfirm({ job, action: "cancel" })}
                >
                  Cancel
                </button>
              )}
            </div>
          ))}
        </div>
      )}

      {confirm && (
        <ConfirmAction
          title={`${confirm.action === "retry" ? "Retry" : "Cancel"} job ${confirm.job.id}`}
          detail={`Current state: ${confirm.job.state}. This writes a job event and an audit row.`}
          busy={busy}
          onConfirm={(reason) => void act(reason)}
          onCancel={() => setConfirm(null)}
        />
      )}

      {detailId && (
        <div className="panel mt-4 p-5">
          <div className="flex items-center justify-between gap-4">
            <h3 className="text-sm font-semibold">Timeline · {detailId}</h3>
            <button type="button" className="text-mist-400 hover:text-mist-100"
                    onClick={() => setDetailId(null)}>
              ✕
            </button>
          </div>
          {events.length === 0 ? (
            <p className="mt-3 text-sm text-mist-400">No events.</p>
          ) : (
            <ul className="mt-3 space-y-2 text-xs">
              {events.map((event, index) => (
                <li key={`${event.created_at}-${index}`} className="flex gap-3">
                  <span className="w-24 shrink-0 font-mono text-mint-400">{event.event}</span>
                  <span className="text-mist-400">{fmtValue(event.detail)}</span>
                  <span className="ml-auto shrink-0 text-mist-400">{shortDate(event.created_at)}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- audio refresh

function StaleAudioControls({ work }: { work: AdminWork }) {
  const [detail, setDetail] = useState<BookDetail | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    setError("");
    try {
      setDetail(await api.book(work.id));
    } catch (err) {
      setError(messageOf(err));
    }
  }, [work.id]);

  useEffect(() => { void load(); }, [load]);

  const stale = detail?.chapters.filter((chapter) => chapter.audio_stale) ?? [];
  const regenerate = async (chapterId: string) => {
    setBusy(true);
    setError("");
    try {
      await api.render(chapterId, {
        force: true,
        reason: "Voice assignment changed",
      });
      await load();
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setBusy(false);
    }
  };

  if (stale.length === 0) return null;
  return (
    <div className="mt-3 rounded-lg border border-amber-400/30 bg-amber-400/5 p-3">
      <p className="text-xs text-amber-200">
        {stale.length} chapter{stale.length === 1 ? "" : "s"} need an audio refresh after a
        voice change.
      </p>
      <Notice error={error} />
      <div className="mt-2 flex flex-wrap gap-2">
        {stale.map((chapter) => (
          <button
            key={chapter.id}
            type="button"
            className="btn-ghost !py-1 !text-xs !text-amber-200"
            disabled={busy || chapter.rendering}
            onClick={() => void regenerate(chapter.id)}
          >
            {chapter.title || `Chapter ${chapter.ordinal + 1}`}
            {chapter.rendering ? " · rendering…" : " · regenerate"}
          </button>
        ))}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- books

function BooksTab() {
  const [works, setWorks] = useState<AdminWork[]>([]);
  const [drafts, setDrafts] = useState<Record<string, { shareable: boolean; status: string }>>({});
  const [reasons, setReasons] = useState<Record<string, string>>({});
  const [confirmId, setConfirmId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [tts, setTts] = useState<TTSConfigPage | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const page = await api.adminWorks();
      setWorks(page.items);
      setDrafts(Object.fromEntries(page.items.map((work) => [
        work.id,
        { shareable: work.shareable, status: work.status },
      ])));
      try {
        setTts(await api.adminTtsConfig());
      } catch { /* voice-engine hints are optional */ }
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  const save = async (reason: string) => {
    if (!confirmId) return;
    const draft = drafts[confirmId];
    if (!draft) return;
    setBusy(true);
    setError("");
    try {
      await api.adminUpdateWork(confirmId, {
        shareable: draft.shareable,
        status: draft.status,
        reason,
      });
      setConfirmId(null);
      setReasons((previous) => ({ ...previous, [confirmId]: "" }));
      await load();
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setBusy(false);
    }
  };

  const changed = (work: AdminWork): boolean => {
    const draft = drafts[work.id];
    return Boolean(draft && (draft.shareable !== work.shareable || draft.status !== work.status));
  };

  const renderRoute = (tts?.routes ?? []).find((item) => item.task === "render");
  const activeProvider = (tts?.providers ?? []).find((p) => p.id === renderRoute?.provider_id);
  const activeModelId = activeProvider?.model_id ?? null;
  const activeEngine = activeProvider ? `${activeProvider.name} (${activeProvider.kind})` : "the active engine";

  const voiceEngineMismatch = (work: AdminWork): boolean =>
    Boolean(work.voice_model_family && activeModelId && work.voice_model_family !== activeModelId);

  const recastVoices = async (work: AdminWork) => {
    const warning =
      `Recasting re-assigns every voice in this book for ${activeEngine} ` +
      `(${activeModelId ?? "its current bank"}).` +
      "\n\n" +
      "What happens if you don't: profiles keep their old presets, and any preset this " +
      "engine doesn't know is silently rendered with its default voice — a book cast for " +
      "another engine can collapse to a single voice." +
      "\n\n" +
      "What happens if you do: every character, including manually corrected ones, is " +
      "re-assigned from this engine's voice bank; voice revisions change so existing " +
      "audio no longer matches. Nothing is deleted and nothing is re-rendered " +
      "automatically — you must re-render chapters afterwards. Manual speaker " +
      "corrections on lines are kept." +
      "\n\nRecast voices for this book only?";
    if (!window.confirm(`Recast voices for "${work.title}"?\n\n${warning}`)) return;
    setBusy(true); setError("");
    try {
      await api.adminRecastWorkVoices(work.id, { reason: `recast for ${activeProvider?.kind ?? "active"} engine` });
      await load();
    } catch (err) { setError(messageOf(err)); } finally { setBusy(false); }
  };

  return (
    <div className="mt-6">
      <Notice error={error} />
      {loading ? (
        <p className="text-sm text-mist-400">Loading books…</p>
      ) : works.length === 0 ? (
        <p className="text-sm text-mist-400">No books yet.</p>
      ) : (
        <ul className="space-y-2">
          {works.map((work) => {
            const draft = drafts[work.id] ?? { shareable: work.shareable, status: work.status };
            return (
              <li key={work.id} className="panel p-4">
                <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
                  <span className="font-semibold">{work.title}</span>
                  <span className="text-xs text-mist-400">
                    {work.author || "Unknown"} · {work.language} · {work.rights_basis}
                  </span>
                  <span className="ml-auto font-mono text-xs text-mist-400">{work.id}</span>
                </div>
                <p className="mt-1 text-xs text-mist-400">
                  {work.chapters} chapter(s) · owner: {work.owner_id || "none"} · created{" "}
                  {shortDate(work.created_at)}
                  {work.voice_count > 0 && <> · {work.voice_count} voice profile(s)</>}
                  {work.voice_model_family && <> · cast for <span className="font-mono">{work.voice_model_family}</span></>}
                </p>
                {voiceEngineMismatch(work) && (
                  <p className="mt-2 rounded border border-amber-400/30 bg-amber-400/5 px-3 py-2 text-xs text-amber-300">
                    This book is cast for <span className="font-mono">{work.voice_model_family}</span>,
                    but the active engine is {activeEngine}. Presets this engine doesn't know fall
                    back to its default voice — characters can collapse to one voice. Nothing is
                    recast automatically; use “Recast voices” below (you must re-render afterwards).
                  </p>
                )}
                <div className="mt-2">
                  <button
                    type="button"
                    className="btn-ghost !py-1 !text-xs"
                    disabled={busy || work.voice_count === 0}
                    onClick={() => void recastVoices(work)}
                    title={`Re-assign every voice in this book for ${activeEngine}`}
                  >
                    Recast voices
                  </button>
                </div>
                <div className="mt-3 flex flex-wrap items-end gap-3">
                  <label className="flex items-center gap-2 text-sm">
                    <input
                      type="checkbox"
                      checked={draft.shareable}
                      onChange={(event) => setDrafts((previous) => ({
                        ...previous,
                        [work.id]: { ...draft, shareable: event.target.checked },
                      }))}
                    />
                    Shareable
                  </label>
                  <label className="text-sm">
                    <span className="mr-2 text-xs text-mist-400">Status</span>
                    <input
                      className="field !w-32 !py-1"
                      value={draft.status}
                      onChange={(event) => setDrafts((previous) => ({
                        ...previous,
                        [work.id]: { ...draft, status: event.target.value },
                      }))}
                    />
                  </label>
                  <button
                    type="button"
                    className="btn-ghost !py-1 !text-xs"
                    disabled={!changed(work)}
                    onClick={() => setConfirmId(work.id)}
                  >
                    Save changes
                  </button>
                </div>
                {confirmId === work.id && (
                  <ConfirmAction
                    title={`Update ${work.title}`}
                    detail={`shareable: ${String(draft.shareable)} · status: ${draft.status}`}
                    busy={busy}
                    onConfirm={(reason) => void save(reason)}
                    onCancel={() => setConfirmId(null)}
                  />
                )}
                <StaleAudioControls work={work} />
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- flags

function FlagsTab() {
  const [flags, setFlags] = useState<FeatureFlag[]>([]);
  const [newKey, setNewKey] = useState("");
  const [newValue, setNewValue] = useState("true");
  const [edits, setEdits] = useState<Record<string, string>>({});
  const [deleteKey, setDeleteKey] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const values = await api.adminFlags();
      setFlags(values);
      setEdits(Object.fromEntries(values.map((flag) => [flag.key, JSON.stringify(flag.value)])));
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  const setFlag = async (key: string, text: string, reason: string) => {
    let value: unknown;
    try {
      value = JSON.parse(text);
    } catch {
      setError("Flag value must be valid JSON.");
      return;
    }
    setBusy(true);
    setError("");
    try {
      await api.adminSetFlag(key, { value, reason: reason || null });
      await load();
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setBusy(false);
    }
  };

  const remove = async (reason: string) => {
    if (!deleteKey) return;
    setBusy(true);
    setError("");
    try {
      await api.adminDeleteFlag(deleteKey, reason);
      setDeleteKey(null);
      await load();
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="mt-6">
      <Notice error={error} />
      <div className="panel p-5">
        <h3 className="text-sm font-semibold">Set a flag</h3>
        <form
          className="mt-3 flex flex-wrap gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            if (!newKey.trim()) return;
            void setFlag(newKey.trim(), newValue, "");
          }}
        >
          <input
            className="field max-w-56"
            value={newKey}
            onChange={(event) => setNewKey(event.target.value)}
            placeholder="flag.key"
            aria-label="Flag key"
          />
          <input
            className="field min-w-48 flex-1 font-mono"
            value={newValue}
            onChange={(event) => setNewValue(event.target.value)}
            placeholder="JSON value"
            aria-label="Flag value"
          />
          <button type="submit" className="btn" disabled={busy || !newKey.trim()}>Set flag</button>
        </form>
      </div>

      {loading ? (
        <p className="mt-4 text-sm text-mist-400">Loading flags…</p>
      ) : flags.length === 0 ? (
        <p className="mt-4 text-sm text-mist-400">No feature flags set.</p>
      ) : (
        <ul className="mt-4 space-y-2">
          {flags.map((flag) => (
            <li key={flag.key} className="panel p-4">
              <div className="flex flex-wrap items-baseline gap-3">
                <span className="font-mono text-sm text-mint-400">{flag.key}</span>
                <span className="text-xs text-mist-400">updated {shortDate(flag.updated_at)}</span>
                <button
                  type="button"
                  className="ml-auto text-xs text-mist-400 hover:text-rose-300"
                  onClick={() => setDeleteKey(flag.key)}
                >
                  Delete
                </button>
              </div>
              <div className="mt-3 flex flex-wrap gap-2">
                <textarea
                  className="field min-h-16 flex-1 font-mono"
                  value={edits[flag.key] ?? ""}
                  onChange={(event) => setEdits((previous) => ({
                    ...previous,
                    [flag.key]: event.target.value,
                  }))}
                  aria-label={`Value for ${flag.key}`}
                />
                <button
                  type="button"
                  className="btn-ghost self-start"
                  disabled={busy}
                  onClick={() => void setFlag(flag.key, edits[flag.key] ?? "", "")}
                >
                  Update
                </button>
              </div>
              {deleteKey === flag.key && (
                <ConfirmAction
                  title={`Delete flag ${flag.key}`}
                  detail="This removes the flag and appends a delete action to the audit trail."
                  busy={busy}
                  onConfirm={(reason) => void remove(reason)}
                  onCancel={() => setDeleteKey(null)}
                />
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- providers

function ProvidersTab() {
  const [providers, setProviders] = useState<ProviderInfo[]>([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    void api.adminProviders().then((values) => {
      if (!cancelled) setProviders(values);
    }).catch((err) => {
      if (!cancelled) setError(messageOf(err));
    }).finally(() => {
      if (!cancelled) setLoading(false);
    });
    return () => { cancelled = true; };
  }, []);

  return (
    <div className="mt-6">
      <Notice error={error} />
      <p className="text-sm text-mist-400">
        Read-only registry. Switching providers is a deployment change, not an admin action.
      </p>
      {loading ? (
        <p className="mt-4 text-sm text-mist-400">Loading providers…</p>
      ) : (
        <ul className="mt-4 space-y-2">
          {providers.map((provider) => (
            <li key={provider.id} className="panel p-4">
              <div className="flex flex-wrap items-baseline gap-3">
                <span className="font-semibold">{provider.id}</span>
                <span className="text-xs text-mist-400">
                  {provider.model_id} · v{provider.model_version} · {provider.presets} presets
                </span>
                {provider.active && <span className="badge ml-auto">active</span>}
              </div>
              <p className="mt-2 text-xs text-mist-400">{provider.note}</p>
              <pre className="mt-3 overflow-x-auto rounded-lg bg-ink-950 p-3 text-[11px] text-mist-300">
                {JSON.stringify(provider.capabilities, null, 2)}
              </pre>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- language models

function isLocalEndpoint(url: string): boolean {
  try {
    const host = new URL(url).hostname;
    return host === "localhost" || host === "127.0.0.1" || host === "::1";
  } catch {
    return false;
  }
}

type RouteDraft = { provider_id: string; model: string; fallback_provider_id: string };

type ProviderDraft = {
  name: string;
  kind: "ollama" | "openai_compatible";
  base_url: string;
  default_model: string;
  api_key: string;
  timeout_s: string;
  max_tokens: string;
  context_window: string;
};

const EMPTY_PROVIDER: ProviderDraft = {
  name: "", kind: "openai_compatible", base_url: "", default_model: "",
  api_key: "", timeout_s: "90", max_tokens: "1200", context_window: "",
};

function LanguageModelsTab() {
  const [config, setConfig] = useState<LLMConfigPage | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  const [showAdd, setShowAdd] = useState(false);
  const [form, setForm] = useState({ ...EMPTY_PROVIDER });
  const [routes, setRoutes] = useState<Record<string, RouteDraft>>({});
  const [probes, setProbes] = useState<Record<string, LLMProbeResult>>({});
  const [models, setModels] = useState<Record<string, string[]>>({});

  const refresh = useCallback(async () => {
    const next = await api.adminLlmConfig();
    setConfig(next);
    setRoutes(Object.fromEntries(next.routes.map((route) => [route.task, {
      provider_id: route.provider_id,
      model: route.model ?? "",
      fallback_provider_id: route.fallback_provider_id ?? "",
    }])));
    return next;
  }, []);

  useEffect(() => {
    let cancelled = false;
    void refresh().catch((err) => {
      if (!cancelled) setError(messageOf(err));
    });
    return () => { cancelled = true; };
  }, [refresh]);

  const run = async (label: string, action: () => Promise<void>) => {
    setBusy(label);
    setError("");
    setNotice("");
    try {
      await action();
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setBusy("");
    }
  };

  const addProvider = () => run("add", async () => {
    await api.adminCreateLlmProvider({
      name: form.name.trim(),
      kind: form.kind,
      base_url: form.base_url.trim(),
      default_model: form.default_model.trim(),
      api_key: form.api_key.trim() || null,
      timeout_s: Number(form.timeout_s) || 90,
      max_tokens: Number(form.max_tokens) || 1200,
      context_window: form.context_window.trim()
        ? Number(form.context_window) || null
        : null,
      enabled: true,
    });
    setForm({ ...EMPTY_PROVIDER });
    setShowAdd(false);
    setNotice("Provider added.");
    await refresh();
  });

  const testProvider = (providerId: string) => run(`probe:${providerId}`, async () => {
    const result = await api.adminProbeLlmProvider(providerId);
    setProbes((current) => ({ ...current, [providerId]: result }));
  });

  const loadModels = (providerId: string) => run(`models:${providerId}`, async () => {
    const result = await api.adminLlmModels(providerId);
    setModels((current) => ({ ...current, [providerId]: result.models }));
    setNotice(result.models.length
      ? `${result.models.length} model(s) listed.`
      : "The endpoint did not list any models.");
  });

  const removeProvider = (providerId: string, name: string) => {
    if (!window.confirm(`Delete provider "${name}"? Routes must be moved first.`)) return;
    void run(`delete:${providerId}`, async () => {
      await api.adminDeleteLlmProvider(providerId);
      setNotice("Provider deleted.");
      await refresh();
    });
  };

  const saveRoute = (task: string) => run(`route:${task}`, async () => {
    const draft = routes[task];
    if (!draft?.provider_id) throw new Error("Choose a provider for this task.");
    await api.adminSetLlmRoute(task, {
      provider_id: draft.provider_id,
      model: draft.model.trim() || null,
      fallback_provider_id: draft.fallback_provider_id || null,
    });
    setNotice(`Routing for ${task} saved.`);
    await refresh();
  });

  const testRoute = (task: string) => run(`route-probe:${task}`, async () => {
    const result = await api.adminProbeLlmRoute(task);
    setProbes((current) => ({ ...current, [`route:${task}`]: result }));
  });

  const providers = config?.providers ?? [];
  const remote = providers.some((provider) => !isLocalEndpoint(provider.base_url));

  return (
    <div className="mt-6 space-y-6">
      <Notice error={error} />
      {notice && (
        <p className="rounded-lg border border-mist-400/30 bg-mist-400/5 px-4 py-3 text-sm text-mist-300">
          {notice}
        </p>
      )}

      {remote && (
        <p className="rounded-lg border border-amber-400/40 bg-amber-400/5 px-4 py-3 text-sm text-amber-200">
          <strong>Privacy:</strong> one or more providers are not on this machine. Book text
          sent to those routes leaves your server and is handled by that provider. Keep
          <code className="mx-1">vision</code> and scanned-PDF OCR local unless you accept that.
        </p>
      )}

      <section className="panel p-5" aria-label="LLM providers">
        <div className="flex flex-wrap items-baseline gap-3">
          <h2 className="text-lg font-semibold">Providers</h2>
          <button className="btn ml-auto" type="button" onClick={() => setShowAdd((v) => !v)}>
            {showAdd ? "Cancel" : "Add provider"}
          </button>
        </div>
        <p className="mt-1 text-sm text-mist-400">
          API keys are write-only and encrypted at rest. They are decrypted only when a job
          builds a client.
        </p>

        {showAdd && (
          <form className="mt-4 grid gap-3 md:grid-cols-2" onSubmit={(event) => {
            event.preventDefault();
            void addProvider();
          }}>
            <label className="text-sm">Name
              <input className="input mt-1 w-full" value={form.name} required
                onChange={(e) => setForm({ ...form, name: e.target.value })} />
            </label>
            <label className="text-sm">Kind
              <select className="input mt-1 w-full" value={form.kind}
                onChange={(e) => setForm({ ...form, kind: e.target.value as "ollama" | "openai_compatible" })}>
                <option value="openai_compatible">OpenAI-compatible</option>
                <option value="ollama">Ollama</option>
              </select>
            </label>
            <label className="text-sm md:col-span-2">Base URL
              <input className="input mt-1 w-full" value={form.base_url} required
                placeholder="http://127.0.0.1:8080/v1"
                onChange={(e) => setForm({ ...form, base_url: e.target.value })} />
            </label>
            <label className="text-sm">Default model
              <input className="input mt-1 w-full" value={form.default_model} required
                placeholder="auto"
                onChange={(e) => setForm({ ...form, default_model: e.target.value })} />
            </label>
            <label className="text-sm">API key (optional)
              <input className="input mt-1 w-full" type="password" value={form.api_key}
                autoComplete="off"
                onChange={(e) => setForm({ ...form, api_key: e.target.value })} />
            </label>
            <label className="text-sm">Timeout (s)
              <input className="input mt-1 w-full" type="number" min={1} max={3600}
                value={form.timeout_s}
                onChange={(e) => setForm({ ...form, timeout_s: e.target.value })} />
            </label>
            <label className="text-sm">Max output tokens
              <input className="input mt-1 w-full" type="number" min={64} max={32768}
                value={form.max_tokens}
                onChange={(e) => setForm({ ...form, max_tokens: e.target.value })} />
            </label>
            <label className="text-sm">Context window (tokens, optional)
              <input className="input mt-1 w-full" type="number" min={512} max={4000000}
                placeholder="auto-detect"
                value={form.context_window}
                onChange={(e) => setForm({ ...form, context_window: e.target.value })} />
            </label>
            <div className="md:col-span-2">
              <button className="btn" type="submit" disabled={busy === "add"}>
                {busy === "add" ? "Adding…" : "Add provider"}
              </button>
            </div>
          </form>
        )}

        <ul className="mt-4 space-y-3">
          {providers.map((provider) => {
            const probe = probes[provider.id];
            return (
              <li key={provider.id} className="rounded-lg border border-ink-800 p-4">
                <div className="flex flex-wrap items-baseline gap-3">
                  <span className="font-semibold">{provider.name}</span>
                  <span className="text-xs text-mist-400">
                    {provider.kind} · {provider.default_model} · {provider.timeout_s}s
                    {provider.context_window
                      ? ` · ${provider.context_window.toLocaleString()} ctx`
                      : " · ctx auto"}
                  </span>
                  {!provider.enabled && <span className="badge">disabled</span>}
                  {!isLocalEndpoint(provider.base_url) && (
                    <span className="badge">remote</span>
                  )}
                  {Boolean(provider.capabilities?.reasoning_off) && (
                    <span className="badge">reasoning off</span>
                  )}
                  <span className="ml-auto text-xs text-mist-400">
                    {provider.has_key ? `key ${provider.key_hint ?? "set"}` : "no key"}
                  </span>
                </div>
                <p className="mt-1 break-all text-xs text-mist-400">{provider.base_url}</p>
                {probe && (
                  <>
                    <p className={`mt-2 text-xs ${probe.ok ? "text-emerald-300" : "text-rose-300"}`}>
                      {probe.ok
                        ? `OK${probe.latency_ms != null ? ` · ${probe.latency_ms} ms` : ""}`
                        : `Failed: ${probe.error ?? "unknown"}`}
                    </p>
                    {probe.ok && Boolean(probe.reasoning?.reasoning_off) && (
                      <p className="mt-1 text-xs text-emerald-200/80">
                        Reasoning off: {String(probe.reasoning?.reasoning_off)}
                      </p>
                    )}
                    {probe.ok && probe.reasoning && !probe.reasoning.reasoning_off && (
                      <p className="mt-1 text-xs text-amber-200">
                        Reasoning still enabled — no supported off-switch was found.
                      </p>
                    )}
                  </>
                )}
                {models[provider.id]?.length ? (
                  <p className="mt-2 text-xs text-mist-400">
                    Models: {models[provider.id].slice(0, 12).join(", ")}
                    {models[provider.id].length > 12 ? " …" : ""}
                  </p>
                ) : null}
                <div className="mt-3 flex flex-wrap gap-2">
                  <button className="btn" type="button" disabled={busy === `probe:${provider.id}`}
                    onClick={() => void testProvider(provider.id)}>
                    {busy === `probe:${provider.id}` ? "Testing…" : "Test"}
                  </button>
                  <button className="btn" type="button" disabled={busy === `models:${provider.id}`}
                    onClick={() => void loadModels(provider.id)}>
                    List models
                  </button>
                  <button className="btn" type="button" disabled={busy === `delete:${provider.id}`}
                    onClick={() => removeProvider(provider.id, provider.name)}>
                    Delete
                  </button>
                </div>
              </li>
            );
          })}
          {!providers.length && (
            <li className="text-sm text-mist-400">No providers configured yet.</li>
          )}
        </ul>
      </section>

      <section className="panel p-5" aria-label="Task routing">
        <h2 className="text-lg font-semibold">Task routing</h2>
        <p className="mt-1 text-sm text-mist-400">
          Cast verification never silently falls back to a weaker model. A fallback is used
          only when you choose one here.
        </p>
        <div className="mt-4 space-y-3">
          {(config?.tasks ?? []).map((task) => {
            const draft = routes[task] ?? { provider_id: "", model: "", fallback_provider_id: "" };
            const probe = probes[`route:${task}`];
            return (
              <div key={task} className="rounded-lg border border-ink-800 p-4">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="w-20 font-mono text-sm">{task}</span>
                  <select className="input" value={draft.provider_id}
                    onChange={(e) => setRoutes({ ...routes, [task]: { ...draft, provider_id: e.target.value } })}>
                    <option value="">— provider —</option>
                    {providers.map((provider) => (
                      <option key={provider.id} value={provider.id}>{provider.name}</option>
                    ))}
                  </select>
                  <input className="input w-40" placeholder="model (provider default)"
                    value={draft.model} list={`models-${task}`}
                    onChange={(e) => setRoutes({ ...routes, [task]: { ...draft, model: e.target.value } })} />
                  <datalist id={`models-${task}`}>
                    {(models[draft.provider_id] ?? []).map((model) => (
                      <option key={model} value={model} />
                    ))}
                  </datalist>
                  <select className="input" value={draft.fallback_provider_id}
                    onChange={(e) => setRoutes({ ...routes, [task]: { ...draft, fallback_provider_id: e.target.value } })}>
                    <option value="">no fallback</option>
                    {providers.map((provider) => (
                      <option key={provider.id} value={provider.id}>{provider.name}</option>
                    ))}
                  </select>
                  <button className="btn" type="button" disabled={busy === `route:${task}`}
                    onClick={() => void saveRoute(task)}>
                    {busy === `route:${task}` ? "Saving…" : "Save"}
                  </button>
                  <button className="btn" type="button" disabled={busy === `route-probe:${task}`}
                    onClick={() => void testRoute(task)}>
                    Test route
                  </button>
                </div>
                {probe && (
                  <p className={`mt-2 text-xs ${probe.ok ? "text-emerald-300" : "text-rose-300"}`}>
                    {probe.ok
                      ? `OK · ${probe.served_model ?? "served"}${probe.routed_via ? ` via ${probe.routed_via}` : ""}${probe.latency_ms != null ? ` · ${probe.latency_ms} ms` : ""}`
                      : `Failed: ${probe.error ?? "unknown"}`}
                  </p>
                )}
              </div>
            );
          })}
        </div>
      </section>
    </div>
  );
}

// ---------------------------------------------------------------- page shell

export default function AdminPage() {
  const health = useHealth();
  const { user, authEnabled, ready } = useAuth();
  const [tab, setTab] = useState<Tab>("overview");
  const [operatorToken, setOperatorToken] = useState("");
  const [hasOperatorToken, setHasOperatorToken] = useState(false);

  // Read the in-memory operator token after mount so SSR and first render agree.
  useEffect(() => {
    setHasOperatorToken(Boolean(getAdminToken()));
  }, []);

  const authorized =
    ready && (!authEnabled || user?.role === "admin" || hasOperatorToken);

  const saveToken = (event: React.FormEvent) => {
    event.preventDefault();
    const token = operatorToken.trim();
    if (!token) return;
    setAdminToken(token);
    setHasOperatorToken(true);
    setOperatorToken("");
  };

  return (
    <div className="min-h-screen">
      <Header health={health} />
      <main className="mx-auto max-w-5xl p-4 sm:p-6">
        <h1 className="text-2xl font-semibold">Administration</h1>
        <p className="mt-1 text-sm text-mist-400">
          Queue operations, catalogue controls and runtime flags. Every mutation is audited.
        </p>

        {!ready ? (
          <p className="mt-6 text-sm text-mist-400">Checking credentials…</p>
        ) : !authorized ? (
          <section className="panel mt-6 max-w-xl p-6" aria-label="Admin sign in">
            <h2 className="text-lg font-semibold">Admin access required</h2>
            <p className="mt-2 text-sm text-mist-300">
              This panel is only available to administrators. Sign in with an admin account,
              or paste the operator token configured on this instance.
            </p>

            <Link href="/login?next=/admin" className="btn mt-4 inline-block">
              Sign in as admin
            </Link>

            <form onSubmit={saveToken} className="mt-6 grid gap-2 border-t border-ink-800 pt-5">
              <label className="grid gap-1 text-xs text-mist-400">
                Operator token
                <input
                  className="field"
                  type="password"
                  autoComplete="off"
                  placeholder="AAB_ADMIN_TOKEN"
                  value={operatorToken}
                  onChange={(event) => setOperatorToken(event.target.value)}
                />
              </label>
              <button type="submit" className="btn-ghost justify-self-start" disabled={!operatorToken.trim()}>
                Use operator token
              </button>
            </form>
          </section>
        ) : (
          <>
            <nav className="no-scrollbar -mx-4 mt-6 flex gap-1 overflow-x-auto border-b border-ink-800 px-4 sm:mx-0 sm:px-0" aria-label="Admin sections">
              {TABS.map((item) => (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => setTab(item.id)}
                  className={`-mb-px shrink-0 whitespace-nowrap border-b-2 px-4 py-2 text-sm transition-colors ${
                    tab === item.id
                      ? "border-mint-400 text-mint-300"
                      : "border-transparent text-mist-400 hover:text-mist-100"
                  }`}
                  aria-current={tab === item.id ? "page" : undefined}
                >
                  {item.label}
                </button>
              ))}
            </nav>

            {tab === "overview" && <OverviewTab />}
            {tab === "jobs" && <JobsTab />}
            {tab === "books" && <BooksTab />}
            {tab === "flags" && <FlagsTab />}
            {tab === "providers" && <ProvidersTab />}
            {tab === "models" && <LanguageModelsTab />}
            {tab === "speech" && <SpeechSynthesisTab />}
          </>
        )}

        <Link href="/" className="link mt-8 inline-block text-sm">
          Back to the catalogue →
        </Link>
      </main>
    </div>
  );
}


// ---------------------------------------------------------------- speech synthesis (TTS)

const engineSwitchWarning = (previous: string | undefined, next: string | undefined): string =>
  `Engine switched from ${previous ?? "?"} to ${next ?? "?"}. ` +
  "Existing books keep their current voice assignments; presets this engine doesn't " +
  "know are silently rendered with its default voice, and a book cast for another " +
  "engine can collapse to a single voice. Nothing is recast automatically — open the " +
  "Books tab and press “Recast voices” for each book to re-assign every character " +
  "from this engine's bank. Recasting changes voice revisions and requires " +
  "re-rendering; old rendered audio is not deleted.";

type TtsKind = "kokoro" | "supertonic3" | "fake" | "auto";
type TtsDevice = "auto" | "cpu" | "gpu";

function SpeechSynthesisTab() {
  const [config, setConfig] = useState<TTSConfigPage | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [form, setForm] = useState<{
    name: string; kind: TtsKind; model_dir: string; device: TtsDevice | ""; total_steps: string;
  }>({ name: "", kind: "kokoro", model_dir: "", device: "", total_steps: "8" });

  const refresh = useCallback(async () => {
    const next = await api.adminTtsConfig();
    setConfig(next);
    return next;
  }, []);

  useEffect(() => {
    let cancelled = false;
    void refresh().catch((err) => { if (!cancelled) setError(messageOf(err)); });
    return () => { cancelled = true; };
  }, [refresh]);

  const run = async (label: string, action: () => Promise<void>) => {
    setBusy(label); setError(""); setNotice("");
    try { await action(); } catch (err) { setError(messageOf(err)); } finally { setBusy(""); }
  };

  const providers = config?.providers ?? [];
  const route = (config?.routes ?? []).find((item) => item.task === "render");
  const [selectedProvider, setSelectedProvider] = useState("");
  const [selectedFallback, setSelectedFallback] = useState("");

  useEffect(() => {
    setSelectedProvider(route?.provider_id ?? "");
    setSelectedFallback(route?.fallback_provider_id ?? "");
  }, [route?.provider_id, route?.fallback_provider_id]);

  const addProvider = () => run("tts-add", async () => {
    await api.adminCreateTtsProvider({
      name: form.name.trim(),
      kind: form.kind,
      model_dir: form.model_dir.trim() || null,
      device: form.device || null,
      total_steps: Number(form.total_steps) || 8,
      enabled: true,
    });
    setForm({ name: "", kind: "kokoro", model_dir: "", device: "", total_steps: "8" });
    setNotice("Speech provider added.");
    await refresh();
  });

  const saveRoute = () => run("tts-route", async () => {
    if (!selectedProvider) throw new Error("Choose a speech provider.");
    const previousKind = providers.find((p) => p.id === route?.provider_id)?.kind;
    const nextKind = providers.find((p) => p.id === selectedProvider)?.kind;
    await api.adminSetTtsRoute("render", {
      provider_id: selectedProvider,
      fallback_provider_id: selectedFallback || null,
    });
    setNotice(previousKind !== nextKind
      ? engineSwitchWarning(previousKind, nextKind)
      : "Speech routing saved.");
    await refresh();
  });

  const setDevice = (providerId: string, device: TtsDevice | "") =>
    run(`tts-device:${providerId}`, async () => {
      await api.adminUpdateTtsProvider(providerId, { device: device || null });
      await refresh();
    });

  const setKind = (providerId: string, kind: TtsKind) =>
    run(`tts-kind:${providerId}`, async () => {
      const previousKind = providers.find((p) => p.id === providerId)?.kind;
      await api.adminUpdateTtsProvider(providerId, { kind });
      setNotice(previousKind !== kind ? engineSwitchWarning(previousKind, kind) : "Engine updated.");
      await refresh();
    });

  const removeProvider = (providerId: string, name: string) => {
    if (!window.confirm(`Delete speech provider "${name}"? Routes must be moved first.`)) return;
    void run(`tts-delete:${providerId}`, async () => {
      await api.adminDeleteTtsProvider(providerId);
      await refresh();
    });
  };

  return (
    <div className="mt-6 space-y-6">
      <Notice error={error} />
      {notice && (
        <p className="rounded-lg border border-mist-400/30 bg-mist-400/5 px-4 py-3 text-sm text-mist-300">{notice}</p>
      )}

      <div className="rounded-lg border border-ink-800 p-4">
        <h2 className="font-semibold">Speech synthesis</h2>
        <p className="mt-1 text-sm text-mist-400">
          Choose the local TTS engine and execution device. Configuration is read per render —
          no restart. Render keys include the engine and model, so switching produces a new
          generation; old audio remains playable.
        </p>
        <p className="mt-2 text-xs text-mist-500">
          GPU execution provider available: <strong>{config?.gpu_available ? "yes" : "no"}</strong>
          {" · "}GPU hardware detected: <strong>{config?.gpu_hardware ? "yes" : "no"}</strong>
          {config?.gpu_hardware && !config?.gpu_available && (
            <span> — install the GPU build (onnxruntime-gpu / kokoro-gpu) to use it.</span>
          )}
          {" · "}unset device prefers GPU when usable, else CPU.
        </p>

        <div className="mt-4 flex flex-wrap items-end gap-2">
          <label className="text-sm">Engine
            <select className="input mt-1" value={selectedProvider}
              onChange={(e) => setSelectedProvider(e.target.value)}>
              {providers.map((p) => <option key={p.id} value={p.id}>{p.name} ({p.kind})</option>)}
            </select>
          </label>
          <label className="text-sm">Fallback
            <select className="input mt-1" value={selectedFallback}
              onChange={(e) => setSelectedFallback(e.target.value)}>
              <option value="">none</option>
              {providers.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
            </select>
          </label>
          <button className="btn" type="button" disabled={busy === "tts-route"} onClick={() => void saveRoute()}>
            Save routing
          </button>
        </div>
      </div>

      <div className="rounded-lg border border-ink-800 p-4">
        <h3 className="text-sm font-semibold">Add speech provider</h3>
        <div className="mt-3 grid gap-2 sm:grid-cols-2">
          <label className="text-sm">Name
            <input className="input mt-1 w-full" value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })} />
          </label>
          <label className="text-sm">Engine
            <select className="input mt-1 w-full" value={form.kind}
              onChange={(e) => setForm({ ...form, kind: e.target.value as TtsKind })}>
              <option value="supertonic3">Supertonic 3 (44.1 kHz, 31 languages)</option>
              <option value="kokoro">Kokoro-82M (24 kHz)</option>
              <option value="fake">Deterministic fake</option>
              <option value="auto">Auto (best available)</option>
            </select>
          </label>
          <label className="text-sm">Device
            <select className="input mt-1 w-full" value={form.device}
              onChange={(e) => setForm({ ...form, device: e.target.value as TtsDevice | "" })}>
              <option value="">inherit (prefer GPU)</option>
              <option value="auto">auto</option>
              <option value="gpu">gpu</option>
              <option value="cpu">cpu</option>
            </select>
          </label>
          <label className="text-sm">Model directory (optional)
            <input className="input mt-1 w-full" value={form.model_dir}
              placeholder="models/ or a downloaded asset dir"
              onChange={(e) => setForm({ ...form, model_dir: e.target.value })} />
          </label>
          {form.kind === "supertonic3" && (
            <label className="text-sm">Quality steps (5–12, default 8)
              <input className="input mt-1 w-full" type="number" min={2} max={12} value={form.total_steps}
                onChange={(e) => setForm({ ...form, total_steps: e.target.value })} />
            </label>
          )}
        </div>
        <button className="btn mt-3" type="button" disabled={busy === "tts-add" || !form.name.trim()}
          onClick={() => void addProvider()}>Add provider</button>
      </div>

      <div className="space-y-2">
        {providers.map((provider) => (
          <div key={provider.id} className="rounded-lg border border-ink-800 p-3">
            <div className="flex flex-wrap items-center gap-3">
              <span className="font-medium">{provider.name}</span>
              <span className="text-xs text-mist-500">{provider.kind}</span>
              <label className="text-sm">Engine
                <select className="input ml-1" value={provider.kind}
                  onChange={(e) => void setKind(provider.id, e.target.value as TtsKind)}>
                  <option value="supertonic3">supertonic3</option>
                  <option value="kokoro">kokoro</option>
                  <option value="fake">fake</option>
                  <option value="auto">auto</option>
                </select>
              </label>
              <label className="text-sm">Device
                <select className="input ml-1" value={provider.device ?? ""}
                  onChange={(e) => void setDevice(provider.id, e.target.value as TtsDevice | "")}>
                  <option value="">inherit (prefer GPU)</option>
                  <option value="auto">auto</option>
                  <option value="gpu">gpu</option>
                  <option value="cpu">cpu</option>
                </select>
              </label>
              <span className="text-xs text-mist-500">{provider.enabled ? "enabled" : "disabled"}</span>
              <button className="btn" type="button" disabled={busy === `tts-delete:${provider.id}`}
                onClick={() => removeProvider(provider.id, provider.name)}>Delete</button>
            </div>
            {provider.model_dir && (
              <p className="mt-1 font-mono text-xs text-mist-500">{provider.model_dir}</p>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}
