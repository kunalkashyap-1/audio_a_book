# Runbook: production launch

**Use when:** taking a fresh checkout to a public deployment, or auditing an existing one.
**Applies to:** the supported one-host profile (`compose.yaml` + edge profile). For native
systemd hosting, use `docs/runbooks/native-systemd.md` for the process side and keep every
check below.

Anything marked **operator** needs a credential or decision only the owner can provide.

## 1. Secrets and origin (operator)

Create `.env` from `.env.example` and set unique random values. Never reuse the examples.

```bash
cd /path/to/open_audio_book
cp .env.example .env

python3 - <<'PY'
import secrets
for key in ("AAB_JWT_SECRET", "AAB_ADMIN_TOKEN", "AAB_METRICS_TOKEN", "AAB_SECRETS_KEY"):
    print(f"{key}={secrets.token_hex(32)}")
PY
```

Set in `.env`:

| Variable | Required value |
|---|---|
| `AAB_JWT_SECRET` | ≥ 32 random bytes. Empty disables accounts entirely. |
| `AAB_ADMIN_TOKEN` | ≥ 16 random bytes. Break-glass operator credential. |
| `AAB_METRICS_TOKEN` | ≥ 16 random bytes. Prometheus sends it to both metrics endpoints. |
| `AAB_SECRETS_KEY` | Random bytes, or leave empty to generate a `0600` key file in `/data`. |
| `AAB_PUBLIC_BASE_URL` | The public `https://…` origin. Makes the refresh cookie `Secure` and enables HSTS. |
| `AAB_GRAFANA_ADMIN_PASSWORD` | A real password if the monitoring profile runs. |
| `AAB_BACKUP_DIR` | An off-box mount (not the same disk as `/data`). |

Verify the API refuses to start with a broken secrets setup, then starts cleanly:

```bash
docker compose config --quiet
docker compose up -d --build
docker compose logs api | grep -i preflight
```

Preflight is fatal for an unwritable data directory, an unreachable database and an
undecryptable provider key. It warns about a missing `AAB_JWT_SECRET`, weak tokens, a
missing `AAB_METRICS_TOKEN` and a missing `ffmpeg`.

## 2. HTTPS edge (operator: DNS + ports)

```bash
docker compose --profile edge up -d
curl -fsS "https://$AAB_HOST/api/v1/health"
```

The edge publishes 443/80 and proxies `/api/*` and `/media/*` to the API, everything else
to the web app. Requests to `/api/v1/metrics` still need `AAB_METRICS_TOKEN`.

Do **not** expose the raw API port or the monitoring ports publicly. Prometheus,
Alertmanager and Grafana bind to `127.0.0.1`; reach them through an SSH tunnel:

```bash
ssh -L 3001:127.0.0.1:3001 user@host   # Grafana
```

## 3. Accounts

```bash
# Self-registration creates a regular user. No HTTP route grants admin.
curl -fsS -X POST "https://$AAB_HOST/api/v1/auth/register" \
  -H 'Content-Type: application/json' \
  -d '{"email":"owner@example.com","password":"a-long-unique-password"}'

# Promote that account in the database:
#   UPDATE users SET role = 'admin' WHERE email = 'owner@example.com';
```

Equivalent SQL: `UPDATE users SET role = 'admin' WHERE email = 'owner@example.com';`
Sign in again so the access token carries the new role.

Then confirm:

- Session: access token 15 minutes, refresh session absolute 24 hours, rotation does not
  extend it (`python/tests/test_auth.py`).
- Change password at `/account`; it revokes every refresh session.
- Download a JSON data export at `/account` (library, progress, bookmarks).
- Sign-in is required for the web shell; the public catalogue remains readable.

**Still operator/process, not automated:** email verification, self-service password
reset (needs SMTP or a mail provider), and self-service account deletion (needs a
retention policy decision). Until those exist, handle them manually with the operator
token and a documented audit trail; do not advertise self-service recovery. Data export
*is* self-service: `GET /api/v1/auth/export` and the `/account` download button.

## 4. Monitoring and alerts

```bash
docker compose --profile monitoring up -d
curl -fsS -H "Authorization: Bearer $AAB_METRICS_TOKEN" \
  "https://$AAB_HOST/api/v1/metrics" | head
```

- Prometheus reads `AAB_METRICS_TOKEN` and sends it to `api:8000` and `worker:9100`.
- Configure a real receiver in `infra/monitoring/alertmanager.yml` and send a test alert.
- Set `AAB_GRAFANA_ADMIN_PASSWORD`; the default `admin/admin` is not acceptable.

## 5. Backup and restore drill (operator: storage target)

```bash
AAB_BACKUP_DIR=/mnt/offbox/aab ./scripts/backup.sh make --keep 7
LATEST=$(ls -1 /mnt/offbox/aab | tail -1)
./scripts/backup.sh verify "/mnt/offbox/aab/$LATEST"
```

Run a restore into a throwaway home at least once before launch:

```bash
AAB_HOME=/tmp/aab-restore ./scripts/backup.py restore "/mnt/offbox/aab/$LATEST"
```

Then confirm `aab.db` opens, `PRAGMA integrity_check` returns `ok`, and a known media file
exists. The automated suite covers the same path (`python/tests/test_backup.py`).

`deploy/systemd/aab-backup.timer` runs daily when using native hosting. Off-box copying and
retention are the operator's responsibility.

## 6. Android release (operator: Expo + Play credentials)

```bash
cd apps/mobile
npx eas init                       # links the Expo project (interactive)
npx eas credentials                # creates/uses the Android keystore
EXPO_PUBLIC_API_URL="https://$AAB_HOST" npx eas build --profile production --platform android
```

Before the first store build:

- Set `EXPO_PUBLIC_API_URL` to the public HTTPS origin in the EAS production environment.
- Keep `AAB_ALLOW_CLEARTEXT=0` (the production profile already sets it); release builds
  reject `http://`, `localhost`, `127.0.0.1` and `10.0.2.2`.
- `app.json` supplies the icon, adaptive icon, splash and notification/media permissions;
  `expo-audio` playback is background-enabled.
- `npx expo export --platform android` must pass in CI (`mobile` job).

## 7. Final verification

```bash
.venv/bin/python -m pytest python/tests -q
AAB_LLM_PROVIDER=none AAB_TTS_PROVIDER=fake ./scripts/smoke.sh
npm run typecheck && npm run build
npm run mobile:typecheck
cd apps/mobile && npx expo export --platform android --output-dir /tmp/aab-export
```

Then check, on the deployed host:

- `GET /api/v1/health` returns `status: ok` and the intended speech provider.
- A private upload returns 404 anonymously and 200 to its owner.
- A chapter seek returns `206` with `Cache-Control: private, max-age=3600`.
- `GET /api/v1/metrics` without the scrape token returns 401.
- A response carries `X-Request-ID`.
- Sign-in, refresh after 15 minutes, and sign-out work over HTTPS.
