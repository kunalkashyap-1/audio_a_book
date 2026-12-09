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

Register on the web first. Accounts start as regular users; promote the account on the
host with the operator script:

```bash
cd ~/open_audio_book
./scripts/make-admin.sh owner@example.com
```

The script reads the repository `.env`, works with SQLite and PostgreSQL, and records an
audit row. Equivalent SQL:
`UPDATE users SET role = 'admin' WHERE email = 'owner@example.com';`
(SQLite: `sqlite3 aab.db`; PostgreSQL: Supabase SQL editor or psql). Sign in again so the
new role is issued in the access token.

## 4. Services

```bash
sudo cp deploy/systemd/aab-*.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now aab-api aab-worker
systemctl status aab-api aab-worker
journalctl -u aab-worker -f
```

They start automatically on boot (`enable`). The API listens on `127.0.0.1:8000`;
expose it with a Cloudflare Tunnel / Tailscale Funnel, then point the web app at it.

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

## 5. Memory tuning

- zram swap (recommended over the pen drive):
  `/etc/systemd/zram-generator.conf` with `[zram0]` / `zram-size = min(ram / 2, 2048)`
  then `sudo systemctl daemon-reload && sudo systemctl start systemd-zram-setup@zram0`.
- Headless boot frees ~400-600 MB if the desktop is not needed:
  `sudo systemctl set-default multi-user.target`.
- Check throttling under load: `vcgencmd get_throttled` (`0x0` is healthy) and
  `vcgencmd measure_temp`.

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

The mirror excludes local state (`venv`, `node_modules`, `.next`, caches,
`var/`, the database, `.env`) so test data and secrets never travel. Dependency
changes still need one command on the Pi:
`~/open_audio_book/venv/bin/pip install -e ~/open_audio_book/python`.

For a manual (non-systemd) run, `scripts/start-backend.sh start|stop|status|logs`
launches API + worker with their logs in `$AAB_HOME/backend.log`, filtering the
health-check access lines that would otherwise dominate the file.

**Later (git-based)**: once the repositories are public/pullable, replace the rsync
with a Pi-side update unit - a `aab-update.service` running
`git -C ~/open_audio_book pull --ff-only && venv/bin/pip install -e python && sudo systemctl restart aab-api aab-worker`,
triggered by an `aab-update.timer` (every few minutes) or a webhook. The rsync script
keeps working meanwhile and stays useful for testing an uncommitted tree.

