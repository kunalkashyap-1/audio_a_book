# Project checklist

Updated as work progresses. Two gates are tracked separately: the **launch gate**, which is
met at $0, and the **quality-tier gate**, which is only reachable once paid inference is
enabled.

## Launch — complete

The complete flow runs on one machine with no cloud account, credits or paid keys.

- [x] Zero-cost profile recorded in [ADR-0007](adr/0007-zero-cost-local-first-launch.md):
      SQLite + local filesystem + Kokoro-82M int8 on CPU + static web player
- [x] One Python distribution (`python/`) and two entrypoints (`services/api`,
      `services/worker`) — no Docker, no Node build
- [x] `uv venv` + `uv pip install -e "python[kokoro,dev]"` installs cleanly
- [x] `scripts/setup_tts.sh` downloads and verifies the Apache-2.0 Kokoro int8 weights
      (89 MB) and voice bank (27 MB) into `var/models`
- [x] Deterministic fake-speech fallback so the pipeline runs before the model exists, and
      so CI never needs weights
- [x] Ingestion: TXT, Markdown, HTML, EPUB; Gutenberg boilerplate stripped; chapter headings
      detected at paragraph boundaries; unstructured text chunked
- [x] Story intelligence without an LLM: cast extraction, full-name folding, gender priors,
      quotative tags, single-mention, pronoun and two-hander alternation attribution, with
      per-segment `method` and `confidence`
- [x] Narration segmentation, speakable normalisation (abbreviations, dashes, quotes),
      sentence-aware splitting with a hard character budget
- [x] Canonical `rk1:` render key with golden vector and sensitivity tests
- [x] Voice identity as a preset/reference binding; the key's `spk` slot is the voice, never
      a per-book character id
- [x] SQLite schema created from the same SQLAlchemy metadata as the Postgres target; WAL,
      foreign keys and busy timeout enabled
- [x] Job queue with priorities, leases, retries, requeue-after-failure, and idempotency keys
- [x] Render claims so two concurrent requests cannot synthesise the same segment twice
- [x] Segment WAVs stored content-addressed; chapter masters AAC 64 kbps mono 24 kHz;
      manifest written beside the master with per-segment keys and speaker names
- [x] HTTP API: health, list/upload/get book, request chapter audio (202), poll manifest,
      generate a whole book, job status, range-capable `/media/{path}`
- [x] Optional `AAB_ADMIN_TOKEN` (header or bearer) gating writes; public reads
- [x] Local accounts: argon2id passwords, 15-minute JWT access + rotating opaque refresh
      session (absolute 24 hours), roles `user/admin`, accounts start as `user` (admin is
      granted by a SQL UPDATE), opt-in via
      `AAB_JWT_SECRET` (still $0); password change revokes every refresh session
- [x] Owner-scoped user data: `owner_id` on works, library shelf and per-chapter playback
      progress endpoints; additive SQLite column migration on startup
- [x] Static player: book list, cast chips, chapter list, upload, generation polling,
      autoplay, resume position, error surfacing (zero-build fallback served at `/`)
- [x] Typed Next.js web app in `apps/web`: App Router + TS + Tailwind 4, npm workspaces
      (no pnpm/corepack), same-origin rewrites for `/api/*` and `/media/*`
- [x] Generated contracts: `scripts/export_openapi.py` → `openapi.json` → `api.d.ts`, re-exported
      as `@aab/contracts`; no hand-written API types in the web app
- [x] Web flows: catalogue, book/cast/chapters, generate all, render polling, audio playback,
      upload, library shelf with deep links, tabbed admin management UI, sign-in UI
- [x] Admin plane: canonical `/api/v1/admin` with overview, job retry/cancel and event timeline,
      book `shareable`/`status` controls, feature-flag CRUD, read-only provider registry; every
      mutation requires a typed reason and appends an `admin_audit` row atomically
- [x] Browser auth: refresh on mount from HttpOnly cookie, access token in memory only,
      `Authorization` on API calls, `?token=` on media URLs, operator token still supported;
      `/account` changes the password (revoking every device) and downloads a JSON data export
