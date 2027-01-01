# Runbook: Pi 5 backend with v7 dialogue attribution

Last verified: **2027-01-01** on a **4 GB Raspberry Pi 5** (4-core Cortex-A76, Debian 13,
Ollama 0.40.16, 2 GB zram swap).

This is the current production backend profile. The separately hosted web frontend is
**not changed by v7** and does not need a redeploy: all v7 work is in the API, worker,
database schema and Pi systemd unit. The frontend has no v7 toggle, proposal view or
correction UI.

## Current Pi state

- **Services:** `aab-api`, `aab-worker` and `aab-ollama` are active.
- **Code deployment:** the Pi tree is synced from a clean local commit with
  `./deploy/sync-to-pi.sh` (rsync), not a Pi-side `git pull`.
- **Dialogue engine:** `AAB_DIALOGUE_ATTRIBUTION_ENGINE=v7` on the Pi.
- **Rollout scope:** `AAB_DIALOGUE_ATTRIBUTION_V7_WORK_IDS=` (empty = all works).
- **Legacy switches:** `AAB_LLM_ATTRIBUTION=auto`; cached playback and existing audio are
  unaffected by attribution changes until a chapter is rendered again.
- **Memory handoff:** `AAB_LLM_MEMORY_HANDOFF=1`.
- **Dedicated Ollama:** `aab-ollama.service` listens on `127.0.0.1:11435` with
  `OLLAMA_MODELS=/home/cr1pto/aab-data/ollama-models`,
  `LLAMA_ARG_CTX_CHECKPOINTS=0`, `LLAMA_ARG_CACHE_RAM=0` and `LLAMA_ARG_REPACK=0`.
  A normal/manual Ollama on port `11434` is untouched.
- **Routes (database overrides `.env`):** `cast`, `chapters` and `vision` use the
  `freellmapi` route; `attribution` uses the local Ollama provider
  `lp_01M9ECRYDDGWKJJM1Q` at `http://127.0.0.1:11435`, model
  `qwen3.5:4b-UD-Q3_K_XL`, `context_window=2048`, `timeout_s=3600`.

### Pi `.env` profile

```dotenv
AAB_DIALOGUE_ATTRIBUTION_ENGINE=v7
AAB_DIALOGUE_ATTRIBUTION_V7_WORK_IDS=
AAB_LLM_ATTRIBUTION=auto
AAB_LLM_MEMORY_HANDOFF=1
```

`deploy/aab.env.example` deliberately keeps `AAB_DIALOGUE_ATTRIBUTION_ENGINE=legacy` as
the safe template default; production Pi overrides it to `v7` for validation.

## Locked model and request profile

- Model: `qwen3.5:4b-UD-Q3_K_XL` (Ollama 0.40.16 on Pi).
- Request/runtime options: `num_ctx=2048`, `num_thread=4`, schema output,
  `think=false`, `temperature=0`, `seed=42`, batch 12, margin 220, max span 4000.
- `LLAMA_ARG_REPACK=0` reduces the loaded model from `3,152,669,572` to
  `2,631,202,241` bytes and merges the CPU model buffer to `2,313.09 MiB`; generation
  becomes slower but memory pressure no longer causes zram thrashing.

## Measured Pi 5 results (2027-01-01)

Fixture: 2-chapter, 456-word test book uploaded fresh through `POST /api/v1/books`.

- **Ingest:** 83.9 s; 2 chapters, 83 segments; final cast 4 accepted
  (`Elena Voss`, `Marco`, `Tomas`, `Vera`), 1 rejected (`Marrow`), LLM-verified.
- **Chapter I (active v7):** render job 493.8 s; model load ~42 s; prompt 976 tokens in
  155.0 s (6.30 tok/s); generation 57 tokens in 120.0 s (0.47 tok/s); v7 call 275.0 s.
  22/22 groups answered (14 deterministic forced, 8 LLM-resolved); 20/22 correct before
  correction.
- **Chapter II (active v7):** render job 395.7 s; narration pass ~8 s via `freellmapi`;
  model load ~51 s; prompt 774 tokens in 121.6 s (6.37 tok/s); generation 62 tokens in
  82.1 s (0.74 tok/s); v7 call 203.7 s. 18/18 groups answered (8 forced, 10 LLM);
  10/18 correct (the 8 narrator lines were assigned to Vera; the unresolved narrative
  POV contributed).
