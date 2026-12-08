# Android app (`apps/mobile`)

React Native client that mirrors the web shell: catalogue, library, book detail,
player and account settings, with background playback and offline chapter downloads.
It also includes the one-time introduction, a **My books** restore view inside the
library, and a **Narration AI** screen for the account's own provider. It talks to the
same FastAPI server through `@aab/contracts` types.

## Stack

| Concern | Choice |
|---|---|
| Runtime | Expo SDK 58, React Native 0.88, New Architecture |
| Routing | Expo Router (file based) |
| Server state | TanStack Query |
| Local state | Zustand |
| Auth storage | `expo-secure-store` |
| Audio | `expo-audio` (background playback, lock-screen metadata) |
| Files | `expo-file-system` + `expo-document-picker` |
| Icons | `lucide-react-native` |
| Theme | `apps/mobile/src/theme/tokens.ts` (same palette as the web app) |

Expo Go cannot run this app: background audio and native document/file access need a
development build. `npx expo run:android` builds one locally; `eas build --profile
development` builds one in the cloud (`eas.json`).

## Authentication

The web app keeps its refresh token in an HttpOnly cookie, which a native client cannot
use. The mobile client therefore calls body-token endpoints:

```
POST /api/v1/auth/mobile/register
POST /api/v1/auth/mobile/login
POST /api/v1/auth/mobile/refresh
POST /api/v1/auth/mobile/logout
POST /api/v1/auth/password
POST /api/v1/auth/onboarding/complete
GET  /api/v1/auth/export
```

Access tokens last 15 minutes and the refresh session lasts 24 hours (absolute). The
client refreshes silently when an access token expires, and refresh tokens rotate on use
without extending the 24-hour session. Logging out revokes the refresh token and clears
secure storage. Changing the password (Settings → Change password) revokes every session
on every device. The first sign-in shows a short introductory guide once per account;
completing it is recorded on the server, so it does not reappear on another device. The
public catalogue and playback of shareable books work without an account; library,
uploads, bookmarks and progress require one.

Settings → **Narration AI** manages the account's own provider through `/api/v1/me/llm`.
One provider + model serves every AI task for that account's books; without one, the
account uses the shared model while the administrator allows it. The same screen shows the
shared-model allowance (books this week, chapters today and each reset countdown); a
provider of the account's own removes those limits.

While the app is open it polls the account's activity feed every five seconds
(`/api/v1/events/poll`) and refreshes the affected screens, so ingest and chapter audio
finish without the user reopening anything. Polling pauses in the background.

Uploading previews the document's metadata (title, author, description, cover) before it is
sent, and the title field only becomes editable once a file is chosen. Browse lists the
account's own uploads first and can search Project Gutenberg / Standard Ebooks / Open
Library / Internet Archive, importing a result into the library. A book whose voices were
cast for a different speech engine shows a warning on its detail screen.

Point the app at a server with `EXPO_PUBLIC_API_URL`:

```bash
EXPO_PUBLIC_API_URL=http://192.168.1.20:8000 npm run mobile
```

`localhost` on a phone means the phone itself, so use the LAN address of the API.

Release builds fail closed: without `EXPO_PUBLIC_API_URL`, or with an `http://` URL, a
`localhost`/`127.0.0.1`/`10.0.2.2` host, the app shows a configuration error instead of
silently calling an emulator address. `app.config.js` also turns Android cleartext HTTP
off for production builds (`AAB_ALLOW_CLEARTEXT=0`), while development and internal
preview builds keep it on for local APIs.

## Playback and downloads

- One chapter master (`master_url`) is the playback unit. The player resumes from the
  server-side progress for signed-in users, otherwise from the device position.
- `expo-audio` plays in the background and publishes title, author, book and cover to
  the lock screen / notification. Sleep timer and 1×–2× speed live in the player store.
- **Download for offline** fetches each rendered chapter's master plus its manifest into
  the app documents directory. Playback prefers the local file, and a cached manifest
  keeps the chapter usable with no network.
- Progress syncs to `/api/v1/chapters/{id}/progress` while playing; bookmarks are read
  and written through the same account-scoped endpoints the web player uses.

## Run and validate

```bash
npm install                       # root workspace, once
npm run mobile:typecheck          # tsc --noEmit
npm run mobile                    # Metro + dev client

cd apps/mobile
npx expo run:android              # local native build + install
npx expo export --platform android --output-dir /tmp/aab-export
```

`expo export` is the fast CI check that Metro resolves every workspace import without
building an APK. The `mobile` job in `.github/workflows/ci.yml` runs both the typecheck
and the Android bundle on every push.

## Release

```bash
cd apps/mobile
npx eas build --profile preview --platform android    # APK for internal testing
npx eas build --profile production --platform android # AAB for Play
```

`eas.json` defines `development` (dev client APK), `preview` (internal APK) and
`production` (auto-incremented AAB). Set `EXPO_PUBLIC_API_URL` per profile with EAS
environment variables; never bake a LAN address into a store build. Link the project to
your Expo account once with `npx eas init`, then configure the Android keystore with
`npx eas credentials` (both require your Expo/Play credentials and are deliberately not
committed).

App icons and splash assets live in `apps/mobile/assets/` and are wired through
`app.json`: `icon.png`, `adaptive-icon.png`, `splash-icon.png` and `favicon.png`.
`expo-splash-screen` uses the dark `#121212` background so the launch matches the player.

## Layout

```
apps/mobile/app/                 Expo Router routes: (tabs), book/[id], player, upload, login, narration
apps/mobile/src/api/client.ts    fetch wrapper, token refresh, media URL signing
apps/mobile/src/auth/            auth provider + secure-store token persistence
apps/mobile/src/playback/        expo-audio player, Zustand store, status bridge
apps/mobile/src/lib/downloads.ts offline chapter files + cached manifests
apps/mobile/src/components/      shared UI (covers, badges, cards, mini player, screen, onboarding)
apps/mobile/src/theme/           design tokens matching the web palette
```
