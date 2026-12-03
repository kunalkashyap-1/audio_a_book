# Runbook: TLS front door (edge profile)

**Use when:** you want TLS on the whole stack without a dedicated reverse proxy box.
**Stack:** `docker compose --profile edge up -d` — Caddy (`:443` TLS, `:80` redirect) in front of
the API and the web app.

## What the edge routes

| Request | Upstream |
|---|---|
| `/api/*` | `api:8000` (FastAPI — `/api/v1/metrics` requires `AAB_METRICS_TOKEN`) |
| `/media/*` | `api:8000` (media) |
| `/*` | `web:3000` (Next.js player) |

Set `AAB_PUBLIC_BASE_URL=https://your.host/` before enabling — the refresh cookie flips to
`Secure` and media auth tokens keep working through the proxy.

## Local-only HTTPS

Edit `infra/edge/Caddyfile` and replace:

```
tls {
    protocols tls1.2 tls1.3
}
# Local-only: tls self_signed
```

with `tls self_signed` — Caddy generates a local CA + cert and installs the CA into the system
trust store (on the host; for the container: `docker exec aab-edge caddy trust`).

## Production HTTPS (ACME)

The default config serves hosts it knows via ACME. Ensure the container can reach
`acme-v02.api.letsencrypt.org`; the edge service will obtain and renew certificates itself.

## Troubleshooting

- `502`: `docker compose logs edge`; from inside the network, check the API is healthy with
  `curl -fsS http://api:8000/api/v1/health`.
- Redirect loop: you're on `:80`; confirm `AAB_PUBLIC_BASE_URL` is the https URL.
- Player can't reach the API: the Next.js app calls the API same-origin through its own rewrites;
  that works through the edge because the edge also proxies `/api/*`.
- HSTS: only applied when `AAB_PUBLIC_BASE_URL` is https — check that it's set before enabling
  the edge.