- [x] Web verification: `npm run build` + `tsc --noEmit` pass; live e2e through :3000 rewrites
      registered, uploaded, generated, fetched a 356 KB manifest master, added to library and
      saved progress
- [x] Failed ingest marks revision and work `failed` instead of leaving them pending
- [x] Cross-book cache verified: second identical book `14 unique, 14 cached, 0 to render`,
      0.9 s vs 12.1 s
- [x] Voice change verified to invalidate one character's segments only
- [x] Layered API: routers → use-case services → `aab_db`, pydantic IO schemas, one error
      envelope, `/api/v1` with `/api` aliases, paginated catalogue, OpenAPI docs at `/docs`
- [x] 119 tests passing, including an HTTP contract suite (upload → ingest → 202 → 200
      manifest → range delivery, error envelope, privacy matrix, both prefixes), an auth
      contract suite (register/login/me, 409/401/403, regular role on registration, refresh rotation +
      revocation, owner visibility, library and progress scoping), an admin contract suite
      (gate matrix, retry/cancel state transitions + events, conflict cases, private catalogue
      visibility, audited work/flag writes, read-only providers, overview counts), render-claim
      exclusivity/expiry tests, and a worker kill drill (hard crash mid-render, live lease
      blocks a second worker, stale lease/claims recover to exactly one render per key)
- [x] Crash hardening: recovery releases claims for keys rendered before the kill, so a
      successful retry leaves no orphan `render_claims` rows
- [x] CI: `.github/workflows/ci.yml` runs pytest, HTTP smoke, generated-contract diff check,
      web typecheck and web build on every push and pull request, plus a second job that builds
      both Docker images and boots the stack
- [x] Docker: one `Dockerfile` for API/worker/models (`AAB_ROLE`), a multi-stage `Dockerfile.web`,
      and `compose.yaml` wiring all three services to a persistent `aab-data` volume; `docker
      compose up --build -d` is the whole stack
- [x] Docker safety: non-root image user, ffmpeg for AAC masters, health checks, `init: true`,
      restart policies, secrets via `.env`, and `.dockerignore` keeping venv/node_modules/data
      out of the build context
- [x] Startup preflight: writable data/media/models, reachable DB and a usable secrets master
      key abort startup; missing LLM routes, undecryptable provider keys, weak auth secrets and
      a missing `ffmpeg` are logged warnings with their documented fallback
- [x] Graceful shutdown: SIGTERM is cooperative, the worker requeues its in-flight job at the
      next chapter checkpoint, and Compose allows 60 s (`stop_grace_period`) before SIGKILL
- [x] Range requests verified (`206 Partial Content` with correct `Content-Range`)
- [x] Rights enforcement verified: non-public-domain uploads are absent from the anonymous
      catalogue; their book page, manifest and media return `404`; the operator token (header
      or `?token=` for `<audio>`) still reaches them
- [x] `scripts/smoke.sh` exercises the HTTP path headlessly
- [x] `.gitignore` covers data, virtualenv, caches and build artefacts

## Production — Step 0

The operational base for every deployment. Evidence: the full `python/tests` suite (409
passing at this revision, including the metrics/rate-limit/security-headers/upload-validation/
auth-audit/backup suites), `./scripts/smoke.sh` PASS, and the launch runbook
[docs/runbooks/production-launch.md](runbooks/production-launch.md).

- [x] Monitoring: Prometheus (`GET /api/v1/metrics`, `:9100/metrics`) + Grafana OSS (`:3001`) +
      Alertmanager with the alert rules in `infra/monitoring/prometheus/alerts.yml`
      (api-down, p95 latency, 5xx rate, job terminal failures, dead letter, queue stuck,
      worker loop errors). Metrics are protected by `AAB_METRICS_TOKEN` and Prometheus sends
      it as a bearer token; monitoring ports bind to `127.0.0.1`. Smoke asserts the API
      metrics endpoint.
