"use client";

/**
 * Phase D admin plane. Every tab reads its data from the typed admin API client; mutations
 * always require a typed reason and are recorded in the server's append-only audit trail.
 */
import Link from "next/link";
import { ArrowRight, X } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import type {
  AdminAction,
  AdminBudget,
  AdminBudgetPage,
  AdminCharacter,
  AdminJob,
  AdminOverview,
  AdminWork,
  BookDetail,
  FeatureFlag,
  JobEvent,
  KillSwitch,
  LLMConfigPage,
  LLMProbeResult,
  SharedModelQuotaPage,
  SystemStatus,
  TTSConfigPage,
  ProviderInfo,
} from "@aab/contracts";
import { Header } from "@/components/Header";
import { api, getAdminToken, messageOf, setAdminToken } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { shortDate, timeUntil } from "@/lib/format";
import { useHealth } from "@/lib/useHealth";

type Tab = "overview" | "system" | "users" | "jobs" | "books" | "spend" | "flags" | "providers" | "models" | "speech";

const TABS: Array<{ id: Tab; label: string }> = [
  { id: "overview", label: "Overview" },
  { id: "system", label: "System" },
  { id: "users", label: "Users" },
  { id: "jobs", label: "Jobs" },
  { id: "books", label: "Books" },
  { id: "spend", label: "Spend" },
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

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" ? (value as Record<string, unknown>) : {};
}

function asText(value: unknown): string {
  return typeof value === "string" || typeof value === "number" ? String(value) : "—";
}

const EVENT_TONE: Record<string, string> = {
  failed: "text-rose-300",
  "tts.text_invalid": "text-rose-300",
  provider_fallback: "text-amber-300",
  "audio.master": "text-sky-300",
};

/**
 * Durable events carry small, redacted detail objects. Show the operationally useful
 * parts as a sentence instead of a raw JSON wall, and keep unknown events printable.
 */
function describeEvent(event: JobEvent): string {
  const detail = asRecord(event.detail);
  switch (event.event) {
    case "provider_fallback": {
      const from = asRecord(detail.from);
      const to = asRecord(detail.to);
      const reason = asRecord(detail.reason);
      const batch = asRecord(detail.batch);
      const fake = to.fake === true ? " (fake)" : "";
      return `${asText(from.id)} → ${asText(to.id)}${fake} · ${asText(reason.message)} · lines ${asText(batch.first_ordinal)}–${asText(batch.last_ordinal)}`;
    }
    case "tts.text_invalid": {
      const provider = asRecord(detail.provider);
      return `segment ${asText(detail.ordinal)} unreadable by ${asText(provider.id)} (${asText(detail.unsupported_count)} unsupported)`;
    }
    case "failed": {
      const retry = detail.retryable === true ? " · will retry" : "";
      return `${asText(detail.code)}: ${asText(detail.message)}${retry}`;
    }
    case "tts.render_summary":
      return `${asText(detail.segments)} segments · ${asText(detail.cached)} cached · ${asText(detail.synthesized)} synthesized · ${asText(detail.fallbacks)} fallback(s) · ${asText(detail.fake_segments)} fake`;
    case "audio.master": {
      const rates = Object.entries(asRecord(detail.rates))
        .map(([rate, count]) => `${asText(count)}×${rate} Hz`)
        .join(", ");
      return `normalised ${asText(detail.normalized)} input(s) · ${rates || "no rates"}`;
    }
    default:
      return fmtValue(event.detail);
  }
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

const KILL_MODES: { id: KillSwitch["mode"]; label: string; hint: string }[] = [
  { id: "normal", label: "Normal", hint: "Everything runs" },
  { id: "cache_only", label: "Cache only", hint: "No provider calls; queued jobs pause" },
  { id: "hard_stop", label: "Hard stop", hint: "Also cancels in-flight batches" },
];

const KILL_STYLES: Record<KillSwitch["mode"], string> = {
  normal: "bg-mint-400/15 text-mint-300",
  cache_only: "bg-amber-400/15 text-amber-200",
  hard_stop: "bg-rose-400/15 text-rose-300",
};

function KillSwitchCard() {
  const [state, setState] = useState<KillSwitch | null>(null);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      setState(await api.adminKillSwitch());
    } catch (err) {
      setError(messageOf(err));
    }
  }, []);

  useEffect(() => {
    void load();
    const timer = setInterval(() => void load(), 5000);
    return () => clearInterval(timer);
  }, [load]);

  const apply = async (mode: KillSwitch["mode"]) => {
    const label = KILL_MODES.find((item) => item.id === mode)?.label ?? mode;
    if (mode !== "normal" && !window.confirm(
      `Engage “${label}”? New TTS/LLM provider calls stop within 5 seconds. ` +
      "Queued jobs pause and playback of cached audio continues.",
    )) return;
    setBusy(true);
    setError("");
    try {
      setState(await api.adminSetKillSwitch(mode, reason.trim() || null));
      setReason("");
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="panel p-5">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="text-sm font-semibold">Provider kill switch</h3>
        <span className={`rounded-full px-2 py-0.5 text-[11px] font-semibold ${
          state ? KILL_STYLES[state.mode] : "bg-ink-800 text-mist-400"
        }`}>
          {state?.mode ?? "loading…"}
        </span>
        <span className="ml-auto text-[11px] text-mist-500">5 s gate</span>
      </div>
      <p className="mt-1 text-xs text-mist-400">
        One brake for every TTS and LLM call. Workers re-check it before each request;
        cached playback is unaffected.
      </p>
      <div className="mt-3 grid gap-2 sm:grid-cols-3">
        {KILL_MODES.map((item) => {
          const active = state?.mode === item.id;
          return (
            <button
              key={item.id}
              type="button"
              disabled={busy || active}
              aria-pressed={active}
              onClick={() => void apply(item.id)}
              className={`rounded-lg border p-3 text-left transition-colors disabled:cursor-default ${
                active
                  ? "border-mint-400/50 bg-ink-800"
                  : "border-ink-700 hover:border-mist-500 hover:bg-ink-800/60"
              }`}
            >
              <span className="block text-sm font-semibold">{item.label}</span>
              <span className="mt-0.5 block text-[11px] leading-snug text-mist-400">
                {item.hint}
              </span>
            </button>
          );
        })}
      </div>
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <input
          className="field flex-1"
          placeholder="Reason (optional, audited)"
          maxLength={500}
          value={reason}
          onChange={(event) => setReason(event.target.value)}
        />
        {state?.updated_at && (
          <span className="text-[11px] text-mist-500">
            changed {shortDate(state.updated_at)}
          </span>
        )}
      </div>
      {error && <p className="mt-2 text-xs text-rose-400">{error}</p>}
    </div>
  );
}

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

      <KillSwitchCard />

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