- **Manual correction + cache:** admin correction changed `Look at the threads.` to Marco
  (`attribution_source=manual`, `attribution_state=certain`). `POST .../audio` with
  `{"rebuild":true}` completed in 150.4 s as generation 2 (`master-g2.m4a`, 45/45
  segments); logs showed narration and dialogue v7 both **cached** with no Ollama call
  or model load, and the manifest recorded `speaker: Marco`.
- **Memory:** during model load `MemAvailable` dipped to roughly 350–600 MB and zram swap
  rose to roughly 1.0–1.7 GB; after handoff unloaded the model, `/api/ps` was empty and
  `MemAvailable` was ~2.1 GB (swap ~1.0 GB). `MemoryHigh=3000M` / `MemoryMax=3400M` are
  present in the unit but **not enforced** because this Pi kernel has no memory cgroup
  controller (`cpuset cpu io pids` only).
- **Tests:** local suite `659 passed`.

### Held-out accuracy caveat

On the frozen held-out set v7 scored **347/410 = 84.63%** (Wilson 95% CI 80.8–87.8%)
versus Q4_K_M baseline **359/410 = 87.56%**: **−12 lines / −2.93 pp**, and still below
the **95% target**. Deterministic forced lines are unchanged (89/97); all regressions are
in non-forced LLM attribution (258/313 vs 270/313). The Pi rollout is active for
validation/evaluation; keep the allowlist or legacy switch ready for rollback.

## Known limitations

- Pi v7 inference is slow (~3.5–4.5 minutes per small chapter including model load, plus
  TTS); `LLAMA_ARG_REPACK=0` trades generation speed for lower memory.
- Narration self-ID matching (`python/src/aab_llm/narration.py`) accepts canonical/alias
  forms only. Chapter II's `I, Elena` does not bind to canonical `Elena Voss`; chapter I
  resolved through the full self-ID `My name is Elena Voss`. This is a separate
  first-name/alias gap to address with tests.
- Chapter I's `That will go over well.` remains misattributed to Elena Voss in the test
  book; only the manual-correction path was exercised on the other wrong line.
- No v7 admin UI: use the admin API for corrections and re-render chapters from the
  existing frontend to apply them.

## Manual test and operations

From the existing frontend: upload a book and render chapters, or use **Re-render
chapter** (the chapter menu sends `rebuild: true`). On the Pi this runs the active v7
path. To test a manual speaker correction:

```bash
curl -sS -X POST \
  -H "X-Admin-Token: $AAB_ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"segment_text_hash":"<hash>","speaker_name":"Marco","reason":"manual test"}' \
  "http://<pi-api-host>:8000/api/v1/admin/chapters/<chapter_id>/corrections"
```

Then trigger **Re-render chapter** in the frontend (or `POST /api/v1/chapters/<id>/audio`
with `{"rebuild": true}`). The rebuild should reuse cached narration/v7 attribution, mark
the corrected segment `manual`/`certain`, and publish the next `master-gN`.

Useful checks:

```bash
systemctl is-active aab-api aab-worker aab-ollama
curl -sS http://127.0.0.1:8000/api/v1/health
curl -sS http://127.0.0.1:11435/api/ps
journalctl -u aab-worker --since "1 hour ago" | grep -E "dialogue v7|narration|handoff|plan |ready "
```

Rollback:

- Scope v7 to specific works: set `AAB_DIALOGUE_ATTRIBUTION_V7_WORK_IDS=<comma-separated work ids>`
  and restart `aab-worker`.
- Revert to legacy live attribution: set `AAB_DIALOGUE_ATTRIBUTION_ENGINE=legacy` and
  restart `aab-worker`.
- Disable the LLM attribution call path entirely: set `AAB_LLM_ATTRIBUTION=off` and
  restart `aab-worker` (cached audio keeps playing).
- Keep `aab-ollama` running only when local attribution is needed; the worker handoff
  unloads the model after each call and releases TTS before the call.

For deployment layout, services and sync details, see [deploy/README.md](../../deploy/README.md).
