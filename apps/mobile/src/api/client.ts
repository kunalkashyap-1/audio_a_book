import { Platform } from "react-native";
import type {
  BookDetail,
  BookPage,
  BookProgress,
  BookmarkCreate,
  BookmarkList,
  BookmarkOut,
  ChapterManifest,
  Credentials,
  GenerateResult,
  Health,
  HiddenBookPage,
  LibraryEntry,
  LibraryPage,
  MobileTokenPair,
  ProgressState,
  ProgressUpdate,
  PasswordChange,
  RenderPending,
  RenderRequest,
  UploadResult,
  UserOut,
} from "@aab/contracts";

import { clearRefreshToken, loadRefreshToken, saveRefreshToken } from "@/storage/secure";
import { resolveApiBase } from "@/api/config";

const developmentFallback =
  Platform.OS === "android" ? "http://10.0.2.2:8000" : "http://localhost:8000";

const configuredBase =
  process.env.EXPO_PUBLIC_AAB_API_URL ||
  process.env.EXPO_PUBLIC_API_URL ||
  "";

const resolved = resolveApiBase(configuredBase, {
  dev: __DEV__,
  fallback: developmentFallback,
});

/** Set when the release build is misconfigured; every request surfaces this text. */
export const API_CONFIG_ERROR = resolved.error;

export const API_BASE = (resolved.base || "https://unconfigured.invalid").replace(
  /\/+$/,
  "",
);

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

let accessToken: string | null = null;
let refreshInFlight: Promise<string | null> | null = null;
let sessionExpired: (() => void) | null = null;

export function getAccessToken(): string | null {
  return accessToken;
}

export function setAccessToken(token: string | null): void {
  accessToken = token;
}

export function setSessionExpiredHandler(handler: (() => void) | null): void {
  sessionExpired = handler;
}

function errorInfo(body: unknown, fallbackMessage: string): { code: string; message: string } {
  if (body && typeof body === "object") {
    const record = body as Record<string, unknown>;
    const message =
      typeof record.message === "string"
        ? record.message
        : typeof record.detail === "string"
          ? record.detail
          : fallbackMessage;
    return {
      code: typeof record.code === "string" ? record.code : "http_error",
      message,
    };
  }
  return { code: "http_error", message: fallbackMessage };
}

async function parseBody(response: Response): Promise<unknown> {
  const text = await response.text();
  if (!text) return undefined;
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

type RequestOptions = { auth?: boolean; retry?: boolean };

async function refreshDirect(): Promise<string | null> {
  if (API_CONFIG_ERROR) return null;
  const refreshToken = await loadRefreshToken();
  if (!refreshToken) return null;
  let response: Response;
  try {
    response = await fetch(`${API_BASE}/api/v1/auth/mobile/refresh`, {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({ refresh_token: refreshToken }),
    });
  } catch {
    return null;
  }
  const body = await parseBody(response);
  if (!response.ok) {
    await clearRefreshToken();
    return null;
  }
  const pair = body as MobileTokenPair;
  accessToken = pair.access_token;
  await saveRefreshToken(pair.refresh_token);
  return pair.access_token;
}

/** Single-flight rotation: concurrent 401s share one refresh request. */
export function refreshSession(): Promise<string | null> {
  if (!refreshInFlight) {
    refreshInFlight = refreshDirect().finally(() => {
      refreshInFlight = null;
    });
  }
  return refreshInFlight;
}

async function rawRequest<T>(
  path: string,
  init: RequestInit = {},
  options: RequestOptions = {},
): Promise<{ status: number; data: T }> {
  if (API_CONFIG_ERROR) {
    throw new ApiError(0, "config_error", API_CONFIG_ERROR);
  }
  const { auth = true, retry = true } = options;
  const headers = new Headers(init.headers);
  headers.set("Accept", "application/json");
  if (auth && accessToken) headers.set("Authorization", `Bearer ${accessToken}`);
  if (init.body && !(init.body instanceof FormData)) {
    headers.set("Content-Type", "application/json");
  }

  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, { ...init, headers });
  } catch {
    throw new ApiError(
      0,
      "network_error",
      "Cannot reach the audio service. Check the API URL and your connection.",
    );
  }

  const body = await parseBody(response);
  if (response.status === 401 && auth && retry && !path.startsWith("/api/v1/auth/")) {
    const token = await refreshSession();
    if (token) return rawRequest<T>(path, init, { auth, retry: false });
    accessToken = null;
    sessionExpired?.();
  }
  if (!response.ok) {
    const { code, message } = errorInfo(body, `Request failed (${response.status})`);
    throw new ApiError(response.status, code, message);
  }
  return { status: response.status, data: body as T };
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  return (await rawRequest<T>(path, init)).data;
}

const jsonBody = (body: unknown): RequestInit => ({
  body: JSON.stringify(body),
});

