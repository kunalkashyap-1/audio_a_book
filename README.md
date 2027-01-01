# Open Audio Book

Self-hostable platform that turns books into multi-character audiobooks, and shares the
processed text and generated audio across users where rights allow.

**Status: Phase 1 — working end to end at $0.** Upload a book, get chapters, a cast with
per-character voices, and a downloadable, seekable chapter master. No cloud account, no
credits, no card, no paid API keys.

The design is intentionally unchanged from the specifications: one modular monolith, two
processes (API and worker), a canonical render key, and a provider boundary. Only the
launch adapters differ — SQLite and the local filesystem instead of PostgreSQL and S3, and
Kokoro-82M on CPU instead of serverless GPUs. See
[ADR-0007](docs/adr/0007-zero-cost-local-first-launch.md).

## What is verified working

- **Real speech, local**: Kokoro-82M int8 ONNX on CPU, with persona-matched presets per character,
  a neutral base voice, and lazy per-chapter speaker attribution. A two-chapter sample book
  produced 36 s and 17 s masters (AAC 64 kbps mono, 24 kHz).
- **4 GB Pi 5 backend with v7 dialogue attribution**: deployed on the Pi with a dedicated
  local Ollama (`qwen3.5:4b-UD-Q3_K_XL`, port 11435) and service-scoped memory handoff.
  Fresh ingest, active-v7 chapter renders, cached manual-correction rebuild and generation-2
  mastering all passed on hardware; held-out accuracy remains 84.63% vs Q4 87.56% (below the
  95% target). See [Pi v7 production](docs/runbooks/pi-v7-production.md).
- **Cross-book cache reuse**: a second identical book rendered `14 unique, 14 cached,
  0 to render` in 0.9 s, against 12.1 s for the first render.
- **Idempotency**: two consumers asking for the same chapter produce no additional audio
  rows; a duplicate enqueue is a no-op; a failed job is requeued rather than duplicated.
- **Voice blast radius**: changing one character's voice profile re-renders only the segments
  that use it. Re-attributing a chapter changes only the lines whose speaker changed;
  dialogue and narration keep independent voices.
- **Rights enforcement**: non-public-domain uploads are invisible to anonymous callers —
  `404` on the book page, the manifest and the media — while the operator token sees all.
- **HTTP surface**: upload, ingest polling, `202` → `200` generation, manifest with per
  segment render keys, range requests (`206`), admin-token `401`, unknown chapter `404`,
  and failed ingest marking the book `failed`.
- **A full Python suite** (excluding optional live-request checks) covering the render key
  golden vector, ingestion, cast verification, lazy chapter attribution, the pipeline,
  the cache, the invalidation rules, the public/private catalogue split, the HTTP API
  contract, local accounts, token rotation, owner-scoped user data, the admin plane and
  worker-kill recovery.
- **Typed web app**: a Next.js App Router player with generated TypeScript types from the API's
  own OpenAPI schema; browser calls stay same-origin through rewrites, so cookie auth and media
  tokens work in dev. The zero-build `index.html` remains as the fallback served by the API.

## Quickstart