- [x] Security hardening: sliding-window rate limits (upload 12/min, generate 4/min, auth 10/min,
      search 60/min, default 600/min; `0` disables); security headers + HSTS when
      `AAB_PUBLIC_BASE_URL` is https; security headers on media 404s; upload validation (magic-byte
      mismatch, canonical `rights_basis` set, language/length caps, EPUB entry + decompressed-size
      caps); password minimum length 12; login lockout (5 attempts / 15-min window); audits for
      `book.upload` + `user.register/login/refresh/logout/password_change`; no tokens in
      logs (failed logins logged
      by email + IP). API responses are `no-store` while audio uses `private, max-age`; every
      response carries `X-Request-ID` (upstream ids preserved). Access tokens last 15 minutes
      with an absolute 24-hour refresh session that rotation never extends.
- [x] Backups: `scripts/backup.py` — consistent SQLite snapshot via backup API + media copy,
      `--keep` pruning, `list`, `verify` (integrity + foreign-key + row counts), `restore`;
      `deploy/systemd/aab-backup.{service,timer}` (daily 02:00); runbooks
      [docs/runbooks/backup-restore.md](docs/runbooks/backup-restore.md) with a documented drill.
- [x] Edge/TLS: `infra/edge/Caddyfile` (Caddy, 443 TLS + 80 redirect; `:api/*` → `api:8000`,
      `/media/*` → `api:8000`, `/*` → `web:3000`); runbook [docs/runbooks/edge-tls.md](docs/runbooks/edge-tls.md).
- [x] Native hosting: `deploy/systemd/aab-api.service`, `aab-worker.service`; runbook
      [docs/runbooks/native-systemd.md](docs/runbooks/native-systemd.md).
- [x] Android release hardening: generated icon/adaptive/splash/favicon assets, release
      builds require an HTTPS `EXPO_PUBLIC_API_URL` (no emulator fallback), Android cleartext
      disabled for production, CI typechecks and bundles the app.
- [x] Docs: README "Production" section, `.env.example` additions, alert/backup/edge/native
      runbooks.

## Phase 2 — Ingestion and catalogue

Workstreams: DOCX + text-PDF parsers (stdlib-only), chapter confidence, block segmentation
(narration / dialogue / heading / verse), MinHash duplicate candidates, Gutendex + Standard
Ebooks connectors, on-demand catalogue import, presigned-PUT uploads, upload validation
(magic-byte mismatch, canonical rights_basis, language/length caps), chapter retitle.

Gate:

- [x] `detect_format` accepts `.docx`/`.pdf` with magic-byte consistency checks; `parse_docx`
      and `parse_pdf` parse in-memory generated fixtures (`test_docx_parse_*`, `test_pdf_parse`).
- [x] `split_chapters` sets confidence 0.8 (structural split) / 0.3 (chunked fallback)
      (`test_chapter_confidence`); `PUT /api/v1/admin/chapters/{id}` retitles with an audit row.
- [x] `split_blocks` emits narration/dialogue/heading/verse per chapter
      (`test_split_blocks_*`); the ingest worker inserts them per chapter.
- [x] MinHash (5-gram, 16 positions, content-addressed signatures): same book → similarity
      1.0 and a candidate row; different text → none (`test_record_duplicate_candidates`);
      admin-visible via `GET /api/v1/admin/duplicates`.
- [x] Catalogue: public `GET /api/v1/catalogue/search` across enabled connectors, unified
      result shape (`test_catalogue_search_endpoint_shape`); Gutendex + Standard Ebooks
      adapters (mocked) with rights fields.
- [x] On-demand import: `POST /api/v1/admin/catalogue/import` → worker `catalogue.import`
      downloads → saves → enqueues `ingest.revision` (`test_catalogue_import_worker_handler`);
      connector health recorded.
- [x] Connectors admin plane: `GET /api/v1/admin/catalogue`,
      `PUT /api/v1/admin/catalogue/{id}/enabled` (audited), imports audited.
- [x] Presigned PUT: `POST /api/v1/books/presign` + `PUT /media/uploads/{id}?token=...`
      (full flow test; bad token → 404; no secret → 403-family error).
- [x] No new dependencies: catalogue uses only stdlib (`urllib`, `xml.etree`, `zipfile`,
      `hashlib`); licence register review holds.

## Phase 3 — BookBrain

