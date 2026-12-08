/**
 * Pure API-base validation, kept separate from the fetch client so it can be tested
 * without React Native. Release builds must be configured explicitly and use HTTPS.
 */
export type ApiConfig = { base: string; error: string | null };

export function resolveApiBase(
  configured: string,
  options: { dev: boolean; fallback: string },
): ApiConfig {
  const base = configured.trim();
  if (!base) {
    const resolved = options.dev ? options.fallback : "";
    return {
      base: resolved,
      error: options.dev
        ? null
        : "This app isn’t connected to a library server. Ask whoever provided the app for help.",
    };
  }

  let parsed: URL;
  try {
    parsed = new URL(base);
  } catch {
    return {
      base,
      error: "The server address doesn’t look right. Ask whoever provided the app for help.",
    };
  }

  if (options.dev) return { base, error: null };

  if (parsed.protocol !== "https:") {
    return {
      base,
      error: "This app can’t connect securely to its server. Ask whoever provided the app for help.",
    };
  }
  const host = parsed.hostname.toLowerCase();
  if (host === "localhost" || host === "127.0.0.1" || host === "10.0.2.2") {
    return {
      base,
      error: "This app can’t reach its server from here. Ask whoever provided the app for help.",
    };
  }
  return { base, error: null };
}
