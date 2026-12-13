/**
 * Typed browser client. All shapes come from `@aab/contracts`, generated from the FastAPI
 * OpenAPI schema — there are no hand-written copies of API types in this app.
 *
 * Calls are same-origin: `next.config.ts` rewrites `/api/*` and `/media/*` to the Python API,
 * which also keeps the HttpOnly refresh cookie on its `/api/v1/auth` path.
 */
import type {
  AdminBudget,
  AdminBudgetPage,
  AdminBudgetSet,
  AdminCharacter,
  AdminJob,
  AdminJobDetail,
  AdminJobPage,
  AdminOverview,
  AdminSeries,
  AdminSeriesDetail,
  AdminSeriesPage,
  AdminWork,
  AdminWorkDeletion,
  AdminWorkPage,
  AuthStatus,
  BookDetail,
  BookMetadataPreview,
  BookPage,
  BookProgress,
  BookmarkCreate,
  BookmarkList,
  BookmarkOut,
  CatalogueHighlights,
  CatalogueImportResult,
  CatalogueSearchPage,
  ChapterManifest,
  ChapterNarrationResult,
  ChapterNarrationSet,
  Credentials,
  FeatureFlag,
  FlagValue,
  GenerateResult,
  Health,
  HiddenBookPage,
  JobAction,
  JobStatus,
  KillSwitch,
  LLMConfigPage,
  LLMModelsPage,
  LLMProbeResult,
  LLMProviderCreate,
  LLMProviderInfo,
  LLMProviderUpdate,
  LLMRouteInfo,
  LLMRouteSet,
  LLMSharedAccessInfo,
  LibraryEntry,
  LibraryPage,
  MyBookPage,
  ProgressState,
  ProgressUpdate,
  PasswordChange,
  ProviderInfo,
  RenderPending,
  RenderRequest,
  SharedModelQuotaInfo,
  SharedModelQuotaPage,
  SharedModelQuotaSet,
  SystemStatus,
  TTSConfigPage,
  TTSProviderCreate,
  TTSProviderInfo,
  TTSProviderUpdate,
  TTSRouteInfo,
  TTSRouteSet,
  TokenPair,
  UploadResult,
  UserLLMConfigSet,
  UserLLMProbe,
  UserLLMStatus,
  UserNarrationInfo,
  UserOut,
  VoiceRecastPayload,
  VoiceRecastResult,
  WorkUpdate,
} from "@aab/contracts";

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

/** Access token lives in memory only; the refresh token stays in an HttpOnly cookie. */
let accessToken: string | null = null;
export const setAccessToken = (token: string | null): void => {
  accessToken = token;
};
export const getAccessToken = (): string | null => accessToken;

/**
 * Operator token is the legacy single-operator gate; kept for the zero-config launch.
 * Held in module memory only — never localStorage — so a script on the page cannot
 * lift it and it is gone on reload. Admins re-enter it each session.
 */
let adminToken = "";
export const getAdminToken = (): string => adminToken;
export const setAdminToken = (token: string): void => {
  adminToken = token;
};

