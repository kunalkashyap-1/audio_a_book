import type { NextConfig } from "next";

const apiUrl = process.env.AAB_API_URL || "http://localhost:8000";
const isDev = process.env.NODE_ENV !== "production";

// On Vercel the API is reached through the rewrite below, so an unset AAB_API_URL
// silently ships a proxy that answers 502 (DNS_HOSTNAME_EMPTY) on every API call.
// Fail the build instead of the first request; the value is read at build time.
if (process.env.VERCEL && !process.env.AAB_API_URL) {
  throw new Error(
    "AAB_API_URL is not set. Add it in the Vercel project (Production and Preview), " +
      "for example https://aabapi.example.com, then redeploy.",
  );
}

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
