# Deploying AAB on a Raspberry Pi 5 (systemd + venv)

This is the low-memory, always-on shape for a 4 GB Pi 5 running Debian 13 (arm64).
It is **optional**: `docker compose up` remains the default and is unchanged. Every
tuning knob below is off by default, so the same code runs normally elsewhere.

## 1. Packages

```bash
sudo apt update
sudo apt install -y python3-venv ffmpeg tesseract-ocr poppler-utils build-essential \
                    systemd-zram-generator
```

## 2. Code and virtualenv

The units in `deploy/systemd/` and `deploy/sync-to-pi.sh` assume one layout: the
checkout in the deploying user's home (`~/open_audio_book`), the venv beside it
(`~/open_audio_book/venv`), `.env` inside the checkout, and the service running as
that user. This is what the Pi actually runs:

```bash
cd ~
git clone <repo-url> open_audio_book
cd open_audio_book
python3 -m venv venv
venv/bin/pip install -e './python[postgres,supertonic3]'
```

A dedicated box can use a system user and `/opt/aab` instead; edit `User`, `Group`,
`WorkingDirectory`, `EnvironmentFile` and the `ExecStart` interpreter in both unit
files to match (the header comment says the same).

Model weights: run `scripts/setup_tts.sh` once as the `aab` user (Kokoro), and let
Supertonic download its ~400 MB assets into `AAB_MODELS_DIR` on first use, or copy
them from another install. The runtime auto-installer is disabled in production by
having the package pre-installed - a missing import must fail loudly, not pip-install
at 2 a.m.

## 3. Configuration

Everything lives in the repository's own `.env` - one file, no second config location:

```bash
cp deploy/aab.env.example .env
chmod 600 .env
editor .env        # set DATABASE_URL, AAB_API_HOST/PORT, secrets, LLM endpoint
```

`AAB_MEDIA_BUDGET_GB=50` caps the app's storage on the pen drive; the admin panel
(System section) shows usage against it. `AAB_WORKER_IDLE_UNLOAD_SECONDS=300` unloads
the TTS models after five idle minutes. `AAB_API_HOST`/`AAB_API_PORT` decide where the
API listens (`127.0.0.1` behind a tunnel, `0.0.0.0` for direct LAN access). The worker
binds no public address - only outbound connections plus its metrics port
(`AAB_WORKER_METRICS_PORT`).

### First administrator

Register on the web first. Accounts start as regular users; promote the account in the
database:

```sql
UPDATE users SET role = 'admin' WHERE email = 'owner@example.com';
```

PostgreSQL: Supabase SQL editor or psql. SQLite: `sqlite3 aab.db`. Sign in again so the
new role is issued in the access token.

## 4. Services

```bash
sudo cp deploy/systemd/aab-*.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now aab-api aab-worker
# Only when using local Ollama for attribution on the Pi (dedicated port 11435):
sudo systemctl enable --now aab-ollama
systemctl status aab-api aab-worker aab-ollama
journalctl -u aab-worker -f
```

They start automatically on boot (`enable`). The API listens on `127.0.0.1:8000`;
expose it with a Cloudflare Tunnel / Tailscale Funnel, then point the web app at it.

The dedicated `aab-ollama.service` listens on `127.0.0.1:11435` with
`LLAMA_ARG_CTX_CHECKPOINTS=0`, `LLAMA_ARG_CACHE_RAM=0` and `LLAMA_ARG_REPACK=0`; the
last flag keeps the loaded model to ~2.63 GB (merged ~2.31 GiB CPU buffer) on a 4 GB Pi 5
at the cost of slower generation. A normal/manual Ollama on `127.0.0.1:11434` is not
modified. Pull the fit model into the AAB model directory
(`OLLAMA_MODELS=/home/cr1pto/aab-data/ollama-models` in the unit):
`OLLAMA_HOST=127.0.0.1:11435 OLLAMA_MODELS=/home/cr1pto/aab-data/ollama-models ollama pull qwen3.5:4b-UD-Q3_K_XL`.

Vercel project → Settings → Environment Variables:

```dotenv
AAB_API_URL=https://aabapi.example.com   # scheme required, no trailing slash
```

`NEXT_PUBLIC_` is only for values the browser bundle needs; this one is read in
`next.config.ts` at build time, so the plain name is correct (prefixing it would break
the proxy). Enable it for Production (and Preview if you use preview deployments) and
redeploy: the value is read at build time, so an existing deployment keeps its old
config. The browser keeps calling the Vercel domain on purpose — `/api/*` and
`/media/*` are forwarded to `AAB_API_URL` server-side, which keeps the refresh cookie
first-party and avoids CORS. A missing or malformed value fails the build.