Workstreams: character registry (canonical name, aliases, descriptions, dialogue
evidence), dialogue attribution with explicit `certain/probable/uncertain/unattributed`
states, human corrections as a work-scoped overlay that survives reprocessing,
heuristic scene detection (block ranges), chapter summaries. Plus: `GET /api/v1/admin/characters`,
`POST /api/v1/admin/characters`, `POST /api/v1/admin/chapters/{id}/corrections`,
`GET /api/v1/admin/dialogue-corrections`, `GET /api/v1/chapters/{id}/segments`,
`GET /api/v1/chapters/{id}/summary`.

Gate:

- [x] `StoryCast.aliases` — aliases collected from folded names (`test_extract_cast_aliases_from_folded_names`).
- [x] `dialogue_certainty` — maps methods to certain/probable/uncertain/unattributed/narration
      (`test_dialogue_certainty_states`); stored on `narration_segments.attribution_state`.
- [x] `GET /api/v1/admin/characters` + `POST /api/v1/admin/characters` (audited; 409 on duplicate)
      (`test_admin_characters_crud`).
- [x] Dialogue corrections: `POST /api/v1/admin/chapters/{id}/corrections` (audited) +
      `GET /api/v1/admin/dialogue-corrections` (`test_admin_dialogue_corrections`,
      `test_dialogue_correction_applies_on_reprocess`).
- [x] Correction overlay survives reprocessing: ingest applies corrections keyed by dialogue
      text hash to every revision of the work.
- [x] `extract_scenes` — heuristic scene boundaries over chapter blocks
      (`test_extract_scenes_after_dialogue_run`, `test_extract_scenes_max_blocks`);
      recorded per chapter in `scenes` on ingest.
- [x] `extract_summary` — first 3 sentences (≤400 chars), recorded per chapter in
      `chapter_summaries` on ingest (`test_extract_summary_is_bounded_and_nonempty`,
      `test_chapter_summary_endpoint`).
- [x] Deterministic attribution retained; uncertainty states recorded; no auto-merge
      (corrections are human-reviewed by design). Attribution-F1 measurement deferred
      to the Phase 4 QC set (Phase 0 gates remain outstanding).
- [x] Dialogue attribution v7 side-by-side engine (`dialogue_v7.py`, env-selected
      `legacy|v7-shadow|v7`, dialogue-only application, deterministic forced lines,
      chapter cache, manual-correction overlay, stale-cache reset, per-line fallback);
      service-scoped Ollama memory handoff and dedicated Pi `aab-ollama.service`
      (`test_dialogue_v7.py`, `test_tts.py`). Validated on a 4 GB Pi 5 with active `v7`:
      fresh ingest, chapter renders, cached manual-correction rebuild and generation-2
      master passed; held-out accuracy 84.63% vs Q4 87.56% (still below the 95% target).
      State, measurements and rollback: [runbooks/pi-v7-production.md](runbooks/pi-v7-production.md).

## Phase 5 — Mastering, player, export

Workstreams: export (M4B with chapter markers), player (sleep timer, bookmarks, speed,
prefetch), accessibility, loudnorm. Partially in budget: all web player work above is
implemented; the loudnorm two-pass master is pre-existing (`aab_audio.build_master`).

Gate:

- [x] M4B: `build_m4b` concatenates chapter masters (`aab_audio/m4b.py`) with ffmetadata chapter
      entries; `test_m4b_export_end_to_end` renders + exports + downloads via the API.
- [x] Queued at user_waiting (priority 15): `export.m4b` job kind, `GET /books/{id}/export/m4b`
      status, media predicate extended to `exports/{work_id}.m4b`.
- [x] Player (web): speed control (HTML playback rate + persisted `aab:rate`), sleep timer
      (`aab:sleepUntil`, pauses at expiry), bookmarks: `POST/GET/DELETE /api/v1/library/bookmarks…`,
      `aab_db.bookmarks` + `upsert_bookmark/list_bookmarks/get_bookmark/delete_bookmark`,
      `test_bookmarks.py`.
