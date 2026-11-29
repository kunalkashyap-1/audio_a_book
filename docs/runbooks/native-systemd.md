# Runbook: native systemd hosting (one machine)

For when you'd rather run the stack as system services than via `scripts/dev.sh` or Docker.

## Install

```bash
sudo cp systemd/aab-api.service systemd/aab-worker.service /etc/systemd/system/
sudo systemctl daemon-reload
```

Optional, same host — the daily backup timer:

```bash
sudo cp systemd/aab-backup.service systemd/aab-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
```

## Configure

Edit the units for your layout — `WorkingDirectory` (the repo checkout) and `ExecStart`
(the venv's uvicorn, or `systemctl edit aab-api`):

```bash
sudo systemctl edit aab-api
```

Both services share `AAB_HOME` (default `./var`). Optional env overrides in drop-in files:

```bash
sudo mkdir -p /etc/aab
sudo nano /etc/aab/api.env      # e.g. AAB_TTS_PROVIDER=kokoro, AAB_ADMIN_TOKEN=…
sudo nano /etc/aab/worker.env
```

## Start

```bash
sudo systemctl enable --now aab-api aab-worker
sudo systemctl enable --now aab-backup.timer   # daily 02:00, persistent
```

## Status and logs

```bash
sudo systemctl status aab-api aab-worker
sudo journalctl -u aab-api -f
```

## Notes

- Health: `curl -fsS http://127.0.0.1:8000/api/v1/health`
- Worker Prometheus metrics: `curl -s http://127.0.0.1:9100/metrics` (monitoring profile)
- To front the stack with TLS: install Caddy or nginx locally and proxy to `127.0.0.1:8000`.
- Backups: `./scripts/backup.sh` (works with systemd mode; `AAB_STACK=systemd` makes
  `scripts/restore.sh` use `systemctl stop/start`).