**The separately hosted frontend does not need a redeploy for v7.** Dialogue attribution
v7 is backend-only (API, worker, DB schema and the Pi Ollama unit); no web/mobile files
change and there is no v7 admin UI, toggle or proposals view. The existing UI can render
and re-render chapters; manual speaker corrections use the admin API and then a
**Re-render chapter** action.

## 5. Memory tuning

- zram swap (recommended over the pen drive):
  `/etc/systemd/zram-generator.conf` with `[zram0]` / `zram-size = min(ram / 2, 2048)`
  then `sudo systemctl daemon-reload && sudo systemctl start systemd-zram-setup@zram0`.
- Headless boot frees ~400-600 MB if the desktop is not needed:
  `sudo systemctl set-default multi-user.target`.
- Check throttling under load: `vcgencmd get_throttled` (`0x0` is healthy) and
  `vcgencmd measure_temp`.
- Dialogue attribution v7 is controlled by
  `AAB_DIALOGUE_ATTRIBUTION_ENGINE=legacy|v7-shadow|v7` (template default `legacy`),
  optionally scoped with `AAB_DIALOGUE_ATTRIBUTION_V7_WORK_IDS` (empty = all works).
  `v7-shadow` keeps legacy live output and stores v7 proposals/logs for manual review;
  `v7` applies dialogue rows only and leaves narration POV authoritative. The deployed
  4 GB Pi 5 currently runs **active `v7` for all works** with `AAB_LLM_MEMORY_HANDOFF=1`
  and `AAB_LLM_ATTRIBUTION=auto`; `deploy/aab.env.example` keeps `legacy` as the safe
  template default. See the
  [Pi v7 production runbook](../docs/runbooks/pi-v7-production.md) for the full current
  state, test evidence and rollback switches.
  The local Pi-fit model uses `num_ctx=2048`, `num_thread=4`, schema output,
  `think=0`, `temperature=0`, `seed=42`, batch 12, margin 220, max span 4000.
  Memory handoff (`AAB_LLM_MEMORY_HANDOFF=1`) releases TTS before a local Ollama
  attribution call, unloads the model afterwards, verifies worker RSS/available RAM,
  and only then reloads TTS. The default thresholds are 1024 MB worker RSS / 400 MB
  `MemAvailable`.
  Measured on the actual 4 GB Pi 5: a two-chapter fresh ingest took 83.9 s, a chapter v7
  pass took 203.7–275.0 s (prompt ~6.3 tok/s, generation 0.47–0.74 tok/s; render jobs
  395.7–493.8 s including TTS), and a cached manual-correction rebuild completed in
  150.4 s without an Ollama call. `LLAMA_ARG_REPACK=0` keeps the loaded model at
  ~2.63 GB; during load `MemAvailable` dipped to ~350–600 MB with zram swap pressure,
  then recovered to ~2.1 GB after handoff unloaded the model. The Pi kernel lacks the
  memory cgroup controller, so the unit's `MemoryHigh`/`MemoryMax` are **not enforced**.
  Evaluation caveat: on the frozen held-out set v7 scored 84.63% vs Q4 87.56% (still
  below the 95% target). The Pi rollout is active for validation; use the work allowlist
  or `AAB_DIALOGUE_ATTRIBUTION_ENGINE=legacy` to scope or roll back.

## 6. Admin visibility

The admin console's **System** section reads `GET /api/v1/admin/system`: host
memory/swap, load, temperature/throttle flags, media usage against the budget,
service state (`aab-api`, `aab-worker`), worker state (cold/warm/rendering) and the
job queue. On non-Linux Docker hosts the Linux-only fields are simply `null`.

## 7. Keeping the Pi in sync

Until the Pi is wired to git, push this working tree to it with:

```bash
./deploy/sync-to-pi.sh            # mirror the repo, then restart both services
./deploy/sync-to-pi.sh --no-restart
```

The current Pi backend was deployed this way from a clean commit (rsync copy, not a git
pull); the separately hosted frontend was not touched. The mirror excludes local state
(`venv`, `node_modules`, `.next`, caches, `var/`, the database, `.env`) so test data and
secrets never travel. Dependency changes still need one command on the Pi:
`~/open_audio_book/venv/bin/pip install -e ~/open_audio_book/python`.

For a manual (non-systemd) run, `scripts/start-backend.sh start|stop|status|logs`
launches API + worker with their logs in `$AAB_HOME/backend.log`, filtering the
health-check access lines that would otherwise dominate the file.

**Later (git-based)**: once the repositories are public/pullable, replace the rsync
with a Pi-side update unit - a `aab-update.service` running
`git -C ~/open_audio_book pull --ff-only && venv/bin/pip install -e python && sudo systemctl restart aab-api aab-worker`,
triggered by an `aab-update.timer` (every few minutes) or a webhook. The rsync script
refuses to run with uncommitted changes, so deployed code always matches a clean
release commit.