Requirements: Linux or macOS, Python ≥ 3.11, [`uv`](https://docs.astral.sh/uv/), and
`ffmpeg`/`ffprobe` on `PATH`. No Docker, no database server. Node ≥ 20 is optional — needed
only for the built Next.js web app; the zero-build player works without it.

```bash
uv venv
uv pip install -e "python[kokoro,dev]"
./scripts/setup_tts.sh          # one-time, ~116 MB of Apache-2.0 weights
./scripts/dev.sh                # API + worker, data in ./var
```

Open <http://localhost:8000>, choose a `.txt`, `.md`, `.html` or `.epub`, upload, then press
**Generate** on a chapter. The first chapter of a 100k-word book takes a few minutes on CPU;
identical lines in another book are free.

If you skip `setup_tts.sh`, the pipeline still runs using a deterministic formant synthesiser
so the flow can be exercised without the download. `/api/health` reports which one is live.

### Kokoro on CPU or GPU

Kokoro runs on CPU by default. `AAB_KOKORO_DEVICE=auto` (the default) picks
`CUDAExecutionProvider` when a GPU runtime is actually usable and falls back to CPU
otherwise; `cpu` and `gpu` force the choice. The worker logs the selected provider at
startup, and `/api/v1/meta` reports it under the provider capabilities.

For NVIDIA hosts, the default image already ships `onnxruntime-gpu` (which also runs on
CPU), so switching is a **runtime** choice — no rebuild:

```bash
docker compose up -d                              # CPU (no GPU passed)
docker compose -f compose.yaml -f compose.gpu.yaml up -d   # GPU (gpus: all)
```

`compose.gpu.yaml` passes the GPU through (`gpus: all`) and sets `AAB_TTS_DEVICE=gpu`
(worker); the API stays on CPU. It needs NVIDIA drivers plus the **NVIDIA Container
Toolkit** on the host. On Arch/Omarchy:

```bash
sudo pacman -S nvidia-container-toolkit
sudo nvidia-ctk runtime configure --runtime=docker
sudo nvidia-ctk cdi generate --output=/etc/cdi/nvidia.yaml
sudo systemctl restart docker
# verify (a real image with nvidia-smi; `docker run --gpus all nvidia-smi` is wrong —
# nvidia-smi would be treated as the image name):
docker run --rm --gpus all nvidia/cuda:12.8.1-base-ubuntu24.04 nvidia-smi
```

If `docker run --gpus all` says `failed to discover GPU vendor from CDI`, the toolkit/CDI
step above is missing and `compose.gpu.yaml` cannot start the worker. Until then use the
CPU command.

The image bundles the CUDA 12 runtime libraries (cuBLAS, cuDNN, cuFFT, cuRAND) and pins
`onnxruntime-gpu>=1.20,<1.24` (CUDA 12) because the CUDA 13 wheels need `libcublas.so.13`,
which is not published as a pip wheel. CUDA 12 apps run on CUDA 13 drivers. Set
`AAB_TTS_DEVICE=auto` to prefer GPU only when a device is actually visible (`auto` checks
both the registered execution provider and `/dev/nvidia*`/`nvidia-smi`), and `cpu` to
force CPU. `gpu` falls back to CPU (with a warning) when no device is visible — this keeps
the API container, which has no GPU, working even when the shared admin setting says GPU.
To verify, check inside the worker that `onnxruntime.get_available_providers()` includes
`CUDAExecutionProvider` and `/api/v1/admin/tts/config` reports `gpu_available`; the
provider logs the providers it actually runs on. A slim CPU-only image can be built with
`AAB_TTS_GPU=0`.

### Multilingual voice bank

Providers tag each preset with the languages it can speak; a book's language selects a
compatible base and character bank at cast time, and segments in another language pick a
voice from that language's part of the bank. Enable per-segment switching with the
`multilingual_enabled` feature flag (Admin → Flags); without it a book keeps its cast
voices for every line. Kokoro ships English, Spanish, French, Hindi, Italian, Japanese,
Portuguese and Mandarin presets; Supertonic 3's ten voices cover its 31 supported
languages. An untagged bank (including the deterministic fake) behaves exactly as before.

The language itself is detected from the document text, not only from the upload form or
catalogue metadata: a strongly non-Latin script (Devanagari, Cyrillic, Arabic, CJK, …)
overrides a wrong declared language, so a scanned Hindi/Sanskrit import tagged `en` is
stored and narrated as `hi`. Detection always runs at ingest; the flag only governs
voice-bank switching for mixed-language books. Before any TTS compute starts, the worker
checks every segment language against the active engine chain and fails the job with
`unsupported_language` (in Admin → Jobs/API errors) when no real engine has a phonemizer
for it. The deterministic fake never counts as language support, so an unsupported book
cannot silently "succeed" with beeps.

### Choosing the TTS engine and device (Admin → Speech synthesis)

Speech synthesis is a **dynamic registry mirroring the LLM one**: providers and the
`render` route live in the database (`tts_providers`, `tts_routes`), are read per render —
no restart — and can be managed in **Admin → Speech synthesis** or through
`/api/v1/admin/tts/...`. Nothing is re-rendered automatically; changing engine or device
re-keys renders, so request render again and old audio stays playable.

- **Engines:** `supertonic3` (Supertonic 3,
  Supertone, ~99M ONNX, **44.1 kHz**, 31 languages + `na`, ten built-in voices M1–M5/F1–F5
  plus custom Voice Builder JSON; **the `supertonic` package and ~400 MB model assets are
  auto-installed/downloaded once with a log line when missing** (`AAB_TTS_AUTO_INSTALL=off` disables runtime pip-install), optional quality
  `total_steps` 5–12 default 8, `model_dir` can point at ready assets; `pip install
  supertonic` also works), `kokoro` (Kokoro-82M, 24 kHz), `fake` (deterministic, no model),
  `auto`. An unknown or unavailable engine degrades to
  the next entry in the chain, then to `fake`. `AAB_TTS_PROVIDER` / `AAB_PROVIDER_CHAIN`
  still set the default when the database has no route; the `fake` provider id remains
  `local`.
- **Device:** `auto` (default) prefers GPU only when a GPU execution provider is
  registered **and** a device is visible, else CPU; `gpu` requests GPU; `cpu` forces CPU.
  Per provider `device`, else `AAB_TTS_DEVICE`, else `AAB_KOKORO_DEVICE`, else `auto`.
  **When nothing is selected, GPU is preferred.** The default Docker image ships
  `onnxruntime-gpu` (also runs on CPU), so CPU/GPU is chosen per run with
  `compose.gpu.yaml` (`gpus: all`) — no rebuild. `/api/v1/admin/tts/config` reports
  `gpu_available` (a GPU execution provider is registered) vs `gpu_hardware` (hardware
  detected), and the provider logs the providers it actually runs on.
- **Fallback:** an explicit `fallback_provider_id`, then the chain, then `fake`.
- **Voice banks:** cast allocation picks from `provider.presets` + `provider.voice_traits()`
  of the *active* engine (Kokoro's `af_*`/`am_*`/`bf_*`/`bm_*`, Supertonic 3's
  M1–M5/F1–F5, fake's `voice_*`), not a global hard-coded list; gender-verified characters
  are constrained to the matching-gender voices. Assignment happens at ingest time.
- **Recast voices (per book, operator-triggered):** switching engines does *not* recast
  existing books. A profile keeps its old preset, and a preset this engine doesn't know is
  silently rendered with its default voice — a book cast for another engine can collapse
  to a single voice. **Admin → Books → Recast voices** re-assigns every character (base +
  cast, including manual/locked rows) from the current engine's bank, bumps revisions so
  render keys change, and audits the change. Nothing is recast automatically and no audio
  is deleted; **re-render afterwards**. Supertonic 3 renders also carry a new
  `model_version` and Supertonic pads output with silence, so Supertonic renders are
  silence-trimmed and re-keyed. `POST /api/v1/admin/works/{id}/voices/recast`.
- **Supertonic silence trim:** leading/trailing near-silence (~-50 dBFS, 20 ms frames,
  60 ms lead / 100 ms tail kept) is trimmed so short dialogue has no dead air and does not
  trip the QC silence check. All-silent output is kept as-is and flagged.

### Command line, no browser

```bash
AAB_TTS_PROVIDER=kokoro AAB_MODELS_DIR=$PWD/var/models \
  .venv/bin/python scripts/import_book.py path/to/book.epub \
  --title "Book Title" --author "Author" --chapter 0
```

`--chapter 0` renders every chapter; `--chapter 2` renders only the second. Output lands in
`var/media/books/<work>/chapters/<NNN>/master.m4a` with a `manifest.json` beside it.

### Supported book formats

| Format | Extensions | What the parser does |
| --- | --- | --- |
| Plain text | `.txt` | UTF-8 (invalid bytes replaced); chapter headings detected |
| Markdown | `.md`, `.markdown` | heading markers, links, emphasis and blockquotes stripped first |
| HTML | `.html`, `.htm`, `.xhtml` | scripts, styles and tags stripped |
| EPUB | `.epub` | DRM-free EPUB 2/3; spine order; embedded cover extracted |
| Word | `.docx` | paragraphs; `Heading 1` styles become chapter breaks |
| PDF | `.pdf` | text layer; scanned pages OCR'd with poppler + tesseract (vision model optional) |

Rejected with a clear message: `.mobi`, `.azw`, `.azw3` (convert to EPUB/TXT), `.rtf`,
`.djvu`, `.fb2`, `.odt`, plain ZIP archives or mislabelled files, DRM/encrypted EPUBs,
empty files, and anything over 30 MB. A fingerprint/duplicate check may also skip a book
already in the catalogue.

EPUB covers are cached next to the work at `var/media/books/<work>/cover.<ext>`; catalogue
imports cache the Gutenberg cover too. Books without cover art get a deterministic gradient
tile derived from the title, so the grid never shows an empty hole.

Before an upload is stored, `POST /api/v1/books/inspect` reads the document's own metadata
and the upload form shows it for confirmation: title, author, description, language and a
cover. EPUB uses its OPF metadata and cover image; DOCX uses `docProps/core.xml` and its
first embedded image; PDF uses its Info dictionary and renders page 1 as the cover when
poppler is installed; HTML uses `<title>` and the author/description meta tags; Markdown
uses its first heading. TXT has none, so the form prefills the title from the file name.
The title field stays disabled until a file is chosen, and whatever the user confirms is
what gets stored.

The home page keeps **All books** as the single catalogue grid and adds discovery
rails above it: **Latest additions** (newest local works), **Hot right now**
(most-downloaded Project Gutenberg), **Trending now** (Open Library's daily trending) and
**Latest public releases** (newest publicly readable Open Library scans), plus a source
search across Project Gutenberg / Gutendex, Standard Ebooks, Open Library and the Internet
Archive. Only publicly readable, importable items are listed: Open Library requires a
public scan, the Internet Archive an OCR text file outside its lending collections, and
Gutenberg a plain-text edition. The **Add a book** panel sits directly under the search box,
with no upload form at the bottom of the page. Remote rails come from
`GET /api/v1/catalogue/highlights` and are fetched
concurrently with short timeouts: an unreachable source yields an empty rail instead of a
broken home page. Result cards carry the provider name, cover image and a short teaser when
the source provides them. Covers are fetched and cached by the API at
`GET /api/v1/catalogue/cover?url=` (allowlisted provider hosts only, every redirect hop
validated), so browsers never contact third parties and cannot be blocked by their
network or CSP. Signed-in users can import a result with
`POST /api/v1/catalogue/import`; the worker downloads the edition, and the work belongs to
the importing account, so it lands in their catalogue and library (with its preparation
status on the card) and counts toward their shared-model allowance. The card's title and
author travel with the job, so a sparsely labelled scan still imports under the name the
user clicked. `GET /api/v1/catalogue/search?q=` returns `source_name` alongside each result so
the UI can label where a book comes from. Internet Archive imports only accept items with a
publicly downloadable text file: lending-library items (the ones that answer HTTP 401) are
skipped rather than failing as a job.

To exercise every format by hand:

```bash
.venv/bin/python scripts/sample_books.py          # writes var/samples/
.venv/bin/python scripts/sample_books.py --list   # print this matrix
```

Then upload `var/samples/sample.epub`, `sample.docx`, `sample.html`, `sample.md`,
`sample.txt` or `sample.pdf` through **Add a book** in the web app (all choose
`public_domain_us` so they land in the shared catalogue). `sample.mobi` is included on
purpose to check the rejection message. The same generated files are used by
`python/tests/test_upload_formats.py`, which uploads each one through the HTTP API and
drains the real worker.

### Rights and visibility

Reads and playback of **public-domain** works are public. Anything else — `user_owned`,
`unknown` — is private: it is absent from the anonymous catalogue, and its page, manifest and
audio return `404` to callers without the token. Set a token to require one for uploads and
generation:

```bash
AAB_ADMIN_TOKEN=secret ./scripts/dev.sh
curl -H "x-admin-token: secret" -X POST http://localhost:8000/api/books \
  -F "file=@book.txt" -F "title=Book Title" -F "rights_basis=user_owned"
```

`Authorization: Bearer secret` works too, and the player accepts the token in its upload form
(stored in `localStorage`). `<audio>` cannot send headers, so media requests accept
`?token=` as well — a shared-operator convenience, not a per-user credential. With no token
configured the write endpoints are open, which is the right default for a machine on your own
network and the wrong default for the public internet.

### Accounts (still $0)

For multi-user hosting, set `AAB_JWT_SECRET` (>= 32 bytes) to enable local email+password
accounts — no external identity provider, no email service. Accounts start as regular
users. Register normally, then promote the account in the database (SQLite or Postgres):

```sql
UPDATE users SET role = 'admin' WHERE email = 'you@example.com';
```

The API lives under `/api/v1/auth`:

```bash
AAB_JWT_SECRET="$(openssl rand -hex 32)" ./scripts/dev.sh
curl -X POST http://localhost:8000/api/v1/auth/register \
  -H 'Content-Type: application/json' \
  -d '{"email":"you@example.com","password":"a-long-password"}'
```

`AAB_ADMIN_TOKEN` remains the operator credential for the admin API and the `/admin`
token box; it does not create or promote accounts. Sign in again after promotion so the
new role is issued in the access token.

Registration/login return a **15-minute** bearer access token in the body and set a
**24-hour** `aab_refresh` cookie (HttpOnly, SameSite=lax, `/api/v1/auth` path, Secure on
HTTPS). `ACCESS_TTL_MINUTES=15`, `REFRESH_TTL_DAYS=1`. **Token expiration signs you
out**: once the 24-hour session ends and cannot be refreshed, the app returns you to
`/login`. `POST /auth/refresh` **rotates** the refresh token (the old cookie stops working
immediately) and issues a fresh 15-minute access token, but it does **not** extend the
24-hour session — a login always ends 24 hours after it began. The web app refreshes
automatically: any 401 triggers one silent refresh + retry, and a failed refresh logs out.
`POST /auth/logout` revokes the session. `POST /auth/password` changes the signed-in
account's password and revokes every refresh session (the web `/account` page and the
Android account screen use it). `GET /auth/export` returns a portable JSON snapshot of the
account's library, progress and bookmarks; `/account` offers it as a download. Pass the
access token as `Authorization: Bearer <token>`. Uploads made by a signed-in user carry
`owner_id`, so private works are visible to that owner, to admins and to the operator
token, and to nobody else.

**Nothing is usable while signed out.** When accounts are enabled, the Spotify-style web app
gates every route behind login; the only public route is `/login`. With `AAB_JWT_SECRET`
unset the instance runs in single-operator mode: no sign-in screen is offered and the
catalogue, uploads and playback remain available without an account. The **public catalog**
lists shareable public-domain works to anyone (and a signed-in user also sees their own
uploads).

Signed-in users also get `/api/v1/library/` (their shelf) and `/api/v1/library/progress/…`
(listening position per chapter), both scoped to the authenticated user. `GET
/api/v1/me/books` is their **My books** view: every work the account owns, including ones it
deleted, with `deleted_at` so the client can offer a restore. Each entry also summarises the
cast voices, the engine they were voiced for, whether that still matches the active speech
engine (`engine_mismatch`), and the chapter narration mode. `PUT`/`DELETE
/api/v1/me/books/{book}/chapters/{ordinal}/narration` set or clear **this account's**
narration voice for a chapter: the account's choice wins, and clearing it falls back to the
operator's global override or the automatic decision. The one-time introductory guide
is remembered per account through `POST /api/v1/auth/onboarding/complete` (idempotent;
`onboarding_complete` appears on every user object).

Live activity keeps the interface current without reloads: `GET /api/v1/events` streams
Server-Sent Events for every job change belonging to the caller (all jobs for an admin) and
`GET /api/v1/events/poll?since=` returns the same events with a cursor for clients without
EventSource (React Native). The web app refreshes the catalogue and the open book from the
stream; the Android app polls it while in the foreground. Both feed off the `jobs` table, so
no extra broker is needed and a reconnect never misses a terminal state.

Account-scoped narration settings live under `/api/v1/me/llm`:

| Endpoint | Purpose |
|---|---|
| `GET /llm/config` | Whether the account has its own provider, the shared model it would inherit, and whether it can prepare books |
| `PUT /llm/config` | Save one provider + model for this account (the API key is write-only) |
| `DELETE /llm/config` | Remove the account's provider and fall back to the shared model when available |
| `POST /llm/probe` | Test the account's saved provider without revealing its key |

An account's provider serves every AI task for that account's books and never affects anyone
else's. With no provider of its own, an account uses the admin-managed routes while the
administrator leaves sharing on; see [Admin-managed LLM providers](#admin-managed-llm-providers).
When `AAB_JWT_SECRET` is unset, account routes return `403 auth_disabled`; they are simply
inactive in single-operator mode.

Shared-model use is rationed per account with two rolling windows that apply together:
**one book per week** and **two chapters per day** by default. Uploading (ingest) or
preparing a work counts as its book; rendering a chapter's audio counts as a chapter, and a
chapter that already counts can be re-rendered for free. A job that ends failed, cancelled
or dead returns its slot. Accounts with their own provider, administrators and the operator
token are exempt. `GET /api/v1/me/llm/config` returns the allowance and the next reset under
`quota`, and Settings → Narration AI shows the countdown; a request over the limit answers
`429` with `kind` and `resets_at` in the error body. The administrator edits the global
numbers in **Admin → Users**, where each account's current usage is also listed.

### Next.js web app (optional build)

The API serves `apps/web/index.html` at `/` — a complete player with no build step. For the
typed React app, install Node ≥ 20 and run both stacks:

```bash
npm install                       # once; npm workspaces, no pnpm/corepack needed
./scripts/dev-web.sh              # starts API + worker if needed, then Next on :3000
```

Open <http://localhost:3000>. A single Spotify-style shell keeps the player mounted while
you move between **Home** (searchable catalogue grid with covers, chapters, word count and
estimated listening time), **Your Library** (your shelf and listening progress) and each
**book page** (hero, description, actions, chapter tracklist and cast). `/library` redirects
into the same shell, so navigation never stops audio. **Admin** remains a separate tabbed
plane (overview, jobs, books, flags and providers). Next rewrites `/api/*` and `/media/*` to
`AAB_API_URL` (default `http://localhost:8000`), so the browser makes same-origin requests —
the HttpOnly refresh cookie and `?token=` media links work unchanged.

Types come from the schema, never from hand-written copies:

```bash
./scripts/generate_contracts.sh   # FastAPI → openapi.json → packages/contracts/src/api.d.ts
npm run typecheck                 # tsc --noEmit
npm run build                     # production build of apps/web
```

After changing any router or schema, regenerate contracts in the same commit; a stale
`api.d.ts` is a type error, not a runtime surprise. The generated files are
`packages/contracts/openapi.json` and `packages/contracts/src/api.d.ts`.

### Android app (React Native)

`apps/mobile` is an Expo SDK 58 client that reuses the same API and generated types:
browse, search, library, book detail, upload, account settings, and a player with
background playback, lock-screen metadata, sleep timer, speed, bookmarks and offline
chapter downloads. It mirrors the web palette and component shapes.

```bash
npm run mobile:typecheck
npm run mobile                    # Metro + Expo dev client
npm run mobile:android            # local native build and install
```

Expo Go is not enough — background audio and file downloads need a development build.
Use `EXPO_PUBLIC_API_URL` to point the app at the API (a LAN address, not `localhost`,
when running on a phone). Tokens are stored in `expo-secure-store` and refreshed through
the body-token endpoints under `/api/v1/auth/mobile/*`. See
[`docs/mobile.md`](docs/mobile.md) for the full setup, download model and EAS release
profiles.

### Admin plane

`/api/v1/admin` is canonical v1 only and every route requires either `AAB_ADMIN_TOKEN` or a
signed-in `admin` account (with neither secret set, the instance is single-operator and the
routes are open):

| Group | Endpoints |
|---|---|
| Overview | `GET /overview` — queue/job/work counts, active provider, recent actions |
| Jobs | `GET /jobs` (state/kind filters + paging), `GET /jobs/{id}` (event timeline), `POST /jobs/{id}/retry`, `POST /jobs/{id}/cancel` |
| Books | `GET /works` (every work with owner id/email and processing detail), `PATCH /works/{id}` — `shareable` and `status` only |
| Flags | `GET /flags`, `PUT /flags/{key}`, `DELETE /flags/{key}` |
| Spend | `GET/PUT/DELETE /budgets` — per-book and global caps with used-generation totals |
| Kill switch | `GET/PUT /kill-switch` — `normal`, `cache_only`, `hard_stop` |
| Series | `GET /series`, `PUT /works/{id}/series`, `POST /series/{id}/characters/{source}/merge` |
| Language models | `GET /llm/config` (providers, routes, shared access, account providers), provider create/update/delete/probe/models, `PUT /llm/routes/{task}`, `POST /llm/routes/{task}/probe`, `PUT /llm/shared-access`, `POST /llm/users/{id}/probe` |
| Dialogue corrections | `POST /chapters/{id}/corrections` (manual speaker overlay), `GET /dialogue-corrections` (audited; no web UI yet) |
| Quotas | `GET /quota` (global shared-model limits + per-account rolling usage), `PUT /quota` |
| Providers | `GET /providers` — read-only local registry |

Retries apply to `failed`/`cancelled`/`dead` jobs and reset attempts; cancellation applies to
`queued`/`failed`/`dead` jobs (running jobs cannot be interrupted — no cooperative worker
cancellation in this version). Every mutation appends an `admin_audit` row with actor, before,
after and reason in the same transaction. The web UI requires a typed reason for every
mutation. Full audit browsing and cast approval remain future work.

## Production

Step 0 of the roadmap: the operational base every deployment should have. Follow the
[production launch runbook](docs/runbooks/production-launch.md) for secrets, TLS,
accounts, monitoring, backups and the Android store build.

### Monitoring and alerting

The **monitoring profile** runs the monitoring stack the product already emits metrics for:
Prometheus, Alertmanager and Grafana — all self-hosted and free, no external services:

```bash
docker compose --profile monitoring up -d
```

- **API metrics**: `GET /api/v1/metrics` (or the `/api` alias) — HTTP request counters and
  duration histograms by route, plus DB gauges: jobs by state, job events by type, works by
  status, users, media bytes. Protected by `AAB_METRICS_TOKEN` (Prometheus sends it as a
  bearer token); on an instance with accounts enabled the endpoint also requires an admin
  credential when no scrape token is set.
- **Worker metrics**: `:9100/metrics` — worker loop ticks, loop errors, jobs handled by kind,
  protected by the same scrape token.
- **Dashboards**: Grafana at `:3001` (loopback only; open an SSH tunnel). Password is
  `admin`/`admin` unless you set `AAB_GRAFANA_ADMIN_PASSWORD` — always set it in production.
- **Local-only access**: Prometheus, Alertmanager and Grafana bind to `127.0.0.1`, so they are
  not reachable from the public internet even when the monitoring profile is running.
- **Alert rules** in `infra/monitoring/prometheus/alerts.yml`: API down, p95 latency, 5xx rate,
  job terminal failures, dead-letter, stuck queues, worker loop errors.
- **Notifications**: configure SMTP in `infra/monitoring/alertmanager.yml` or a webhook to any
  HTTPS endpoint you run (ntfy, your incident channel, …).

Alert runbook: [docs/runbooks/monitoring-alerts.md](docs/runbooks/monitoring-alerts.md).
Launch checklist: [docs/runbooks/production-launch.md](docs/runbooks/production-launch.md).

### Security hardening

- **Rate limits** (per user/IP): uploads 12/min, chapter renders 4/min, catalogue search 60/min,
  auth 10/min, everything else 600/min. Tunable via `AAB_RATE_LIMIT_*`; `0` disables.
- **Security headers** on every response (`X-Content-Type-Options: nosniff`, `X-Frame-Options:
  DENY`, `Referrer-Policy: no-referrer`, HSTS when `AAB_PUBLIC_BASE_URL` is https). API
  responses are `no-store`; audio/media use `private, max-age` so the browser can cache
  chapters while shared proxies never reuse a token-scoped response.
- **Upload validation**: magic-byte/suffix mismatches rejected, EPUB entry and decompressed-size
  caps (the zip-bomb class), canonical `rights_basis` set, language and length caps.
- **Account policy**: passwords ≥ 12 (`AAB_MIN_PASSWORD_LENGTH`), sliding-window login lockout
  (5 attempts/15 min, `AAB_LOGIN_MAX_ATTEMPTS`/`AAB_LOGIN_LOCKOUT_SECONDS`).
- **Audit log**: `admin_audit` covers admin mutations **and** `book.upload`, `user.register`,
  `user.login`, `user.refresh`, `user.logout`.
- **Log hygiene**: tokens never appear in logs; failed logins are logged by email + IP only.

### Backups and restore

```bash
./scripts/backup.sh                    # DB snapshot (SQLite backup API — consistent while running) + media
./scripts/backup.sh --keep 7           # keep newest 7 (AAB_BACKUP_KEEP)
./scripts/backup.sh list               # list backups
./scripts/backup.sh verify <dir>       # integrity check + row counts
./scripts/restore.sh <backup-dir>      # stop → verify → restore → start; stack mode detected
```

- Backups land under `AAB_BACKUP_DIR` (default `$AAB_HOME/backups`).
- Models are excluded by design (re-downloadable via `scripts/setup_tts.sh`).
- Restore drill: take a backup, stop the stack, delete the live db+media,
  `./scripts/restore.sh <dir>`, verify health + one chapter plays. Runbook:
  [docs/runbooks/backup-restore.md](docs/runbooks/backup-restore.md).
- `deploy/systemd/aab-backup.service` + `aab-backup.timer`: daily at 02:00, `Persistent=true`.

### TLS front door (edge)

```bash
docker compose --profile edge up -d    # Caddy: :443 (TLS) + :80 (redirect)
```

Routes `/api/*` and `/media/*` to the API, `/*` to the web app. Set
`AAB_PUBLIC_BASE_URL=https://…` — the refresh cookie becomes `Secure` and media auth tokens keep
working through the proxy. Runbook: [docs/runbooks/edge-tls.md](docs/runbooks/edge-tls.md).

### Native systemd hosting (one machine)

Units for API, worker, dedicated Ollama and the backup timer:
[docs/runbooks/native-systemd.md](docs/runbooks/native-systemd.md). The deployed Raspberry Pi
layout and v7 production state are in [deploy/README.md](deploy/README.md) and
[docs/runbooks/pi-v7-production.md](docs/runbooks/pi-v7-production.md).

## Docker (full stack)

Everything — API, worker and the built Next.js web app — comes up with one command. Docker and
Compose are the only requirements; no local Python or Node is needed (the Kokoro voice model is
fetched into the data volume on first start).

```bash
cp .env.example .env          # optional; the defaults work out of the box
docker compose up -d          # builds from source when it changed, then starts
```

- Web: <http://localhost:3000> (typed Next.js app, proxies `/api/*` and `/media/*` to the API)
- API: <http://localhost:8000/api/v1/health> and <http://localhost:8000/docs>
- Data: named volume `aab-data` holds the SQLite DB, uploads, audio and models;
  `docker compose down -v` deletes it.

Kokoro is baked into the Python image and the first start downloads its ~116 MB of weights into
the `aab-data` volume (the entrypoint does this before the API starts). Subsequent starts reuse
them. If the download cannot happen (offline install), the provider chain falls back to the
deterministic test voice so the rest of the pipeline still works.

Accounts are opt-in: set `AAB_JWT_SECRET` in `.env` to a long random value (≥ 32 bytes) to
enable local email/password accounts and gate the admin panel. The default is empty, which runs
in single-operator mode; no signing key is shipped.

Only rights-cleared content should be uploaded to a publicly reachable instance. Set
`AAB_ADMIN_TOKEN` as well if you want a break-glass operator credential. `AAB_PUBLIC_BASE_URL`
should match the browser-facing origin; the default assumes the web app on port 3000.

`AAB_ROLE` selects the process inside the Python image (`api`, `worker`, `all`, `models`); a
bare `docker run` defaults to `all`, starting API and worker together. CI builds both images and
boots the stack on every push.

Both processes run a startup preflight. An unwritable data/media/models directory, an
unreachable database, or an unusable secrets master key aborts startup with a named check; a
missing LLM route, an undecryptable provider key, a short auth secret, or a missing `ffmpeg`
is logged as a warning and the documented fallback applies. A stop request gives the worker
60 seconds (`stop_grace_period`) to requeue the in-flight job at its next chapter checkpoint
instead of leaving it leased.

## Series voice continuity

Works can belong to a series (`series` + `series_position`, set at upload or via
`PUT /api/v1/admin/works/{id}/series`, or per book in **Admin → Books → Link series**).
Book-local cast rows are matched to a **series character** by canonical name or alias
(`series_characters`); identities can be merged via
`POST /api/v1/admin/series/{id}/characters/{source}/merge`. The first book binds a
character's voice preset; every later book in the series reuses it, so a character
sounds identical in book two, three, and so on. Explicit per-book overrides still win
for that book, a series-character merge adopts a recorded voice, and a **Recast voices**
per book re-binds that book's engine assignments.

## Scanned PDFs: LLM chapter detection + character discovery

Some PDFs (especially scans) have no extractable text layer — or a broken one. The worker
detects the weak rule-based parse of such books and upgrades them via a **local LLM**
(`python/src/aab_llm/`):

1. **OCR the pages** — pages rendered by `pdftoppm`. Tesseract is the fast default
   (`AAB_OCR_PROVIDER=auto`, `tesseract`, or `ollama`); no LLM provider is required for
   tesseract. The optional Ollama vision model (`lfm3-omni:2b`, ~60 s/page) is used in
   `auto` when configured and otherwise tesseract is used.
2. **Identify chapters** — the text model lists chapter entries from OCR windows of 5 pages.
   Start pages are resolved **deterministically**: the first standalone title line after the
   Contents page (e.g. `Chapter 1\nThe Diamond` → page 13 in *Hunting Adeline*), not the
   Contents page where the model tends to guess.
3. **Character discovery** — the cast is read from the first pages of OCR text; if empty or
   weak, a base set is built from web search (SearxNG → Bing → DuckDuckGo) and merged with the
   model's findings.

Budgets keep it from "running through the whole book after a few attempts": identification
stops after `AAB_LLM_SCAN_MAX_EMPTY` consecutive empty windows or `AAB_LLM_SCAN_TIMEOUT_MIN`
wall clock (default: give up after 2 empty windows), and OCR itself is still needed to build
the book text. Fallbacks at every step: no provider → rules-only; JSON errors → retry, then
rules; OCR failure → rules. A scan with no LLM provider at all still becomes a
tesseract-OCR'd, rule-split book.

**Every book** (not only scans) now passes its final cast through one strict verification
call. The deterministic extractor supplies candidates with short context snippets, and the
LLM decides which of them are actual story participants. That removes false positives like
`God` from "even God would say ..." and `Fuck` from an exclamation, canonicalises names
(`Darcy` → `Mr. Darcy`), and returns voice persona cues. Those cues select persona-matched
Kokoro presets — a gender presentation cue, accent hint and style notes choose from the
provider's tagged voice bank, with a stable hash tie-break. Distinct presets are preferred;
if the bank is exhausted a small deterministic speed offset keeps repeated voices apart.
Set `AAB_LLM_VERIFY_CAST=required` on unattended installs so a missing model fails loudly
instead of silently restoring the old heuristic cast.

**Chapter attribution** is lazy: it happens when a chapter is first rendered, not during
ingest. The worker sends that chapter's ordered narration and dialogue lines to the dedicated
`attribution` route together with the accepted cast. The reply is a compact
`[[line, cast_index], ...]` map, where index `0` means the neutral base voice. The model
chooses speakers only — it never chooses a voice preset. Heading lines and operator
corrections never enter the pass. The answer is cached per chapter against the chapter
content hash, the cast hash, the prompt version and the route, so re-renders cost nothing. The
chapter title is given as context and prefixed onto the chapter's first line
(`[CHAPTER TITLE: …]`), which improves first-line speaker decisions.

Windows are sized from the provider's actual context budget **and** its output cap: a
window never asks for more `[[line, cast_index]]` pairs than `max_tokens` can answer in
one reply. A model that answers with a valid but empty list for a narration-only window
has said "base voice"; that is accepted, not treated as a failure, and a window that
keeps coming back empty is not split recursively. The cached-pass key includes the prompt
version, and it is `attribution-2`, so older cached passes are re-attributed on next render.

The budget is resolved from, in order: the provider's explicit `context_window` override, a runtime query to the endpoint
(Ollama `/api/show` and `/api/ps`, llama.cpp `/props`, OpenAI-compatible `/v1/models`), a small
model-family registry, and finally `AAB_ATTRIBUTION_CONTEXT_TOKENS`. Truncated or malformed
windows shrink and retry instead of failing the chapter. Lines the model leaves unresolved
keep their deterministic ingest guess; unresolved narration then goes through the rule-first
first-person check, which requires an accepted cast name and verbatim evidence. A
deterministic narration-mode check also strips any character voice the model assigns to
third-person narration or speech tags such as "she said." No route, or
`AAB_LLM_ATTRIBUTION=off`, runs the deterministic path alone; `required` fails the render
instead.

Dialogue attribution still starts with the deterministic ingest parser. This pass may
override a low-confidence guess but never a manual correction, and a correction made after
ingest is applied at the next render. Existing books pick up the new attribution on their next
render; old audio remains playable and there is no bulk backfill.

### Dialogue attribution v7 (Pi-fit candidate)

A side-by-side dialogue-only engine lives behind
`AAB_DIALOGUE_ATTRIBUTION_ENGINE=legacy|v7-shadow|v7` (default `legacy`). The legacy
attributor remains the default and the rollback path. `v7-shadow` computes and stores v7
proposals/cache while keeping legacy live output, cache and `applied=false` proposals;
`v7` applies only dialogue rows, marks proposals `applied=true`, resets non-manual dialogue
rows to the fallback baseline and clears the legacy cache. Optional work scoping uses
`AAB_DIALOGUE_ATTRIBUTION_V7_WORK_IDS` (empty = all works). Active v7 resolves narration POV
first so that name is authoritative, keeps deterministic/forced attribution where the text
proves a speaker, and asks the small model only for ambiguous dialogue in bounded batches of
12 (schema output, `think=false`, `temperature=0`, `seed=42`, `num_ctx=2048`,
`num_thread=4`, margin 220, max span 4000). Per-chapter cache keys cover content, cast,
context, config and prompt version; manual corrections are never overridden, and a fresh
pass deletes stale v7 cache rows. `AAB_LLM_ATTRIBUTION=auto|required|off` keeps its existing
meaning.

The deployed 4 GB Pi 5 currently runs **active `v7` with all works allowed** against the
dedicated `aab-ollama.service` on `127.0.0.1:11435` (`LLAMA_ARG_CTX_CHECKPOINTS=0`,
`LLAMA_ARG_CACHE_RAM=0`, `LLAMA_ARG_REPACK=0`; model `qwen3.5:4b-UD-Q3_K_XL`) with
`AAB_LLM_MEMORY_HANDOFF=1`. The worker releases TTS before a local Ollama call, unloads the
model afterwards, verifies worker RSS / `MemAvailable` and only then reloads TTS. Measured on
the Pi: a chapter v7 pass took 203.7–275.0 s (prompt ~6.3 tok/s, generation 0.47–0.74 tok/s);
render jobs took 395.7–493.8 s including TTS; the loaded model is ~2.63 GB; cached rebuild
after a manual correction took 150.4 s with no Ollama call. The Pi kernel lacks the memory
cgroup controller, so the unit's `MemoryHigh`/`MemoryMax` are not enforced.

The engine is backend-only: no frontend changes or redeploy are required, and there is no
v7 toggle/status/proposals UI. Existing chapter re-render (`rebuild: true`) triggers the
active path; manual speaker corrections are created through
`POST /api/v1/admin/chapters/{id}/corrections` and applied by a chapter re-render. Held-out
accuracy is **84.63%** (347/410) vs **87.56%** (359/410) for Q4_K_M — **2.93 pp lower and
below the 95% target** — so rollout is for validation and rollback is a config change. Full
state, measurements, findings and rollback are in
[docs/runbooks/pi-v7-production.md](docs/runbooks/pi-v7-production.md).

### Admin-managed LLM providers

The LLM endpoints are configured at runtime in **Admin → Language models**, not in the
environment. Providers and per-task routes live in the database (`llm_providers`,
`llm_routes`); the API key is entered once in the admin page, encrypted at rest with Fernet
(`AAB_SECRETS_KEY`, or a generated `0600` key file under the data directory), and decrypted
only when a worker builds a client for a job. The API never returns the key — only `has_key`
and the last four characters. Every mutation is audited without the key.

Four tasks are routed independently:

| Task | What it does | Safe default |
|---|---|---|
| `vision` | OCR of scanned pages | local Ollama + tesseract fallback |
| `chapters` | Chapter-list detection when the Contents page fails | local Ollama or a fast route |
| `cast` | Final cast verification and persona hints | a capable route |
| `attribution` | Lazy per-chapter speaker attribution (dialogue + narration) | the `cast` route unless changed |

Accounts can connect **one provider of their own** in **Settings → Narration AI** (web) or
**Settings → Narration AI** (Android). It serves every task for that account's books, and the
worker resolves it from the job's requester, so two people can prepare books at the same time
with different models. Admin accounts and operator-run jobs always use the shared routes.
`llm.shared_access` (default on, toggled in **Admin → Language models → Shared model
access**) lets accounts without their own provider inherit those routes. Turning it off
leaves such accounts unable to prepare books until they connect their own provider. The admin
console lists connected account providers with their address, model and key hint for
oversight, never the key itself, and can test one without exposing it.

Normal accounts may point at a LAN or hosted endpoint. To protect the server's private
network, their addresses are checked against loopback, private, link-local and reserved
ranges; a self-hoster whose model lives on the LAN can opt out with
`AAB_LLM_ALLOW_PRIVATE_URLS=1`. The administrator's own provider URLs are trusted as before.

Shared-model use is capped per account (see [Accounts](#accounts-still-0)): one book per
rolling week and two chapters per rolling day by default, both active at once. Uploads and
ingest count toward the book limit, chapter audio counts toward the chapter limit, and a
terminal job failure returns the slot. The numbers are global, edited in **Admin → Users**,
and stored as the `quota.shared_books_per_week` and `quota.shared_chapters_per_day` feature
flags. A generation request queues as many chapters as the allowance permits and reports the
rest as `deferred` with the next reset time.

A route has an optional, explicit fallback. `cast` **never** silently falls back to a different
provider: a wrong voice is worse than the neutral base voice, so a failed call goes to the
deterministic conservative path and the book is flagged for attention. Auth failures never
trigger fallback. The adapter does not send `response_format` (routers reject or ignore it),
requests JSON in the prompt, retries a truncated answer with a larger budget, and logs the
served model, `X-Routed-Via`, usage and latency.

Cast verification is batched (eight candidates per call). A truncated answer is split and
retried, and a failed batch degrades only its own names. A small gender-and-alias follow-up
runs for characters whose voice cue is still unknown; this LLM answer is the only evidence
allowed to hard-block an opposite-gender voice, so noisy pronoun heuristics never assign a
male voice to a female lead (or vice versa). Unknown gender stays deterministic and is
marked unverified.

Reasoning models can spend the output budget on hidden thinking. The **Test** button on a
provider probes five known off-switches (`reasoning_effort`, `reasoning`, `thinking`, and
`chat_template_kwargs` variants) and stores only a verified winner on the provider row;
jobs send that one knob and never stack multiple vendor-specific fields.

**Privacy:** a remote provider receives book text. The admin page warns when a provider is
not on `localhost`, and `vision` defaults to the local model so scanned books are not sent
off-machine unless you choose it. The bundled `freellmapi` router is a personal
experimentation service; treat it as a third party, not as private infrastructure.

`AAB_LLM_*` variables remain only as bootstrap values for the built-in local provider. Set
`AAB_LLM_PROVIDER=none` for a rules-only deployment (a global kill switch that leaves the
admin registry intact).

Validated against the real book: OCR of pages 1–5 returns the full chapter list
(`1. The Diamond`, `2. The Hunter`, …), and the deterministic start resolution maps
*The Diamond* to page 13, where the body line `The Diamond` appears.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `AAB_HOME` | `./var` | Root for the database, media and models |
| `AAB_DATABASE_URL` | `sqlite:///$AAB_HOME/aab.db` | Any SQLAlchemy URL; Postgres for scale |
| `AAB_MEDIA_DIR` | `$AAB_HOME/media` | Segment WAVs, chapter masters, manifests, uploads |
| `AAB_MODELS_DIR` | `$AAB_HOME/models` | Kokoro ONNX weights and voice bank |
| `AAB_TTS_PROVIDER` | `auto` | `auto`, `supertonic3`, `kokoro` or `fake`; `auto` prefers Supertonic 3, then Kokoro, then `fake`. Admin DB routing wins |
| `AAB_KOKORO_DEVICE` | `auto` | Kokoro ONNX device: `auto` prefers CUDA when usable, `gpu` requires CUDA, `cpu` forces CPU |
| `AAB_TTS_DEVICE` | `auto` | Device for local TTS engines: `auto` (prefer GPU when usable, else CPU), `gpu`, `cpu`. Per-provider admin override wins |
| `AAB_LLM_PROVIDER` | `ollama` | Bootstrap LLM mode: `ollama`, `llama_server`, `auto`, or `none` (rules-only kill switch) |
| `AAB_OLLAMA_BASE_URL` / `AAB_LLM_MODEL` | `http://127.0.0.1:11434` / `lfm3-omni:2b` | Bootstrap local provider and model (admin-managed routes take over at runtime) |
| `AAB_OLLAMA_TIMEOUT` | `600` | Per-call timeout (vision OCR is slow) |
| `AAB_LLM_BASE_URL` / `AAB_LLM_MODEL` / `AAB_LLM_API_KEY` | — | Legacy bootstrap for `llama_server`; prefer **Admin → Language models** (keys are encrypted at rest) |
| `AAB_LLM_ALLOW_PRIVATE_URLS` | off | Let normal accounts point their own provider at loopback/private/LAN addresses; leave off unless the model server is on your network |
| `AAB_OCR_PROVIDER` | `auto` | `auto`, `ollama` (vision) or `tesseract` |
| `AAB_SEARCH_URL` / `AAB_SEARCH_LIMIT` | — / `5` | SearxNG endpoint for the character base set (else DuckDuckGo HTML) |
| `AAB_LLM_SCAN_WINDOW` / `AAB_LLM_SCAN_FULL` | `5` / `0` | Pages per LLM call; `1` scans to the end of the book |
| `AAB_LLM_SCAN_MAX_EMPTY` / `AAB_LLM_SCAN_TIMEOUT_MIN` | `2` / `10` | Identification budgets — stop early instead of running the whole book |
| `AAB_CHARACTER_SEARCH_LIMIT` | `10` | Pages of OCR text used for the LLM character scan |
| `AAB_LLM_VERIFY_CAST` | `auto` | Final cast verification and the narration fallback: `auto` uses the LLM when configured and falls back conservatively, `required` fails on an unverified cast or an unresolved first-person speaker, `off` restores heuristic-only casting and the base voice |
| `AAB_CAST_VERIFY_LIMIT` / `AAB_CAST_CONTEXT_SNIPPETS` | `24` / `2` | Max candidates per verification call; context windows per candidate |
| `AAB_LLM_CHAPTER_TITLES` | `auto` | Complete and clean printed chapter names on the `chapters` route after parsing (one compact call per text-layer book; never blocks an import): `auto` or `off` |
| `AAB_LLM_STRUCTURE` | `auto` | Outline-guided chapter planning when a rule split looks suspicious (Contents page, one giant chapter, fallback chunks): `auto` or `off`. The model reads the front matter; boundaries are still assigned deterministically |
| `AAB_LLM_ATTRIBUTION` | `auto` | Chapter attribution: `auto` uses the `attribution` route and falls back to the deterministic rules, `required` fails the render instead, `off` skips the LLM pass entirely |
| `AAB_ATTRIBUTION_CONTEXT_TOKENS` | `4096` | Last-resort input context when the provider exposes no window and the model registry has no hint |
| `AAB_ATTRIBUTION_MAX_WINDOWS` | `40` | Hard cap on model calls/windows per chapter, so a bad chapter cannot loop |
| `AAB_DIALOGUE_ATTRIBUTION_ENGINE` | `legacy` | Dialogue attribution engine: `legacy`, `v7-shadow` (compute/store v7 proposals, keep legacy live output) or `v7` (apply dialogue rows only; Pi production currently uses `v7`) |
| `AAB_DIALOGUE_ATTRIBUTION_V7_WORK_IDS` | empty | Comma-separated work-id allowlist for v7; empty enables all works |
| `AAB_DIALOGUE_V7_BATCH` / `AAB_DIALOGUE_V7_MARGIN` / `AAB_DIALOGUE_V7_MAX_SPAN` | `12` / `220` / `4000` | v7 batch size, prompt context margin and max chapter span |
| `AAB_DIALOGUE_V7_NUM_CTX` / `AAB_DIALOGUE_V7_NUM_THREAD` | `2048` / `4` | v7 Ollama request context and CPU threads |
| `AAB_DIALOGUE_V7_THINK` / `AAB_DIALOGUE_V7_TEMPERATURE` / `AAB_DIALOGUE_V7_SEED` | `0` / `0` / `42` | v7 model request determinism settings |
| `AAB_DIALOGUE_V7_FORMAT` / `AAB_DIALOGUE_V7_MAX_CALLS` | `schema` / `40` | v7 output mode (`schema`, `json`, `prompt`) and hard call cap per chapter |
| `AAB_LLM_MEMORY_HANDOFF` | `1` | Release idle TTS before a local Ollama call, unload the model afterwards, verify memory and reload TTS |
| `AAB_LLM_HANDOFF_MIN_AVAILABLE_MB` / `AAB_LLM_HANDOFF_MAX_WORKER_RSS_MB` / `AAB_LLM_HANDOFF_UNLOAD_TIMEOUT` | `400` / `1024` / `120` | Handoff safety thresholds and Ollama unload timeout (seconds) |
| `AAB_PERSONA_VOICES` | `on` | Choose Kokoro presets from verified voice persona (gender cue, accent, style) instead of alphabetical rotation |
| `AAB_ADMIN_TOKEN` | empty | Shared token for write endpoints; empty means open |
| `AAB_JWT_SECRET` | empty | Enables local accounts when set (use ≥ 32 bytes); empty = single-operator; no default key is shipped |
| `AAB_SECRETS_KEY` | empty | Master key for LLM provider keys stored in the database; empty generates a `0600` key file under `AAB_HOME` |
| `AAB_PUBLIC_BASE_URL` | `http://localhost:8000` | Used when building absolute URLs; HTTPS makes the refresh cookie Secure |
| `AAB_API_URL` | `http://localhost:8000` | Where the Next.js dev server proxies `/api/*` and `/media/*` |
| `AAB_RATE_LIMIT_DEFAULT` | `600/60` | Sliding-window limit for the rest of the API; `capacity/window_seconds`; `0` disables |
| `AAB_RATE_LIMIT_SEARCH` | `60/60` | Catalogue search (`GET /books`) |
| `AAB_RATE_LIMIT_UPLOAD` | `12/60` | Upload intent (`POST /books`) |
| `AAB_RATE_LIMIT_GENERATE` | `4/60` | Chapter render requests (`POST .../audio`) |
| `AAB_RATE_LIMIT_AUTH` | `10/60` | Login/register/refresh |
| `AAB_MIN_PASSWORD_LENGTH` | `12` | Minimum account password length |
| `AAB_LOGIN_MAX_ATTEMPTS` | `5` | Failed logins per window before lockout |
| `AAB_LOGIN_LOCKOUT_SECONDS` | `900` | Lockout duration after the threshold |
| `AAB_WORKER_METRICS_PORT` | `9100` | Worker Prometheus metrics port; `0` disables |
| `AAB_METRICS_TOKEN` | empty | Bearer credential for API and worker `/metrics`; set for production |
| `AAB_BACKUP_DIR` | `$AAB_HOME/backups` | Backup destination (`scripts/backup.sh`) |
| `AAB_BACKUP_KEEP` | `7` | Backups retained by `make --keep` |
| `AAB_PROMETHEUS_PORT` | `9090` | Prometheus (monitoring profile) |
| `AAB_ALERTMANAGER_PORT` | `9093` | Alertmanager (monitoring profile) |
| `AAB_GRAFANA_PORT` | `3001` | Grafana (monitoring profile) |
| `AAB_GRAFANA_ADMIN_USER` / `AAB_GRAFANA_ADMIN_PASSWORD` | `admin` | Grafana (monitoring profile) |
| `AAB_EDGE_HTTPS_PORT` / `AAB_EDGE_HTTP_PORT` | `443` / `80` | Edge TLS front door (edge profile) |
| `HOST` / `PORT` | `0.0.0.0` / `8000` | Bind address for `scripts/dev.sh` |

## How the audio is keyed

Every segment is identified by `rk1:` — a SHA-256 over canonical JSON containing the text,
its phoneme form, language, **voice identity**, model weights hash, discretised performance
directives, policy version and a seed derived from the text.

The speaker slot is the *voice*, never a per-book character id. That is what allows the same
line, spoken by the same voice, to be reused across two different books: in the verified run
the second book paid for nothing. A character's identity is a voice-preset binding
(`characters` → `voice_profiles`), so changing one character's voice invalidates only that
character's segments. Both dialogue and narration are attributed per segment at render time;
a line with no accepted speaker stays unattributed and uses the base voice.

`POST /chapters/{id}/audio` with `{"force": true}` re-renders only when the chapter's voice
assignments changed since the current master was built. The render set stores a voice hash
and a generation counter: an unchanged chapter returns its ready audio, while a changed one
queues a fresh generation under a new job idempotency key. Masters are written under
`master-gN`, and the manifest is atomically replaced only when the new audio is complete, so
old audio keeps playing until the replacement is ready. Book detail and Admin mark chapters
whose audio is stale; no blind "rebuild everything" endpoint exists.

## Layout

```
apps/web/index.html          zero-build fallback player served by the API at /
apps/web/app/                Next.js App Router pages: listen, library, admin
apps/web/components/         typed player, sidebar, upload, auth and header components
apps/web/lib/                generated-type API client, auth context, helpers
apps/mobile/                 Expo / React Native Android client (see docs/mobile.md)
packages/contracts/          openapi.json + generated src/api.d.ts, re-exported as @aab/contracts
services/api/                layered HTTP surface: routers → services → aab_db
                             main.py (entrypoint) · app.py (factory) · dependencies · errors
                             schemas/ (pydantic IO models) · routers/ · services/ (use cases)
services/worker/worker/      job runner; ingest and tts handlers
python/src/aab_core/         ids, errors, settings, hashing
python/src/aab_db/           schema and every SQL statement
python/src/aab_ingest/       TXT, Markdown, HTML, EPUB → chapters
python/src/aab_story/        cast extraction, gender priors, speaker attribution
python/src/aab_tts/          render key, normalisation, segmentation
python/src/aab_audio/        WAV writing, AAC mastering, manifests
python/src/aab_providers/    the only place vendor SDKs may live
python/src/aab_jobs/         claim/lease/retry/requeue, drain loop
scripts/                     dev.sh, dev-web.sh, generate_contracts.sh, setup_tts.sh,
                             export_openapi.py, import_book.py, smoke.sh,
                             docker-entrypoint.sh (AAB_ROLE dispatch)
Dockerfile                   Python image: API, worker, model download
Dockerfile.web               multi-stage Next.js build → next start
compose.yaml                 api + worker + web, shared aab-data volume, optional models profile
.env.example                 Docker configuration template
docs/                        ADRs, specs, runbooks, licence register
```

## Tests

```bash
.venv/bin/python -m pytest python/tests -q
./scripts/smoke.sh            # HTTP end to end; uses the fake voice by default
npm run typecheck             # Next.js + generated contract types
npm run build                 # production web build
```

The same checks run in `.github/workflows/ci.yml` on every push and pull request, including a
diff check that fails if generated contracts were not regenerated after an API change.

`python/tests/test_resilience.py` is the worker-kill drill: a render is interrupted between
batches, the job keeps its live lease, a second worker refuses it, and recovery after lease
expiry produces exactly one render per key with no orphan claims.

The golden render-key vector in `python/tests/test_render_key.py` must not change without a
policy-version bump. It is the contract that keeps existing audio reusable.

## What is deliberately absent from the $0 launch

Nothing below is required to run the product; each is a later, independently revertible
opt-in, and the adapter boundary already exists.

| Absent | Why it waits | What enabling it touches |
|---|---|---|
| Cloud storage + CDN | local disk is enough for one host | media root / URL issuance |
| Postgres + pgvector | one writer is the launch shape | `AAB_DATABASE_URL` only |
| Managed identity (Cognito/OIDC) | local email+password accounts with JWT + rotating refresh | OIDC/enterprise SSO when paid |
| GPU TTS (Qwen3-TTS) | needs a paid account | one provider adapter |
| LLM story analysis | rules are free and deterministic | one provider adapter |
| Audit browsing, provider routing | admin plane ships with job/book/flag/budget/kill-switch controls; costing has no data at $0 | schema + admin UI |
| Quotas, billing, multi-tenant libraries | there is no spend and no tenant yet | API + schema |

## Constraints that shape every decision

- **No DRM bypass, no licence laundering.** Formats are parsed, never decrypted. Only
  rights-cleared content is shared system-wide; user uploads default to private.
- **Public domain is jurisdictional.** Every work carries a `rights_basis` and territory;
  sharing is a query-time predicate, not an assumption.
- **Characters outlive models.** Voices are pinned to a preset or reference clip plus a model
  binding. A fallback model produces a *new render set*, never a new voice mid-book.
- **No silent substitution.** The manifest records model family, policy version and the
  render key for every segment.
- **No Kafka, Kubernetes, dedicated vector database or permanent GPU** without a measured
  reason. At launch there is no queue broker beyond the `jobs` table.

## Read next

| Document | Answers |
|---|---|
| [`docs/adr/`](docs/adr/) | Which decisions are locked, and why |
| [`docs/specs/01-product-requirements.md`](docs/specs/01-product-requirements.md) | What we are building and for whom |
| [`docs/specs/07-infrastructure-and-cost.md`](docs/specs/07-infrastructure-and-cost.md) | The $0 profile, and what each paid step buys |
| [`docs/specs/09-project-structure.md`](docs/specs/09-project-structure.md) | Repository shape and boundary rules |
| [`docs/specs/10-directory-map-and-flows.md`](docs/specs/10-directory-map-and-flows.md) | Directory map and flowcharts for every runtime path |
| [`docs/runbooks/pi-v7-production.md`](docs/runbooks/pi-v7-production.md) | Current Pi 5 production state, v7 configuration, measured results, limitations and rollback |
| [`docs/CHECKLIST.md`](docs/CHECKLIST.md) | What is done, measured, and still open |
| [`docs/licences/register.md`](docs/licences/register.md) | Approved, restricted and blocked dependencies |
