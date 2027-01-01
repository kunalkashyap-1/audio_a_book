# Runbook: native systemd hosting (one machine)

For when you'd rather run the stack as system services than via `scripts/dev.sh` or Docker.

## Install

```bash
sudo cp deploy/systemd/aab-api.service deploy/systemd/aab-worker.service /etc/systemd/system/
sudo systemctl daemon-reload
```

Optional, same host — the dedicated low-memory Ollama for v7 attribution (port 11435,
separate from a manual Ollama on 11434) and the daily backup timer:

```bash
sudo cp deploy/systemd/aab-ollama.service /etc/systemd/system/
sudo cp deploy/systemd/aab-backup.service deploy/systemd/aab-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
```

See [deploy/README.md](../../deploy/README.md) for model pull, flags and memory tuning, and
[pi-v7-production.md](pi-v7-production.md) for the currently deployed 4 GB Pi state.

## Configure

The units ship with the Pi layout: checkout in `~/open_audio_book`, venv beside it,
`.env` inside the checkout, service running as the deploying user. Edit the units (or
`systemctl edit aab-api`) if your paths differ:

```bash
sudo systemctl edit aab-api
```

Both services read the same `.env`; copy the template and set secrets there:

```bash
cp deploy/aab.env.example .env
chmod 600 .env
editor .env                     # AAB_ADMIN_TOKEN, AAB_JWT_SECRET, database URL, …
```

## Start

```bash
sudo systemctl enable --now aab-api aab-worker
sudo systemctl enable --now aab-ollama         # only if using local Ollama on :11435
sudo systemctl enable --now aab-backup.timer   # daily 02:00, persistent
```

## Status and logs

```bash
sudo systemctl status aab-api aab-worker aab-ollama
sudo journalctl -u aab-api -f
sudo journalctl -u aab-worker -f
```

## Notes

- Health: `curl -fsS http://127.0.0.1:8000/api/v1/health`
- Worker Prometheus metrics: `curl -s http://127.0.0.1:9100/metrics` (monitoring profile)
- Dedicated Ollama: `curl -sS http://127.0.0.1:11435/api/ps` (empty after handoff unloads
  the model); see [deploy/README.md](../../deploy/README.md) for the flags and model.
- The current Pi production profile runs active v7 dialogue attribution with memory handoff;
  the Pi kernel lacks the memory cgroup controller, so `MemoryHigh`/`MemoryMax` on
  `aab-ollama` are not enforced. See [pi-v7-production.md](pi-v7-production.md).
- To front the stack with TLS: install Caddy or nginx locally and proxy to `127.0.0.1:8000`.
- Backups: `./scripts/backup.sh` (works with systemd mode; `AAB_STACK=systemd` makes
  `scripts/restore.sh` use `systemctl stop/start`).