export async function loginMobile(credentials: Credentials): Promise<MobileTokenPair> {
  const pair = await request<MobileTokenPair>("/api/v1/auth/mobile/login", {
    method: "POST",
    ...jsonBody(credentials),
  });
  accessToken = pair.access_token;
  await saveRefreshToken(pair.refresh_token);
  return pair;
}

export async function registerMobile(credentials: Credentials): Promise<MobileTokenPair> {
  const pair = await request<MobileTokenPair>("/api/v1/auth/mobile/register", {
    method: "POST",
    ...jsonBody(credentials),
  });
  accessToken = pair.access_token;
  await saveRefreshToken(pair.refresh_token);
  return pair;
}

export async function restoreSession(): Promise<UserOut | null> {
  const token = await refreshSession();
  if (!token) return null;
  try {
    return await request<UserOut>("/api/v1/auth/me");
  } catch {
    return null;
  }
}

export async function logoutMobile(): Promise<void> {
  const refreshToken = await loadRefreshToken();
  try {
    if (refreshToken) {
      await request<void>("/api/v1/auth/mobile/logout", {
        method: "POST",
        ...jsonBody({ refresh_token: refreshToken }),
      });
    }
  } catch {
    // The local session is cleared even if the server is unreachable.
  } finally {
    accessToken = null;
    await clearRefreshToken();
  }
}

/** Media URLs accept the same bearer token as a query parameter (for ExoPlayer). */
export function mediaUrl(path: string | null | undefined): string {
  if (!path) return "";
  const absolute = /^https?:\/\//.test(path) ? path : `${API_BASE}${path}`;
  if (!accessToken) return absolute;
  return `${absolute}${absolute.includes("?") ? "&" : "?"}token=${encodeURIComponent(accessToken)}`;
}

export const api = {
  health: () => request<Health>("/api/v1/health"),

  books: (offset = 0, limit = 100) =>
    request<BookPage>(
      `/api/v1/books?${new URLSearchParams({
        offset: String(offset),
        limit: String(limit),
      })}`,
    ),

  book: (id: string) => request<BookDetail>(`/api/v1/books/${encodeURIComponent(id)}`),

  changePassword: (payload: PasswordChange) =>
    request<void>("/api/v1/auth/password", {
      method: "POST",
      ...jsonBody(payload),
    }),

  uploadBook: (form: FormData) =>
    request<UploadResult>("/api/v1/books", { method: "POST", body: form }),

  generate: (bookId: string) =>
    request<GenerateResult>(`/api/v1/books/${encodeURIComponent(bookId)}/generate`, {
      method: "POST",
    }),

  renderStatus: (chapterId: string) =>
    rawRequest<ChapterManifest | RenderPending>(
      `/api/v1/chapters/${encodeURIComponent(chapterId)}/audio`,
    ),

  render: (chapterId: string, options?: { force?: boolean; reason?: string }) =>
    request<RenderRequest>(
      `/api/v1/chapters/${encodeURIComponent(chapterId)}/audio`,
      { method: "POST", ...(options ? jsonBody(options) : {}) },
    ),

  library: () => request<LibraryPage>("/api/v1/library"),

  libraryAdd: (workId: string) =>
    request<LibraryEntry>(`/api/v1/library/works/${encodeURIComponent(workId)}`, {
      method: "POST",
    }),

  libraryRemove: (workId: string) =>
    request<void>(`/api/v1/library/works/${encodeURIComponent(workId)}`, {
      method: "DELETE",
    }),

  hiddenBooks: () => request<HiddenBookPage>("/api/v1/library/hidden"),

  hideBook: (workId: string) =>
    request<void>(`/api/v1/library/works/${encodeURIComponent(workId)}/hide`, {
      method: "POST",
    }),

  unhideBook: (workId: string) =>
    request<void>(`/api/v1/library/works/${encodeURIComponent(workId)}/hide`, {
      method: "DELETE",
    }),

  progress: (chapterId: string) =>
    request<ProgressState | null>(
      `/api/v1/library/progress/${encodeURIComponent(chapterId)}`,
    ),

  saveProgress: (chapterId: string, update: ProgressUpdate) =>
    request<ProgressState>(`/api/v1/library/progress/${encodeURIComponent(chapterId)}`, {
      method: "PUT",
      ...jsonBody(update),
    }),

  bookProgress: (workId: string) =>
    request<BookProgress>(
      `/api/v1/library/works/${encodeURIComponent(workId)}/progress`,
    ),

  bookmarks: () => request<BookmarkList>("/api/v1/library/bookmarks"),

  setBookmark: (chapterId: string, bookmark: BookmarkCreate) =>
    request<BookmarkOut>(
      `/api/v1/library/bookmarks/${encodeURIComponent(chapterId)}`,
      { method: "POST", ...jsonBody(bookmark) },
    ),

  deleteBookmark: (chapterId: string) =>
    request<void>(`/api/v1/library/bookmarks/${encodeURIComponent(chapterId)}`, {
      method: "DELETE",
    }),
};

export function messageOf(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  if (error instanceof Error) return error.message;
  return "Something went wrong";
}
