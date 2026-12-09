# Runbook: native systemd hosting (one machine)

For when you'd rather run the stack as system services than via `scripts/dev.sh` or Docker.

## Install

```bash
sudo cp deploy/systemd/aab-api.service deploy/systemd/aab-worker.service /etc/systemd/system/
sudo systemctl daemon-reload
```

Optional, same host — the daily backup timer:

```bash
sudo cp deploy/systemd/aab-backup.service deploy/systemd/aab-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
```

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
