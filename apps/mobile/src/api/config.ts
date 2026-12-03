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
        : "This Android build has no API URL configured. Set EXPO_PUBLIC_API_URL to the HTTPS address of your server and rebuild the app.",
    };
  }

  let parsed: URL;
  try {
    parsed = new URL(base);
  } catch {
    return {
      base,
      error: `The configured API URL "${base}" is not a valid http(s) URL.`,
    };
  }

  if (options.dev) return { base, error: null };

  if (parsed.protocol !== "https:") {
    return {
      base,
      error: `Release builds require an HTTPS API URL; "${base}" uses ${parsed.protocol.replace(":", "")}.`,
    };
  }
  const host = parsed.hostname.toLowerCase();
  if (host === "localhost" || host === "127.0.0.1" || host === "10.0.2.2") {
    return {
      base,
      error: `Release builds cannot use the development host "${host}". Configure a public HTTPS API URL.`,
    };
  }
  return { base, error: null };
}