async function parseBody(res: Response): Promise<unknown> {
  const text = await res.text();
  if (!text) return undefined;
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

function errorInfo(body: unknown, fallback: string): { code: string; message: string } {
  if (body && typeof body === "object") {
    const b = body as Record<string, unknown>;
    return {
      code: typeof b.code === "string" ? b.code : "http_error",
      message:
        typeof b.message === "string"
          ? b.message
          : typeof b.detail === "string"
            ? b.detail
            : fallback,
    };
  }
  return { code: "http_error", message: fallback };
}

/** Session expired / invalid: clear the token and tell listeners to sign out. */
const authExpiredListeners = new Set<() => void>();
export function onAuthExpired(cb: () => void): () => void {
  authExpiredListeners.add(cb);
  return () => { authExpiredListeners.delete(cb); };
}
function emitAuthExpired(): void {
  accessToken = null;
  sessionPossible = false;
  for (const listener of authExpiredListeners) { try { listener(); } catch { /* noop */ } }
}

const isAuthPath = (path: string): boolean => path.startsWith("/api/v1/auth/");

/**
 * Whether a refresh attempt could succeed. The refresh token is HttpOnly, so the
 * client cannot see it; `/auth/status` reports it on boot and login/logout keep this
 * in sync. Without it an anonymous visit would fire a doomed refresh (and a 401 in
 * the console) on every page load.
 */
let sessionPossible = false;
export function setSessionPossible(value: boolean): void {
  sessionPossible = value;
}

/** Try a single silent refresh; on success install the new access token. */
async function tryRefresh(): Promise<boolean> {
  if (!sessionPossible) return false;
  try {
    const pair = await refreshOnce();
    setAccessToken(pair.access_token);
    return true;
  } catch {
    sessionPossible = false;
    return false;
  }
}

async function rawOnce<T>(
  path: string,
  init: RequestInit = {},
): Promise<{ status: number; data: T }> {
  const headers = new Headers(init.headers);
  if (accessToken) headers.set("Authorization", `Bearer ${accessToken}`);
  const admin = getAdminToken();
  if (admin) headers.set("x-admin-token", admin);

  let res: Response;
  try {
    res = await fetch(path, { ...init, headers, credentials: "include" });
  } catch {
    throw new ApiError(0, "network_error", "Cannot reach the audio service. Is the API running?");
  }

  const body = await parseBody(res);
  if (!res.ok) {
    const { code, message } = errorInfo(body, `Request failed (${res.status})`);
    throw new ApiError(res.status, code, message);
  }
  return { status: res.status, data: body as T };
}

/**
 * Any 401 on a protected route triggers one silent refresh + retry. If the refresh
 * fails (expired/rotated/revoked token), the session is signed out. Auth routes are
 * never retried so a failed refresh cannot recurse.
 */
async function raw<T>(
  path: string,
  init: RequestInit = {},
): Promise<{ status: number; data: T }> {
  try {
    return await rawOnce<T>(path, init);
  } catch (err) {
    if (err instanceof ApiError && err.status === 401 && !isAuthPath(path)) {
      const refreshed = await tryRefresh();
      if (refreshed) return rawOnce<T>(path, init);
      emitAuthExpired();
    }
    throw err;
  }
}

async function call<T>(path: string, init: RequestInit = {}): Promise<T> {
  return (await raw<T>(path, init)).data;
}

// JSON body only: the caller owns the HTTP method. Setting a method here silently
// overrode PUT/PATCH when callers spread this helper after their own `method`.
const jsonBody = (body: unknown): RequestInit => ({
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

export const api = {
  health: () => call<Health>("/api/v1/health"),

  changePassword: (payload: PasswordChange) =>
    call<void>("/api/v1/auth/password", { method: "POST", ...jsonBody(payload) }),

  exportAccount: () => call<Record<string, unknown>>("/api/v1/auth/export"),

  books: (offset = 0, limit = 100) =>
    call<BookPage>(
      `/api/v1/books?${new URLSearchParams({ offset: String(offset), limit: String(limit) })}`,
    ),

  book: (id: string) => call<BookDetail>(`/api/v1/books/${encodeURIComponent(id)}`),

  upload: (form: FormData) =>
    call<UploadResult>("/api/v1/books", { method: "POST", body: form }),

  inspectBook: (form: FormData) =>
    call<BookMetadataPreview>("/api/v1/books/inspect", { method: "POST", body: form }),

  catalogueSearch: (query: string) =>
    call<CatalogueSearchPage>(
      `/api/v1/catalogue/search?q=${encodeURIComponent(query)}`,
    ),

  catalogueHighlights: () =>
    call<CatalogueHighlights>("/api/v1/catalogue/highlights"),

  importCatalogue: (
    adapterId: string,
    identifier: string,
    metadata?: { title?: string; author?: string | null; language?: string },
  ) =>
    call<CatalogueImportResult>("/api/v1/catalogue/import", {
      method: "POST",
      ...jsonBody({ adapter_id: adapterId, identifier, ...metadata }),
    }),

  generate: (bookId: string) =>
    call<GenerateResult>(`/api/v1/books/${encodeURIComponent(bookId)}/generate`, {
      method: "POST",
    }),

  /** GET is 200 with a manifest, or 202 with the live render state. */
  renderStatus: (chapterId: string) =>
    raw<ChapterManifest | RenderPending>(
      `/api/v1/chapters/${encodeURIComponent(chapterId)}/audio`,
    ),

  render: (chapterId: string, options?: { force?: boolean; rebuild?: boolean; reason?: string }) =>
    call<RenderRequest>(`/api/v1/chapters/${encodeURIComponent(chapterId)}/audio`, {
      method: "POST",
      ...(options ? jsonBody(options) : {}),
    }),

  job: (jobId: string) => call<JobStatus>(`/api/v1/jobs/${encodeURIComponent(jobId)}`),

  register: (credentials: Credentials & { display_name?: string }) =>
    call<TokenPair>("/api/v1/auth/register", { method: "POST", ...jsonBody(credentials) }),

  login: (credentials: Credentials) =>
    call<TokenPair>("/api/v1/auth/login", { method: "POST", ...jsonBody(credentials) }),

  /** Relies on the HttpOnly cookie; no Authorization header is needed. */
  refresh: () => call<TokenPair>("/api/v1/auth/refresh", { method: "POST" }),

  /** Whether accounts are enabled and whether a refresh cookie is present. */
  authStatus: () => call<AuthStatus>("/api/v1/auth/status"),

  logout: () => call<void>("/api/v1/auth/logout", { method: "POST" }),

  me: () => call<UserOut>("/api/v1/auth/me"),

  /** The only profile field: a display name (null clears it). */
  updateProfile: (payload: { display_name: string | null }) =>
    call<UserOut>("/api/v1/auth/me", { method: "PATCH", ...jsonBody(payload) }),

  completeOnboarding: () =>
    call<UserOut>("/api/v1/auth/onboarding/complete", { method: "POST" }),

  myBooks: () => call<MyBookPage>("/api/v1/me/books"),

  setMyNarration: (bookId: string, chapterOrdinal: number, characterId: string) =>
    call<UserNarrationInfo>(
      `/api/v1/me/books/${encodeURIComponent(bookId)}/chapters/${chapterOrdinal}/narration`,
      { method: "PUT", ...jsonBody({ character_id: characterId }) },
    ),

  clearMyNarration: (bookId: string, chapterOrdinal: number) =>
    call<UserNarrationInfo>(
      `/api/v1/me/books/${encodeURIComponent(bookId)}/chapters/${chapterOrdinal}/narration`,
      { method: "DELETE" },
    ),

  llmStatus: () => call<UserLLMStatus>("/api/v1/me/llm/config"),

  saveLlmConfig: (payload: UserLLMConfigSet) =>
    call<UserLLMStatus>("/api/v1/me/llm/config", {
      method: "PUT",
      ...jsonBody(payload),
    }),

  deleteLlmConfig: () =>
    call<UserLLMStatus>("/api/v1/me/llm/config", { method: "DELETE" }),

  probeLlmConfig: () =>
    call<UserLLMProbe>("/api/v1/me/llm/probe", { method: "POST" }),

  library: () => call<LibraryPage>("/api/v1/library"),

  libraryAdd: (workId: string) =>
    call<LibraryEntry>(`/api/v1/library/works/${encodeURIComponent(workId)}`, {
      method: "POST",
    }),

  libraryRemove: (workId: string) =>
    call<void>(`/api/v1/library/works/${encodeURIComponent(workId)}`, { method: "DELETE" }),

  hiddenBooks: () => call<HiddenBookPage>("/api/v1/library/hidden"),

  hideBook: (workId: string) =>
    call<void>(`/api/v1/library/works/${encodeURIComponent(workId)}/hide`, {
      method: "POST",
    }),

  unhideBook: (workId: string) =>
    call<void>(`/api/v1/library/works/${encodeURIComponent(workId)}/hide`, {
      method: "DELETE",
    }),

  progress: (chapterId: string) =>
    call<ProgressState | null>(`/api/v1/library/progress/${encodeURIComponent(chapterId)}`),

  saveProgress: (chapterId: string, update: ProgressUpdate,
                 options?: { keepalive?: boolean }) =>
    call<ProgressState>(`/api/v1/library/progress/${encodeURIComponent(chapterId)}`, {
      method: "PUT",
      ...jsonBody(update),
      // A pagehide flush must outlive the document.
      keepalive: options?.keepalive,
    }),

  bookProgress: (workId: string) =>
    call<BookProgress>(`/api/v1/library/works/${encodeURIComponent(workId)}/progress`),

  bookmarks: () => call<BookmarkList>("/api/v1/library/bookmarks"),

  saveBookmark: (chapterId: string, update: BookmarkCreate) =>
    call<BookmarkOut>(`/api/v1/library/bookmarks/${encodeURIComponent(chapterId)}`, {
      method: "POST",
      ...jsonBody(update),
    }),

  deleteBookmark: (chapterId: string) =>
    call<void>(`/api/v1/library/bookmarks/${encodeURIComponent(chapterId)}`, {
      method: "DELETE",
    }),

  // ---- Phase D admin plane (canonical v1 only; gated by operator/admin credentials) ----

  adminOverview: () => call<AdminOverview>("/api/v1/admin/overview"),

  adminSystem: () => call<SystemStatus>("/api/v1/admin/system"),

  adminJobs: (
    filters: { state?: string; kind?: string; limit?: number; offset?: number } = {},
  ) => {
    const query = new URLSearchParams();
    if (filters.state) query.set("state", filters.state);
    if (filters.kind) query.set("kind", filters.kind);
    if (filters.limit !== undefined) query.set("limit", String(filters.limit));
    if (filters.offset !== undefined) query.set("offset", String(filters.offset));
    const suffix = query.toString();
    return call<AdminJobPage>(`/api/v1/admin/jobs${suffix ? `?${suffix}` : ""}`);
  },

  adminJob: (jobId: string) =>
    call<AdminJobDetail>(`/api/v1/admin/jobs/${encodeURIComponent(jobId)}`),

  adminRetryJob: (jobId: string, action: JobAction = {}) =>
    call<AdminJob>(
      `/api/v1/admin/jobs/${encodeURIComponent(jobId)}/retry`,
      { method: "POST", ...jsonBody(action) },
    ),

  adminCancelJob: (jobId: string, action: JobAction = {}) =>
    call<AdminJob>(
      `/api/v1/admin/jobs/${encodeURIComponent(jobId)}/cancel`,
      { method: "POST", ...jsonBody(action) },
    ),

  adminPauseJob: (jobId: string, action: JobAction = {}) =>
    call<AdminJob>(
      `/api/v1/admin/jobs/${encodeURIComponent(jobId)}/pause`,
      { method: "POST", ...jsonBody(action) },
    ),

  adminResumeJob: (jobId: string, action: JobAction = {}) =>
    call<AdminJob>(
      `/api/v1/admin/jobs/${encodeURIComponent(jobId)}/resume`,
      { method: "POST", ...jsonBody(action) },
    ),

  adminWorks: () => call<AdminWorkPage>("/api/v1/admin/works"),

  adminCharacters: () =>
    call<{ characters: AdminCharacter[] }>("/api/v1/admin/characters"),

  adminDeleteWork: (workId: string, reason?: string) =>
    call<AdminWorkDeletion>(`/api/v1/admin/works/${encodeURIComponent(workId)}`, {
      method: "DELETE",
      ...jsonBody({ reason }),
    }),

  adminUpdateWork: (workId: string, update: WorkUpdate) =>
    call<AdminWork>(`/api/v1/admin/works/${encodeURIComponent(workId)}`, {
      method: "PATCH",
      ...jsonBody(update),
    }),

  /** Pin or clear the voice that reads one chapter's prose. Null clears the override. */
  adminSetChapterNarration: (chapterId: string, payload: ChapterNarrationSet) =>
    call<ChapterNarrationResult>(
      `/api/v1/admin/chapters/${encodeURIComponent(chapterId)}/narration`,
      { method: "PUT", ...jsonBody(payload) },
    ),

  adminBudgets: () => call<AdminBudgetPage>("/api/v1/admin/budgets"),

  adminSetBudget: (payload: AdminBudgetSet) =>
    call<AdminBudget>("/api/v1/admin/budgets", {
      method: "PUT",
      ...jsonBody(payload),
    }),

  adminDeleteBudget: (scope: string, entityId: string) =>
    call<void>(
      `/api/v1/admin/budgets?${new URLSearchParams({ scope, entity_id: entityId })}`,
      { method: "DELETE" },
    ),

  adminSeries: () => call<AdminSeriesPage>("/api/v1/admin/series"),

  adminSeriesDetail: (seriesId: string) =>
    call<AdminSeriesDetail>(`/api/v1/admin/series/${encodeURIComponent(seriesId)}`),

  adminSetWorkSeries: (
    workId: string,
    payload: { title?: string | null; author?: string | null; position?: number | null; reason?: string | null },
  ) =>
    call<AdminWork>(`/api/v1/admin/works/${encodeURIComponent(workId)}/series`, {
      method: "PUT",
      ...jsonBody(payload),
    }),

  adminKillSwitch: () => call<KillSwitch>("/api/v1/admin/kill-switch"),

  adminSetKillSwitch: (mode: KillSwitch["mode"], reason?: string | null) =>
    call<KillSwitch>("/api/v1/admin/kill-switch", {
      method: "PUT",
      ...jsonBody({ mode, reason: reason || null }),
    }),

  adminFlags: () => call<FeatureFlag[]>("/api/v1/admin/flags"),

  adminSetFlag: (key: string, value: FlagValue) =>
    call<FeatureFlag>(`/api/v1/admin/flags/${encodeURIComponent(key)}`, {
      method: "PUT",
      ...jsonBody(value),
    }),

  adminDeleteFlag: (key: string, reason?: string) => {
    const query = reason ? `?${new URLSearchParams({ reason })}` : "";
    return call<void>(`/api/v1/admin/flags/${encodeURIComponent(key)}${query}`, {
      method: "DELETE",
    });
  },

  adminProviders: () => call<ProviderInfo[]>("/api/v1/admin/providers"),

  adminLlmConfig: () => call<LLMConfigPage>("/api/v1/admin/llm/config"),

  adminCreateLlmProvider: (payload: LLMProviderCreate) =>
    call<LLMProviderInfo>("/api/v1/admin/llm/providers", {
      method: "POST",
      ...jsonBody(payload),
    }),

  adminUpdateLlmProvider: (providerId: string, payload: LLMProviderUpdate) =>
    call<LLMProviderInfo>(
      `/api/v1/admin/llm/providers/${encodeURIComponent(providerId)}`,
      { method: "PATCH", ...jsonBody(payload) },
    ),

  adminDeleteLlmProvider: (providerId: string) =>
    call<void>(`/api/v1/admin/llm/providers/${encodeURIComponent(providerId)}`, {
      method: "DELETE",
    }),

  adminProbeLlmProvider: (providerId: string) =>
    call<LLMProbeResult>(
      `/api/v1/admin/llm/providers/${encodeURIComponent(providerId)}/probe`,
      { method: "POST" },
    ),

  adminLlmModels: (providerId: string) =>
    call<LLMModelsPage>(
      `/api/v1/admin/llm/providers/${encodeURIComponent(providerId)}/models`,
    ),

  adminSetLlmRoute: (task: string, payload: LLMRouteSet) =>
    call<LLMRouteInfo>(`/api/v1/admin/llm/routes/${encodeURIComponent(task)}`, {
      method: "PUT",
      ...jsonBody(payload),
    }),

  adminProbeLlmRoute: (task: string) =>
    call<LLMProbeResult>(
      `/api/v1/admin/llm/routes/${encodeURIComponent(task)}/probe`,
      { method: "POST" },
    ),

  adminSetLlmSharedAccess: (enabled: boolean, reason?: string | null) =>
    call<LLMSharedAccessInfo>("/api/v1/admin/llm/shared-access", {
      method: "PUT",
      ...jsonBody({ enabled, reason: reason || null }),
    }),

  adminProbeUserLlmConfig: (userId: string) =>
    call<LLMProbeResult>(
      `/api/v1/admin/llm/users/${encodeURIComponent(userId)}/probe`,
      { method: "POST" },
    ),

  adminSharedModelQuota: () =>
    call<SharedModelQuotaPage>("/api/v1/admin/quota"),

  adminSetSharedModelQuota: (payload: SharedModelQuotaSet) =>
    call<SharedModelQuotaInfo>("/api/v1/admin/quota", {
      method: "PUT",
      ...jsonBody(payload),
    }),

  // ---------------- speech synthesis (TTS), mirrors the LLM registry ---------------
  adminTtsConfig: () => call<TTSConfigPage>("/api/v1/admin/tts/config"),

  adminCreateTtsProvider: (payload: TTSProviderCreate) =>
    call<TTSProviderInfo>("/api/v1/admin/tts/providers", {
      method: "POST",
      ...jsonBody(payload),
    }),

  adminUpdateTtsProvider: (providerId: string, payload: TTSProviderUpdate) =>
    call<TTSProviderInfo>(`/api/v1/admin/tts/providers/${encodeURIComponent(providerId)}`, {
      method: "PATCH",
      ...jsonBody(payload),
    }),

  adminDeleteTtsProvider: (providerId: string) =>
    call<void>(`/api/v1/admin/tts/providers/${encodeURIComponent(providerId)}`, {
      method: "DELETE",
    }),

  adminSetTtsRoute: (task: string, payload: TTSRouteSet) =>
    call<TTSRouteInfo>(`/api/v1/admin/tts/routes/${encodeURIComponent(task)}`, {
      method: "PUT",
      ...jsonBody(payload),
    }),

  /** Re-cast one book's voices for the active engine. Operator-triggered, per book. */
  adminRecastWorkVoices: (workId: string, payload: VoiceRecastPayload = {}) =>
    call<VoiceRecastResult>(`/api/v1/admin/works/${encodeURIComponent(workId)}/voices/recast`, {
      method: "POST",
      ...jsonBody(payload),
    }),
};

/**
 * Refresh rotates the cookie on every call, so concurrent callers must share one request.
 * React Strict Mode mounts effects twice in development; without this, one of the two
 * refreshes can replay a token the other has already consumed and end up anonymous.
 */
let refreshInFlight: Promise<TokenPair> | null = null;
export function refreshOnce(): Promise<TokenPair> {
  if (!refreshInFlight) {
    refreshInFlight = api.refresh().finally(() => {
      refreshInFlight = null;
    });
  }
  return refreshInFlight;
}

/** `<audio>` cannot send headers; the API accepts the same token as a query parameter. */
export function mediaUrl(url: string | null | undefined): string {
  if (!url) return "";
  const token = getAccessToken() || getAdminToken();
  if (!token) return url;
  return `${url}${url.includes("?") ? "&" : "?"}token=${encodeURIComponent(token)}`;
}

export function messageOf(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status >= 500) {
      return "Something went wrong on the server. Please try again in a moment.";
    }
    return error.message || "Something went wrong. Please try again.";
  }
  if (error instanceof TypeError) {
    return "We can’t reach the server right now. Check your connection and try again.";
  }
  return "Something went wrong. Please try again.";
}
