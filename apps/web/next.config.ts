import type { NextConfig } from "next";

const configuredApiUrl = process.env.AAB_API_URL?.trim();

// The browser always calls this app's own origin; these rewrites forward /api and
// /media to the API server-side. That keeps the refresh cookie first-party and the
// page CSP at connect-src 'self', with no CORS on the API.
function normalizeApiUrl(value: string): string {
  let parsed: URL;
  try {
    parsed = new URL(value);
  } catch {
    throw new Error(
      `AAB_API_URL must be an absolute URL including the scheme, for example ` +
        `https://api.example.com (got ${JSON.stringify(value)}).`,
    );
  }
  if (!/^https?:$/.test(parsed.protocol) || !parsed.hostname) {
    throw new Error(
      `AAB_API_URL must be an http(s) URL with a hostname (got ${JSON.stringify(value)}).`,
    );
  }
  return parsed.origin;
}

// On Vercel an unset or malformed value silently ships a proxy that answers 502 on
// every API call. Fail the build instead of the first request; the value is read at
// build time, so changing it requires a new deployment.
if (process.env.VERCEL && !configuredApiUrl) {
  throw new Error(
    "AAB_API_URL is not set. Add it in the Vercel project (Production and Preview), " +
      "for example https://api.example.com, then redeploy.",
  );
}

const apiUrl = configuredApiUrl
  ? normalizeApiUrl(configuredApiUrl)
  : "http://localhost:8000";
const isDev = process.env.NODE_ENV !== "production";


const nextConfig: NextConfig = {
  reactStrictMode: true,
  // The contracts package ships TypeScript source with type-only imports from the web app.
  transpilePackages: ["@aab/contracts"],
  experimental: {
    // Next buffers proxied request bodies (the /api rewrite) up to 10 MB by default,
    // which silently truncated uploads larger than that. The API accepts 30 MB, so give
    // the proxy enough headroom for the file plus multipart framing.
    proxyClientMaxBodySize: "32mb",
  },
  // Keep browser calls same-origin so cookies (auth refresh) and media tokens behave in dev.
  async rewrites() {
    return [
      { source: "/api/:path*", destination: `${apiUrl}/api/:path*` },
      { source: "/media/:path*", destination: `${apiUrl}/media/:path*` },
    ];
  },
  async headers() {
    // 'unsafe-inline' scripts/styles are required by Next's bootstrap; eval is only
    // needed for the dev HMR runtime and is disabled in production builds.
    const scriptSrc = isDev
      ? "script-src 'self' 'unsafe-inline' 'unsafe-eval'"
      : "script-src 'self' 'unsafe-inline'";
    const csp = [
      "default-src 'self'",
      scriptSrc,
      "style-src 'self' 'unsafe-inline'",
      // Catalogue covers are proxied and cached by the API, so no third-party host
      // is ever contacted by the browser.
      "img-src 'self' data:",
      "media-src 'self' blob:",
      "font-src 'self'",
      "connect-src 'self' ws:",
      "object-src 'none'",
      "base-uri 'self'",
      "form-action 'self'",
      "frame-ancestors 'none'",
    ].join("; ");

    return [
      {
        source: "/:path*",
        headers: [
          { key: "Content-Security-Policy", value: csp },
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "X-Frame-Options", value: "DENY" },
          { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
          {
            key: "Permissions-Policy",
            value: "camera=(), microphone=(), geolocation=(), payment=()",
          },
        ],
      },
    ];
  },
};

export default nextConfig;