/** Timeline of one job, rendered directly under its row. */
function JobTimeline({ jobId, events, onClose }: {
  jobId: string;
  events: JobEvent[];
  onClose: () => void;
}) {
  return (
    <div className="panel mt-4 p-5">
      <div className="flex items-center justify-between gap-4">
        <h3 className="text-sm font-semibold">Timeline · {jobId}</h3>
        <button type="button" className="text-mist-400 hover:text-mist-100"
                aria-label="Close timeline" onClick={onClose}>
          <X className="h-4 w-4" aria-hidden />
        </button>
      </div>
      {events.length === 0 ? (
        <p className="mt-3 text-sm text-mist-400">No events.</p>
      ) : (
        <ul className="mt-3 space-y-2 text-xs">
          {events.map((event, index) => (
            <li key={`${event.created_at}-${index}`} className="flex gap-3">
              <span className={`w-28 shrink-0 font-mono ${EVENT_TONE[event.event] ?? "text-mint-400"}`}>
                {event.event}
              </span>
              <span className="text-mist-400">{describeEvent(event)}</span>
              <span className="ml-auto shrink-0 text-mist-400">{shortDate(event.created_at)}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function JobRow({
  job,
  busy,
  confirm,
  detailId,
  events,
  onOpenDetail,
  onPause,
  onResume,
  onRetry,
  onCancel,
  onConfirm,
  onCancelConfirm,
  onCloseDetail,
}: {
  job: AdminJob;
  busy: boolean;
  confirm: { job: AdminJob; action: JobActionKind } | null;
  detailId: string | null;
  events: JobEvent[];
  onOpenDetail: (jobId: string) => void;
  onPause: (job: AdminJob) => void;
  onResume: (job: AdminJob) => void;
  onRetry: (job: AdminJob) => void;
  onCancel: (job: AdminJob) => void;
  onConfirm: (reason: string) => void;
  onCancelConfirm: () => void;
  onCloseDetail: () => void;
}) {
  return (
    <div className="py-3">
      <div className="flex flex-wrap items-center gap-3 text-sm">
        <button
          type="button"
          className="min-w-0 flex-1 text-left"
          onClick={() => onOpenDetail(job.id)}
        >
          <span className="font-mono text-xs text-mint-400">{job.id}</span>
          <span className="ml-2 text-mist-300">{job.kind}</span>
          <span className="ml-2 text-xs text-mist-400">{job.target_id}</span>
        </button>
        <StatusChip value={job.state} />
        {(job.event_counts?.provider_fallback ?? 0) > 0 && (
          <span
            className="rounded-full border border-amber-400/40 bg-amber-400/10 px-2 py-0.5 text-[11px] text-amber-300"
            title="Events in this job's timeline"
          >
            fallback ×{job.event_counts?.provider_fallback ?? 0}
          </span>
        )}
        <span className="text-xs text-mist-400">
          {job.progress}/{job.total} · {job.attempts}/{job.max_attempts}
        </span>
        {job.requested_by && (
          <span className="font-mono text-[11px] text-mist-500" title="requested by">
            {job.requested_by}
          </span>
        )}
        {job.request_ip && (
          <span className="font-mono text-[11px] text-mist-500" title="request address">
            {job.request_ip}
          </span>
        )}
        {job.kind === "tts.chapter"
          && (job.state === "queued" || job.state === "running") && (
          <button
            type="button"
            className="btn-ghost !px-2 !py-1 !text-xs"
            disabled={busy}
            onClick={() => onPause(job)}
            title="Pause after the current TTS batch"
          >
            Pause
          </button>
        )}
        {job.state === "paused" && (
          <button
            type="button"
            className="btn-ghost !px-2 !py-1 !text-xs"
            disabled={busy}
            onClick={() => onResume(job)}
          >
            Resume
          </button>
        )}
        {(job.state === "failed" || job.state === "cancelled" || job.state === "dead") && (
          <button
            type="button"
            className="btn-ghost !px-2 !py-1 !text-xs"
            onClick={() => onRetry(job)}
          >
            Retry
          </button>
        )}
        {(job.state === "queued" || job.state === "failed" || job.state === "dead"
          || job.state === "paused") && (
          <button
            type="button"
            className="btn-ghost !px-2 !py-1 !text-xs hover:!text-rose-300"
            onClick={() => onCancel(job)}
          >
            Cancel
          </button>
        )}
      </div>
      {confirm && confirm.job.id === job.id && (
        <ConfirmAction
          title={`${confirm.action === "retry" ? "Retry" : "Cancel"} job ${confirm.job.id}`}
          detail={`Current state: ${confirm.job.state}. This writes a job event and an audit row.`}
          busy={busy}
          onConfirm={onConfirm}
          onCancel={onCancelConfirm}
        />
      )}
      {detailId === job.id && (
        <JobTimeline jobId={detailId} events={events} onClose={onCloseDetail} />
      )}
    </div>
  );
}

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

  const pause = async (job: AdminJob) => {
    setBusy(true);
    setError("");
    try {
      await api.adminPauseJob(job.id);
      await load();
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setBusy(false);
    }
  };

  const resume = async (job: AdminJob) => {
    setBusy(true);
    setError("");
    try {
      await api.adminResumeJob(job.id);
      await load();
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setBusy(false);
    }
  };

  const pausedJobs = jobs.filter((job) => job.state === "paused");
  const listedJobs = jobs.filter((job) => job.state !== "paused");
  const rowProps = {
    busy,
    confirm,
    detailId,
    events,
    onOpenDetail: (jobId: string) => void openDetail(jobId),
    onPause: (job: AdminJob) => void pause(job),
    onResume: (job: AdminJob) => void resume(job),
    onRetry: (job: AdminJob) => setConfirm({ job, action: "retry" as JobActionKind }),
    onCancel: (job: AdminJob) => setConfirm({ job, action: "cancel" as JobActionKind }),
    onConfirm: (reason: string) => void act(reason),
    onCancelConfirm: () => setConfirm(null),
    onCloseDetail: () => setDetailId(null),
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
        <>
          {pausedJobs.length > 0 && (
            <section className="mt-4" aria-labelledby="paused-jobs-heading">
              <div className="mb-2 flex flex-wrap items-center gap-2">
                <h3 id="paused-jobs-heading" className="text-sm font-semibold">Paused</h3>
                <span className="badge">{pausedJobs.length}</span>
                <span className="text-xs text-mist-400">
                  Chapter TTS jobs · resume when you are ready
                </span>
              </div>
              <div className="panel divide-y divide-ink-800 px-5">
                {pausedJobs.map((job) => (
                  <JobRow key={job.id} job={job} {...rowProps} />
                ))}
              </div>
            </section>
          )}
          {listedJobs.length > 0 && (
            <div className="panel mt-4 divide-y divide-ink-800 px-5">
              {listedJobs.map((job) => (
                <JobRow key={job.id} job={job} {...rowProps} />
              ))}
            </div>
          )}
        </>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- audio refresh

type ChapterRow = BookDetail["chapters"][number];

/** One-line description of who reads a chapter's non-dialogue prose. */
function narrationLabel(chapter: ChapterRow): string {
  if (chapter.narration_override_character) {
    return `Override: ${chapter.narration_override_character}`;
  }
  const state = chapter.narration_state;
  if (!state) return "Not analysed yet";
  if (state.startsWith("shadow:")) {
    const inner = state.slice("shadow:".length);
    if (inner === "bound") return `Shadow: would use ${chapter.narration_character ?? "a POV"}`;
    if (inner === "third_person") return "Shadow: base narrator";
    return `Shadow: ${inner}`;
  }
  if (state === "bound" || state === "manual") {
    return `POV: ${chapter.narration_character ?? "a cast member"}`;
  }
  if (state === "third_person") return "Base narrator";
  return `Needs review (${state})`;
}

function isReviewState(chapter: ChapterRow): boolean {
  return ["unresolved", "mixed", "unclear"].includes(
    (chapter.narration_state ?? "").replace(/^shadow:/, ""),
  );
}

function StaleAudioControls({ work }: { work: AdminWork }) {
  const [detail, setDetail] = useState<BookDetail | null>(null);
  const [busy, setBusy] = useState(false);
  const [busyChapter, setBusyChapter] = useState<string | null>(null);
  const [showVoices, setShowVoices] = useState(false);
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

  const chapters = detail?.chapters ?? [];
  const stale = chapters.filter((chapter) => chapter.audio_stale);
  const cast = (detail?.cast ?? []).flatMap((member) =>
    member.character_id ? [{ id: member.character_id, name: member.name }] : []);
  const reviewCount = chapters.filter(isReviewState).length;
  const overrideCount = chapters.filter(
    (chapter) => chapter.narration_override_character).length;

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

  const setVoice = async (chapter: ChapterRow, characterId: string) => {
    const name = cast.find((member) => member.id === characterId)?.name;
    const reason = window.prompt(
      `Reason for setting "${chapter.title || `Chapter ${chapter.ordinal + 1}`}" ` +
      `to ${name ?? "automatic narration voice"}?\n\n` +
      "It applies on the next render; existing audio is left untouched.",
      "Narrative voice correction",
    );
    if (!reason || !reason.trim()) return;
    setBusyChapter(chapter.id);
    setError("");
    try {
      await api.adminSetChapterNarration(chapter.id, {
        character_id: characterId || null,
        reason: reason.trim(),
      });
      await load();
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setBusyChapter(null);
    }
  };

  if (!detail || chapters.length === 0) return null;
  return (
    <>
      {stale.length > 0 && (
        <div className="mt-3 rounded-lg border border-amber-400/30 bg-amber-400/5 p-3">
          <p className="text-xs text-amber-200">
            {stale.length} chapter{stale.length === 1 ? "" : "s"} need an audio refresh
            after a voice change.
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
      )}
      <div className="mt-3 rounded-lg border border-ink-700 p-3">
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            className="btn-ghost !py-1 !text-xs"
            aria-expanded={showVoices}
            onClick={() => setShowVoices((value) => !value)}
          >
            {showVoices ? "Hide" : "Show"} chapter narration voices
          </button>
          <span className="text-xs text-mist-400">
            {overrideCount} override{overrideCount === 1 ? "" : "s"}
            {reviewCount > 0 && <> · {reviewCount} need review</>}
          </span>
        </div>
        <Notice error={error} />
        {showVoices && (
          <ul className="mt-3 space-y-2">
            {chapters.map((chapter) => (
              <li key={chapter.id}
                  className="flex flex-wrap items-center gap-2 text-xs">
                <span className="min-w-40 flex-1 text-mist-200">
                  {chapter.title || `Chapter ${chapter.ordinal + 1}`}
                </span>
                <span className={
                  isReviewState(chapter) ? "text-amber-200"
                    : chapter.narration_state === "bound" ? "text-mint-300"
                      : "text-mist-400"
                }>
                  {narrationLabel(chapter)}
                </span>
                <select
                  className="field !w-44 !py-1"
                  value={chapter.narration_override_character_id ?? ""}
                  disabled={busyChapter === chapter.id}
                  aria-label={`Narration voice for ${chapter.title || `chapter ${chapter.ordinal + 1}`}`}
                  onChange={(event) => {
                    const value = event.target.value;
                    // Controlled select: if the operator cancels the reason prompt, snap
                    // back to the value the server actually has.
                    event.target.value = chapter.narration_override_character_id ?? "";
                    void setVoice(chapter, value);
                  }}
                >
                  <option value="">Automatic (model POV)</option>
                  {cast.map((member) => (
                    <option key={member.id} value={member.id}>{member.name}</option>
                  ))}
                </select>
              </li>
            ))}
          </ul>
        )}
      </div>
    </>
  );
}

// ---------------------------------------------------------------- books

function SeriesEditor({ work, onSaved }: { work: AdminWork; onSaved: () => Promise<void> }) {
  const [open, setOpen] = useState(false);
  const [title, setTitle] = useState(work.series_title ?? "");
  const [position, setPosition] = useState(
    work.series_position === null || work.series_position === undefined
      ? "" : String(work.series_position),
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const save = async (unlink = false) => {
    setBusy(true);
    setError("");
    try {
      await api.adminSetWorkSeries(work.id, {
        title: unlink ? null : title.trim() || null,
        author: work.author,
        position: unlink || !position.trim() ? null : Number(position),
        reason: unlink ? "unlink from series" : "admin series link",
      });
      setOpen(false);
      await onSaved();
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="mt-2">
      <button
        type="button"
        className="btn-ghost !py-1 !text-xs"
        onClick={() => setOpen((value) => !value)}
      >
        {work.series_title ? `Series: ${work.series_title}` : "Link series"}
        {work.series_position ? ` · Book ${work.series_position}` : ""}
      </button>
      {open && (
        <div className="mt-2 rounded-lg border border-ink-700 bg-ink-900/60 p-3">
          <p className="text-[11px] leading-relaxed text-mist-400">
            Characters with the same name or alias share one voice across every book in
            the series. Linking re-matches this cast immediately.
          </p>
          <div className="mt-2 flex flex-wrap items-end gap-2">
            <label className="grid flex-1 gap-1 text-xs text-mist-400">
              Series title
              <input
                className="field !py-1"
                placeholder="e.g. Pride and Prejudice"
                value={title}
                onChange={(event) => setTitle(event.target.value)}
              />
            </label>
            <label className="grid w-24 gap-1 text-xs text-mist-400">
              Book #
              <input
                className="field !py-1"
                type="number"
                min="0"
                value={position}
                onChange={(event) => setPosition(event.target.value)}
              />
            </label>
            <button
              type="button"
              className="btn !py-1 !text-xs"
              disabled={busy || !title.trim()}
              onClick={() => void save(false)}
            >
              Link
            </button>
            {work.series_title && (
              <button
                type="button"
                className="btn-ghost !py-1 !text-xs"
                disabled={busy}
                onClick={() => void save(true)}
              >
                Unlink
              </button>
            )}
          </div>
          {error && <p className="mt-2 text-xs text-rose-400">{error}</p>}
        </div>
      )}
    </div>
  );
}

function BooksTab() {
  const [works, setWorks] = useState<AdminWork[]>([]);
  const [drafts, setDrafts] = useState<Record<string, { shareable: boolean; status: string }>>({});
  const [reasons, setReasons] = useState<Record<string, string>>({});
  const [confirmId, setConfirmId] = useState<string | null>(null);
  const [deleteId, setDeleteId] = useState<string | null>(null);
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

  const remove = async (reason: string) => {
    if (!deleteId) return;
    setBusy(true);
    setError("");
    try {
      await api.adminDeleteWork(deleteId, reason);
      setDeleteId(null);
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
                  {work.chapters} chapter(s) · owner {work.owner_email || "unknown"} · id{" "}
                  <span className="font-mono">{work.owner_id || "none"}</span> · added{" "}
                  {shortDate(work.created_at)}
                  {work.voice_count > 0 && <> · {work.voice_count} voice profile(s)</>}
                  {work.voice_model_family && <> · cast for <span className="font-mono">{work.voice_model_family}</span></>}
                  {work.series_title && <> · series <span className="text-mist-200">{work.series_title}</span>{work.series_position ? ` #${work.series_position}` : ""}</>}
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
                  <button
                    type="button"
                    className="btn-ghost !py-1 !text-xs !text-rose-400"
                    disabled={busy}
                    onClick={() => setDeleteId(work.id)}
                    title="Permanently delete this book and every row and file derived from it"
                  >
                    Delete permanently
                  </button>
                  <SeriesEditor work={work} onSaved={load} />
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
                {deleteId === work.id && (
                  <ConfirmAction
                    title={`Delete ${work.title} permanently`}
                    detail={
                      "This removes the book, its chapters, audio, cast, voices, jobs and " +
                      "every user's library entry, then deletes its files. It cannot be undone."
                    }
                    busy={busy}
                    onConfirm={(reason) => void remove(reason)}
                    onCancel={() => setDeleteId(null)}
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

// ---------------------------------------------------------------- spend / budgets

function budgetLabel(ms: number): string {
  if (ms <= 0) return "unlimited";
  if (ms >= 3_600_000) return `${(ms / 3_600_000).toFixed(1)} h`;
  return `${Math.round(ms / 60_000)} min`;
}

function spentLabel(ms: number): string {
  if (ms <= 0) return "0 min";
  if (ms >= 3_600_000) return `${(ms / 3_600_000).toFixed(1)} h`;
  return `${Math.round(ms / 60_000)} min`;
}

function SpendTab() {
  const [page, setPage] = useState<AdminBudgetPage | null>(null);
  const [scope, setScope] = useState<"book" | "global">("book");
  const [entityId, setEntityId] = useState("");
  const [hours, setHours] = useState("1");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      setPage(await api.adminBudgets());
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  const save = async () => {
    const value = Number(hours);
    if (!Number.isFinite(value) || value <= 0) {
      setError("Enter a positive limit in hours.");
      return;
    }
    if (scope === "book" && !entityId.trim()) {
      setError("A per-book budget needs a work id (bk_…).");
      return;
    }
    setBusy(true);
    setError("");
    try {
      await api.adminSetBudget({
        scope,
        entity_id: scope === "global" ? "" : entityId.trim(),
        limit_ms: Math.round(value * 3_600_000),
      });
      setEntityId("");
      await load();
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setBusy(false);
    }
  };

  const remove = async (budget: AdminBudget) => {
    if (!window.confirm(
      `Delete the ${budget.scope} budget for “${budget.entity_id || "everyone"}”?`,
    )) return;
    setBusy(true);
    setError("");
    try {
      await api.adminDeleteBudget(budget.scope, budget.entity_id);
      await load();
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="mt-6 space-y-4">
      <div className="panel p-5">
        <h3 className="text-sm font-semibold">Spend caps</h3>
        <p className="mt-1 text-xs leading-relaxed text-mist-400">
          A render stops with <span className="font-mono text-[11px]">budget_exceeded</span> once
          a book — or the whole instance — has spent its allowance. Cached segments are
          reused, so a raised cap resumes where the last run stopped.
        </p>
        <div className="mt-4 grid gap-3 sm:grid-cols-[150px_1fr_140px_auto] sm:items-end">
          <label className="grid gap-1 text-xs text-mist-400">
            Scope
            <select
              className="field"
              value={scope}
              onChange={(event) => setScope(event.target.value as "book" | "global")}
            >
              <option value="book">Per book</option>
              <option value="global">Global</option>
            </select>
          </label>
          <label className="grid gap-1 text-xs text-mist-400">
            Work id
            <input
              className="field"
              placeholder={scope === "global" ? "— (global)" : "bk_…"}
              disabled={scope === "global"}
              value={scope === "global" ? "" : entityId}
              onChange={(event) => setEntityId(event.target.value)}
            />
          </label>
          <label className="grid gap-1 text-xs text-mist-400">
            Limit (hours)
            <input
              className="field"
              type="number"
              min="0.1"
              step="0.1"
              value={hours}
              onChange={(event) => setHours(event.target.value)}
            />
          </label>
          <button type="button" className="btn" disabled={busy} onClick={() => void save()}>
            Save cap
          </button>
        </div>
        {error && <p className="mt-3 text-xs text-rose-400">{error}</p>}
      </div>

      <div className="panel divide-y divide-ink-800 px-5">
        <h3 className="py-4 text-sm font-semibold">Active caps</h3>
        {loading && !page ? (
          <p className="py-4 text-sm text-mist-400">Loading budgets…</p>
        ) : !page || page.items.length === 0 ? (
          <p className="py-4 text-sm text-mist-400">
            No caps set. Rendering is unbounded by spend.
          </p>
        ) : (
          page.items.map((budget) => (
            <div key={`${budget.scope}:${budget.entity_id}`}
                 className="flex flex-wrap items-center gap-3 py-3 text-sm">
              <span className="chip">{budget.scope}</span>
              <span className="min-w-0 flex-1 truncate font-mono text-xs text-mist-300">
                {budget.entity_id || "everyone"}
              </span>
              <span className="tabular-nums text-mist-200">
                {spentLabel(budget.used_ms)} used / {budgetLabel(budget.limit_ms)}
              </span>
              <span className="h-1.5 w-24 overflow-hidden rounded-full bg-ink-800">
                <span
                  className={`block h-full ${
                    budget.limit_ms > 0 && budget.used_ms / budget.limit_ms >= 1
                      ? "bg-rose-400"
                      : budget.limit_ms > 0 && budget.used_ms / budget.limit_ms >= 0.8
                        ? "bg-amber-400"
                        : "bg-mint-400"
                  }`}
                  style={{
                    width: budget.limit_ms > 0
                      ? `${Math.min(100, Math.round((budget.used_ms / budget.limit_ms) * 100))}%`
                      : "0%",
                  }}
                />
              </span>
              <button
                type="button"
                className="btn-ghost !px-2 !py-1 !text-xs"
                disabled={busy}
                onClick={() => void remove(budget)}
              >
                Delete
              </button>
            </div>
          ))
        )}
      </div>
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

function fmtBytes(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let amount = value;
  let unit = 0;
  while (amount >= 1024 && unit < units.length - 1) {
    amount /= 1024;
    unit += 1;
  }
  return `${amount.toFixed(unit === 0 ? 0 : 1)} ${units[unit]}`;
}

function fmtUptime(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return "—";
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor((seconds % 86400) / 3600);
  return days ? `${days}d ${hours}h` : `${hours}h ${Math.floor((seconds % 3600) / 60)}m`;
}

function SystemTab() {
  const [system, setSystem] = useState<SystemStatus | null>(null);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    setError("");
    try {
      setSystem(await api.adminSystem());
    } catch (err) {
      setError(messageOf(err));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  if (error && !system) return <Notice error={error} />;
  if (!system) return <p className="mt-6 text-sm text-mist-400">Loading system status…</p>;

  const memory = system.memory;
  const storage = system.storage;
  const worker = system.worker;
  const budgetPct = storage.budget_bytes
    ? Math.min(100, Math.round((storage.media_bytes / storage.budget_bytes) * 100))
    : null;

  return (
    <div className="mt-6 space-y-4">
      <div className="flex flex-wrap items-center gap-3">
        <h2 className="text-sm font-semibold">Server</h2>
        <button type="button" className="btn-ghost !px-2 !py-1 !text-xs"
                onClick={() => void load()}>
          Refresh
        </button>
        <span className="text-xs text-mist-500">
          uptime {fmtUptime(system.uptime_seconds)} · {system.cpu_count ?? "?"} CPUs
          {system.load_average
            ? ` · load ${system.load_average.map((n) => n.toFixed(2)).join(" ")}`
            : ""}
        </span>
      </div>
      <Notice error={error} />

      <div className="grid gap-4 sm:grid-cols-2">
        <div className="panel p-4">
          <h3 className="text-xs font-semibold uppercase tracking-wide text-mist-400">Memory</h3>
          {memory ? (
            <>
              <p className="mt-2 text-sm">
                {fmtBytes(memory.used_bytes)} used of {fmtBytes(memory.total_bytes)}
              </p>
              <p className="mt-1 text-xs text-mist-400">
                {fmtBytes(memory.available_bytes)} available · swap{" "}
                {fmtBytes(memory.swap_used_bytes)} / {fmtBytes(memory.swap_total_bytes)}
              </p>
            </>
          ) : (
            <p className="mt-2 text-xs text-mist-400">Not available on this host.</p>
          )}
        </div>

        <div className="panel p-4">
          <h3 className="text-xs font-semibold uppercase tracking-wide text-mist-400">Storage</h3>
          <p className="mt-2 text-sm">
            {fmtBytes(storage.media_bytes)} of media
            {storage.budget_bytes ? ` / ${fmtBytes(storage.budget_bytes)} budget` : ""}
          </p>
          {budgetPct !== null && (
            <div className="mt-2 h-1.5 overflow-hidden rounded bg-ink-800">
              <div
                className={`h-full ${budgetPct >= 80 ? "bg-rose-400" : "bg-mint-400"}`}
                style={{ width: `${budgetPct}%` }}
              />
            </div>
          )}
          <p className="mt-1 text-xs text-mist-400">
            {storage.disk_free_bytes !== null && storage.disk_free_bytes !== undefined
              ? `${fmtBytes(storage.disk_free_bytes)} free on disk`
              : "No filesystem data."}
          </p>
        </div>

        <div className="panel p-4">
          <h3 className="text-xs font-semibold uppercase tracking-wide text-mist-400">Services</h3>
          <ul className="mt-2 space-y-1 text-sm">
            {(system.services ?? []).map((service) => (
              <li key={service.name} className="flex items-center justify-between gap-3">
                <span>{service.name}</span>
                <span className={
                  service.active
                    ? "text-mint-300"
                    : service.active === false
                      ? "text-rose-300"
                      : "text-mist-400"
                }>
                  {service.active === null || service.active === undefined
                    ? "unknown"
                    : service.active ? "active" : "inactive"}
                </span>
              </li>
            ))}
            <li className="flex items-center justify-between gap-3">
              <span>worker</span>
              <span className={worker.online ? "text-mint-300" : "text-rose-300"}>
                {worker.online
                  ? `${worker.state ?? "online"}${worker.model_loaded ? " · model loaded" : ""}`
                  : "offline"}
              </span>
            </li>
            {worker.rss_bytes ? (
              <li className="flex items-center justify-between gap-3 text-mist-400">
                <span>worker RSS</span>
                <span>{fmtBytes(worker.rss_bytes)}</span>
              </li>
            ) : null}
          </ul>
        </div>

        <div className="panel p-4">
          <h3 className="text-xs font-semibold uppercase tracking-wide text-mist-400">Thermals</h3>
          <p className="mt-2 text-sm">
            {system.temperature_c !== null && system.temperature_c !== undefined
              ? `${system.temperature_c} °C`
              : "Not available"}
          </p>
          <p className="mt-1 text-xs text-mist-400">{system.throttled ?? "no throttle data"}</p>
          <p className="mt-1 text-xs text-mist-400">API RSS {fmtBytes(system.api_rss_bytes)}</p>
        </div>
      </div>

      <Counts label="Queue" counts={system.queue ?? {}} />
    </div>
  );
}

function UsersTab() {
  const [page, setPage] = useState<SharedModelQuotaPage | null>(null);
  const [books, setBooks] = useState("1");
  const [chapters, setChapters] = useState("2");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(async () => {
    const next = await api.adminSharedModelQuota();
    setPage(next);
    setBooks(String(next.limits.books_per_week));
    setChapters(String(next.limits.chapters_per_day));
    return next;
  }, []);

  useEffect(() => {
    let cancelled = false;
    void refresh().catch((err) => {
      if (!cancelled) setError(messageOf(err));
    });
    return () => { cancelled = true; };
  }, [refresh]);

  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    const nextBooks = Number(books);
    const nextChapters = Number(chapters);
    if (!Number.isInteger(nextBooks) || nextBooks < 1 ||
        !Number.isInteger(nextChapters) || nextChapters < 1) {
      setError("Choose whole numbers of at least 1.");
      return;
    }
    if (!window.confirm(
      `Use ${nextBooks} book(s) per week and ${nextChapters} chapter(s) per day for the shared model?`,
    )) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await api.adminSetSharedModelQuota({
        books_per_week: nextBooks,
        chapters_per_day: nextChapters,
        reason: "changed from admin console",
      });
      setNotice("Shared-model limits saved.");
      await refresh();
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="mt-6 space-y-6">
      <Notice error={error} />
      {notice && (
        <p className="rounded-lg border border-mist-400/30 bg-mist-400/5 px-4 py-3 text-sm text-mist-300">
          {notice}
        </p>
      )}

      <section className="panel p-5" aria-label="Shared model limits">
        <h2 className="text-lg font-semibold">Shared model limits</h2>
        <p className="mt-1 text-sm text-mist-400">
          Rolling allowances for accounts without a provider of their own. Both apply at
          once; uploads, preparation and chapter audio count. Administrators, the operator
          token and accounts with their own provider are exempt, and a failed job returns
          its slot.
        </p>
        <form className="mt-4 flex flex-wrap items-end gap-3" onSubmit={(event) => void save(event)}>
          <label className="text-sm">Books per week
            <input
              className="input mt-1 block w-28"
              type="number"
              min={1}
              max={100}
              value={books}
              onChange={(event) => setBooks(event.target.value)}
            />
          </label>
          <label className="text-sm">Chapters per day
            <input
              className="input mt-1 block w-28"
              type="number"
              min={1}
              max={1000}
              value={chapters}
              onChange={(event) => setChapters(event.target.value)}
            />
          </label>
          <button className="btn" type="submit" disabled={busy}>
            {busy ? "Saving…" : "Save limits"}
          </button>
        </form>
      </section>

      <section className="panel p-5" aria-label="Account usage">
        <h2 className="text-lg font-semibold">Account usage</h2>
        <p className="mt-1 text-sm text-mist-400">
          Current rolling-window usage for every account. Reset times are when the oldest
          counted item leaves the window.
        </p>
        {(page?.items ?? []).length === 0 ? (
          <p className="mt-3 text-sm text-mist-400">No accounts yet.</p>
        ) : (
          <div className="mt-4 overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="text-xs uppercase tracking-wide text-mist-500">
                <tr>
                  <th className="py-2 pr-4 font-semibold">Account</th>
                  <th className="py-2 pr-4 font-semibold">Provider</th>
                  <th className="py-2 pr-4 font-semibold">Books this week</th>
                  <th className="py-2 font-semibold">Chapters today</th>
                </tr>
              </thead>
              <tbody>
                {(page?.items ?? []).map((item) => (
                  <tr key={item.user_id} className="border-t border-ink-800">
                    <td className="py-2 pr-4">
                      <span className="font-medium">{item.email}</span>
                      <span className="badge ml-2">{item.role}</span>
                    </td>
                    <td className="py-2 pr-4 text-mist-400">
                      {item.own_provider ? "Own provider" : "Shared model"}
                    </td>
                    <td className="py-2 pr-4">
                      {item.books_used} of {page?.limits.books_per_week}
                      {item.book_resets_at ? (
                        <span className="ml-1 text-xs text-mist-500">
                          · resets in {timeUntil(item.book_resets_at)}
                        </span>
                      ) : null}
                    </td>
                    <td className="py-2">
                      {item.chapters_used} of {page?.limits.chapters_per_day}
                      {item.chapter_resets_at ? (
                        <span className="ml-1 text-xs text-mist-500">
                          · resets in {timeUntil(item.chapter_resets_at)}
                        </span>
                      ) : null}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}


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
  const [userProbes, setUserProbes] = useState<Record<string, LLMProbeResult>>({});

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

  const testUserConfig = (userId: string) => run(`user-probe:${userId}`, async () => {
    const result = await api.adminProbeUserLlmConfig(userId);
    setUserProbes((current) => ({ ...current, [userId]: result }));
  });

  const toggleSharedAccess = () => {
    const next = !config?.shared_access;
    if (!window.confirm(
      next
        ? "Let accounts without their own provider use these routes?"
        : "Stop sharing these routes with accounts? Accounts without their own provider will not be able to prepare books.",
    )) return;
    void run("shared-access", async () => {
      await api.adminSetLlmSharedAccess(next, "changed from admin console");
      setNotice(next
        ? "Shared access is on."
        : "Shared access is off. Only accounts with their own provider can prepare books.");
      await refresh();
    });
  };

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

      <section className="panel p-5" aria-label="Shared model access">
        <div className="flex flex-wrap items-baseline gap-3">
          <h2 className="text-lg font-semibold">Shared model access</h2>
          <span className={`badge ${config?.shared_access ? "badge-gold" : ""}`}>
            {config?.shared_access ? "on" : "off"}
          </span>
          <button
            className="btn ml-auto"
            type="button"
            disabled={busy === "shared-access" || !config}
            onClick={toggleSharedAccess}
          >
            {busy === "shared-access"
              ? "Saving…"
              : config?.shared_access
                ? "Turn off"
                : "Turn on"}
          </button>
        </div>
        <p className="mt-1 text-sm text-mist-400">
          When on, accounts without their own provider use the routes above. Administrators
          and server jobs always use those routes. Turning this off requires every other
          account to connect its own provider before it can prepare books.
        </p>
      </section>

      <section className="panel p-5" aria-label="Account providers">
        <h2 className="text-lg font-semibold">Account providers</h2>
        <p className="mt-1 text-sm text-mist-400">
          Providers connected by accounts, shown for oversight. Keys are never displayed,
          and these routes are only used for that account's own jobs.
        </p>
        {(config?.user_configs ?? []).length === 0 ? (
          <p className="mt-3 text-sm text-mist-400">No account has its own provider yet.</p>
        ) : (
          <ul className="mt-4 space-y-3">
            {(config?.user_configs ?? []).map((entry) => {
              const probe = userProbes[entry.user_id];
              return (
                <li key={entry.user_id} className="rounded-lg border border-ink-800 p-4">
                  <div className="flex flex-wrap items-baseline gap-3">
                    <span className="font-semibold">{entry.email}</span>
                    <span className="badge">{entry.role}</span>
                    <span className="text-xs text-mist-400">
                      {entry.kind} · {entry.model} · {entry.timeout_s}s
                    </span>
                    {!entry.enabled && <span className="badge">disabled</span>}
                    <span className="ml-auto text-xs text-mist-400">
                      {entry.has_key ? `key ${entry.key_hint ?? "set"}` : "no key"}
                    </span>
                  </div>
                  <p className="mt-1 break-all text-xs text-mist-400">{entry.base_url}</p>
                  <p className="mt-1 font-mono text-[11px] text-mist-500">
                    {entry.user_id} · updated {shortDate(entry.updated_at)}
                  </p>
                  <div className="mt-3 flex flex-wrap items-center gap-2">
                    <button
                      className="btn"
                      type="button"
                      disabled={busy === `user-probe:${entry.user_id}`}
                      onClick={() => void testUserConfig(entry.user_id)}
                    >
                      {busy === `user-probe:${entry.user_id}` ? "Testing…" : "Test"}
                    </button>
                    {probe && (
                      <span className={`text-xs ${probe.ok ? "text-emerald-300" : "text-rose-300"}`}>
                        {probe.ok
                          ? `OK${probe.latency_ms != null ? ` · ${probe.latency_ms} ms` : ""}`
                          : `Failed: ${probe.error ?? "unknown"}`}
                      </span>
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
        )}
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
            {tab === "system" && <SystemTab />}
            {tab === "users" && <UsersTab />}
            {tab === "jobs" && <JobsTab />}
            {tab === "books" && <BooksTab />}
            {tab === "spend" && <SpendTab />}
            {tab === "flags" && <FlagsTab />}
            {tab === "providers" && <ProvidersTab />}
            {tab === "models" && <LanguageModelsTab />}
            {tab === "speech" && <SpeechSynthesisTab />}
          </>
        )}

        <Link href="/" className="link mt-8 inline-flex items-center gap-1 text-sm">
          Back to the catalogue
          <ArrowRight className="h-3 w-3" aria-hidden />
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