- [x] Prefetch (web): spec-05 §8 thresholds (55% or ≤2 min left) + adaptive buffer guard in
      `PlayerApp.shouldPrefetch`; `nextChapter` starts from the prefetched manifest to skip the
      render wait (passive best-effort via `api.renderStatus`).
- [x] Accessibility: aria labels/roles (chapter rows, controls, live status, progressbar),
      global `focus-visible` outlines, `lang="en"` on `<html>`, keyboard operable native controls.
- [x] Mastering two-pass loudnorm: `aab_audio.build_master` (existing) + QC (Phase 4).

## Phase 6 — Admin (partial)

Admin plane v1 done; Phase 8 (Android) client scaffolded in `apps/mobile`.

Gate:

- [x] `GET /api/v1/admin/audit` — paged, filterable audit browse (actor, action, target_type,
      target_id); every admin mutation appends an audit row in the same transaction.
- [x] Budgets (Phase 6): `budgets` + `spend_records` tables;
      `db.set_budget/get_budget/delete_budget/list_budgets/exceeds_budget/
      record_spend/spend_total_ms`; admin `PUT/GET/DELETE /api/v1/admin/budgets`
      (audited `budget.set`/`budget.delete`); the tts job hard-stops with `budget_exceeded`
      when the book or global budget is spent; new-gen segment durations are recorded per book
      (`test_book_budget_stops_render`, `test_spend_recording`, `test_budget_crud_and_audit`,
      `test_audit_browse`).
- [x] Kill switch (three modes `normal` / `cache_only` / `hard_stop`, spec 06-admin §7.3;
      `Paused`, DB-backed `kill_switch` flag, worker 1 s polling + per-call re-check,
      **5 s gate**, requeue without losing attempts, audited `GET/PUT /api/v1/admin/kill-switch`,
      Admin → Overview card; `python/tests/test_kill_switch.py`).
- [x] Budget management UI on the admin plane — **Spend** tab
      (`GET/PUT/DELETE /api/v1/admin/budgets`, per-book + global caps, audit,
      `docs` semantics from `test_budget_crud_and_audit`).

## Phase 7 — Cloning, OCR, multilingual (partial)

Gate:

- [x] Cloning off by default: `cloning_enabled` flag (off until set); the tts handler falls
      back to the base voice preset for `source_type="clone"` profiles
      (`test_cloning_off_by_default`).
- [x] OCR real (`OCRProvider`, tesseract + optional Ollama vision, `AAB_OCR_PROVIDER`):
      scanned PDFs no longer require an LLM; `parse_pdf` still raises for a missing text
      layer but the worker OCRs and splits the scan; WER < 15% on a clean scanned sample
      (`test_ocr_scanned.py`, `test_llm_ocr.py`, `test_llm_parse_scanned.py`);
      `test_parse_pdf_rejects_missing_text_layer`; sample scanned PDF from
      `scripts/sample_books.py`.
- [x] Full multilingual voice bank: provider traits carry `languages`; `ensure_voices`
      picks a compatible base/character bank from the book language, and the handler
      re-picks per segment language when `multilingual_enabled` is set. Kokoro's bank now
      includes ES/FR/HI/IT/JA/PT/ZH voices; Supertonic 3 tags all ten voices for its 31
      languages. Untagged providers are unchanged (`test_language_bank_filters_voice_candidates`,
      `test_ensure_voices_uses_the_book_language_bank`, `test_multilingual_flag_renders`).
- [x] Content-based language detection: ingest overrides a wrong declared language when
      the text is dominated by another script (`test_ingest_detects_devanagari_and_uses_hindi_segments`);
      catalogue imports prefer the clicked card's language, then detect again from the
      downloaded text (`test_catalogue_card_language_beats_a_wrong_edition_default`).
- [x] Unsupported-language preflight: ingest and render fail with `unsupported_language`
      before cast/segment/synthesis work when no real engine speaks the detected language;
      the fake fallback never counts as support (`test_ingest_stops_before_segments_when_the_engine_cannot_speak_the_text`,
      `test_tts_preflight_stops_before_synthesis`, `test_fake_fallback_never_claims_language_support`).
- [x] Series voice continuity: series registry, name/alias matching, first-book voice
      binding, identity merge, admin linking (`python/tests/test_series.py`).
- [x] Android (Phase 8) — Expo SDK 58 / React Native client in `apps/mobile`:
      browse, search, library, book detail, upload, account settings, and a player with
      background/lock-screen audio (`expo-audio`), sleep timer, speed, bookmarks,
      progress sync and offline chapter downloads. Body-token mobile auth endpoints
      (`/api/v1/auth/mobile/*`) avoid the web's HttpOnly refresh cookie; tokens live in
      `expo-secure-store`. See `docs/mobile.md`.

## Specification — complete

- [x] Requirements analysis; conflicts identified (free tier, lazy generation, cache vs
      personalisation, cross-book identity)
- [x] Nine specifications and seven ADRs
- [x] Licence register with approved, restricted and blocked dependencies
- [x] Runbooks: provider incident, kill switch, backup/restore
- [x] AWS pricing and free-tier terms recorded for the later opt-in path
- [x] TTS candidates reviewed: Qwen3-TTS 0.6B/1.7B, Kokoro-82M, Chatterbox, CosyVoice 3,
      MOSS-TTS, Piper, Phonon, Chirp 3 HD, Polly, ElevenLabs
- [x] Non-commercial and copyleft licences excluded (XTTS-v2 CPML, F5-TTS CC-BY-NC,
      ebooklib AGPL, PyMuPDF AGPL); Piper per-voice audit outstanding
- [x] Catalogue sources reviewed: Gutendex, Project Gutenberg, Standard Ebooks, Open Library

## Quality-tier gate — outstanding

Everything here requires either a paid account or a corpus that does not exist yet. None of
it blocks the $0 launch.

- [ ] Kokoro CPU throughput at a larger sample than the launch run (single observed sample:
      15 segments / 35.9 s of audio / 12.1 s wall **including cold model load**, i.e. an
      RTF around 0.34; not a benchmark)
- [ ] Qwen3-TTS 1.7B RTF on L4 at batch 1 / 8 / 16 — the number that decides the paid tier
- [ ] Qwen3-TTS 0.6B RTF at the same batch sizes
- [ ] Time-to-first-audio, cold and warm worker (cloud)
- [ ] Voice-identity stability: 200 segments from one reference clip, speaker-embedding
      cosine ≥ 0.85, plus a 20-sample ABX
- [ ] Kokoro on a mid-range Android (GPU delegate): RTF, APK/asset size, battery
- [ ] End-to-end book cost on 3 titles including 20% retry/QC overhead
- [ ] Attribution F1 against a 200-segment hand-labelled set across 3 novels, for DeepSeek
      V4.1 Flash, Gemini 3.5 Flash-Lite and Qwen3.8-Flash. (The Pi-fit v7 candidate has a
      frozen 410-line held-out score of 84.63% vs Q4 87.56%, below the 95% target; broader
      benchmark coverage remains open.)
- [ ] Alias recall and character precision on the same set
- [ ] Failure taxonomy for the rule-based attributor (invented speaker, missed attribution,
      merged characters), which shapes the correction UI
- [ ] SQLite → Postgres migration drill with a real dataset
- [ ] Local disk → object storage + CDN migration drill

## Legal and policy — outstanding

- [ ] Public-domain determination by territory; confirm US-only launch stance
- [ ] Project Gutenberg terms review: bulk access, attribution, mirroring
- [ ] Standard Ebooks attribution requirements
- [ ] Voice-cloning consent policy drafted (feature is off)
- [ ] Data-processing terms for private uploads: which providers may see user content
      (relevant only once an LLM adapter is enabled)
- [ ] Piper per-voice licence audit, if Piper is ever used

## Decisions — accepted

- [x] ADR-0001 modular monolith on one host
- [x] ADR-0002 PostgreSQL as target system of record (launch amended)
- [x] ADR-0003 voice identity is a reference clip or preset binding
- [x] ADR-0004 render key and immutability
- [x] ADR-0005 provider boundary
- [x] ADR-0006 pre-generation before lazy generation (deferred at launch)
- [x] ADR-0007 zero-cost local-first launch profile
