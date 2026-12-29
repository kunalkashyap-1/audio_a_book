"""Core primitives: identifiers, hashing, errors, settings.

Every other package may import this one; this one imports nothing from the project.
"""

from __future__ import annotations

import contextvars
import hashlib
import os
import re
import secrets
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


# Who/where made the current request. The API middleware binds it per request so
# enqueue() can stamp jobs with the caller's address without threading it through
# every service signature; the worker sees the empty default.
_REQUEST_CONTEXT: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "aab_request_context", default=None)


def set_request_context(*, ip: str | None, user_agent: str | None):
    """Bind request client data for the current request; returns a reset token."""
    return _REQUEST_CONTEXT.set({"ip": ip, "user_agent": user_agent})


def reset_request_context(token) -> None:
    _REQUEST_CONTEXT.reset(token)


def current_request_context() -> dict:
    return _REQUEST_CONTEXT.get() or {}


def new_id(prefix: str) -> str:
    """Prefixed, sortable, opaque id: ``bk_01JB8Z0C4Q7M2X9K``."""
    ms = int(time.time() * 1000)
    stamp = ""
    for _ in range(10):
        stamp = CROCKFORD[ms & 31] + stamp
        ms >>= 5
    return f"{prefix}_{stamp}{''.join(secrets.choice(CROCKFORD) for _ in range(8))}"


def utcnow() -> datetime:
    """Naive UTC, because SQLite drops tzinfo and mixing the two causes subtle bugs."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def sha256_hex(data: str | bytes) -> str:
    if isinstance(data, str):
        data = unicodedata.normalize("NFC", data).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def normalise_text(text: str) -> str:
    # NFKC folds compatibility characters that TTS models mispronounce: ligatures
    # ("ﬁrst" → "first"), full-width letters and ellipsis characters.
    text = unicodedata.normalize("NFKC", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\u00ad", "")  # soft hyphen
    return text


_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")


def normalise_speech_text(text: str) -> str:
    """Characters a TTS model either mispronounces or cannot index at all.

    Devanagari ``॥`` and the zero-width joiners are language-correct in print but absent
    from many phonemizer alphabets; leaving them in makes a model fall back to a wrong
    pronunciation (or drop the whole word). Hindi OCR often emits candra-e where the word
    needs candrabindu, so it is folded back (loanword vowels keep their sound), and
    Devanagari digits become ASCII so they are spoken.
    """
    text = normalise_text(text)
    # A PDF line-break hyphen arrives as U+00AC ("Ma¬ jor", "plat¬ form"). The space
    # after it is part of the break, so removing both rejoins the word; left in, the
    # model rejects the character or reads it as noise.
    text = re.sub(r"\u00ac\s*", "", text)
    text = text.replace("\u200c", "").replace("\u200d", "")  # ZWNJ / ZWJ
    text = text.replace("॥", "।").replace("ऽ", "")
    # Candra e is a Marathi vowel, but Hindi OCR mostly emits it for candrabindu
    # (हॅसा → हँसा). Before an anusvara it marks a loanword vowel instead (बॅंक → बैंक).
    text = text.replace("\u0945\u0902", "\u0948\u0902")
    text = text.replace("\u0945", "\u0901")
    text = text.replace("\u0951", "").replace("\u0952", "")  # vedic stress marks
    return text.translate(_DEVANAGARI_DIGITS)


def directory_size(path: Path) -> int:
    """Total bytes of regular files under ``path`` (missing files are skipped)."""
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                continue
    return total


class AabError(Exception):
    code = "internal_error"
    status = 500
    # Whether the job that raised this may be retried. Subclasses and callers can set
    # it per instance (e.g. a transient network failure).
    retryable = False

    def __init__(self, message: str, **detail):
        super().__init__(message)
        self.message = message
        self.detail = detail
        if "retryable" in detail:
            self.retryable = bool(detail["retryable"])


class NotFound(AabError):
    code = "not_found"
    status = 404


class Forbidden(AabError):
    code = "forbidden"
    status = 404  # 404 on purpose: do not confirm existence


class Unauthorized(AabError):
    code = "unauthorized"
    status = 401


class InvalidInput(AabError):
    code = "invalid_input"
    status = 422


class RangeNotSatisfiable(AabError):
    code = "range_not_satisfiable"
    status = 416


class Conflict(AabError):
    code = "conflict"
    status = 409


class TooManyRequests(AabError):
    code = "too_many_requests"
    status = 429


class BudgetExceeded(AabError):
    """A spend budget cap was reached (Phase 6; job-level hard stop)."""

    code = "budget_exceeded"
    status = 403


class StorageFull(AabError):
    """The media directory is over its configured budget.

    Not retryable on its own: retrying would fill the disk. The operator or the
    admin panel must free space (or raise ``AAB_MEDIA_BUDGET_GB``) first.
    """

    code = "storage_full"
    status = 507


class Paused(AabError):
    """An operator kill switch is engaged: no provider calls may start.

    Raised by the worker guard immediately before a TTS/LLM call. Jobs requeue instead of
    failing, so ``cache_only`` pauses the queue without losing work.
    """

    code = "paused"
    status = 503
    retryable = True


# ---------------------------------------------------------------- settings

_RATE_LIMIT_RE = re.compile(r"^(\d+)/(\d+)$")


def _parse_rate_limit(raw: str | None, default: tuple[int, int]) -> tuple[int, int]:
    """Parse ``AAB_RATE_LIMIT_*`` values shaped ``<capacity>/<window_seconds>``."""
    match = _RATE_LIMIT_RE.fullmatch((raw or "").strip())
    if not match:
        return default
    capacity, window = int(match.group(1)), int(match.group(2))
    if window <= 0:
        return default
    return capacity, window


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _float_env(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _choice_env(name: str, default: str, choices: tuple[str, ...]) -> str:
    """Read a lower-cased enum from the environment, falling back on bad values."""
    value = os.environ.get(name, "").strip().lower()
    return value if value in choices else default


def _optional_int_env(name: str) -> int | None:
    """Read an int that has no default: unset or invalid stays ``None``."""
    raw = os.environ.get(name, "").strip()
    try:
        return int(raw)
    except ValueError:
        return None


@dataclass(frozen=True)
class Settings:
    home: Path
    database_url: str
    media_dir: Path
    models_dir: Path
    tts_provider: str = "auto"
    # A real engine failing must not silently publish the deterministic fake voice.
    # Explicit fake-only chains still work; this flag only governs fallback after a real
    # provider was attempted.
    allow_fake_fallback: bool = False      # AAB_ALLOW_FAKE_FALLBACK
    # ONNX execution device for local TTS: auto (prefer GPU when usable), gpu, cpu.
    tts_device: str = "auto"                # AAB_TTS_DEVICE
    # Diffusion steps for Supertonic 3: fewer is faster, more is higher quality.
    # ``None`` keeps the steps stored on the admin TTS route; a value here wins.
    tts_steps: int | None = None           # AAB_TTS_STEPS (2-12)
    # Kokoro ONNX execution device: auto (GPU when usable), gpu (require CUDA), cpu.
    kokoro_device: str = "auto"             # AAB_KOKORO_DEVICE
    admin_token: str = ""
    public_base_url: str = "http://localhost:8000"
    jwt_secret: str = ""
    # Optional master key for secrets stored in the database. When empty a 0600 key file is
    # generated under ``home`` and shared by every process mounting that directory.
    secrets_key: str = ""                    # AAB_SECRETS_KEY
    worker_id: str = field(default_factory=lambda: f"w_{secrets.token_hex(3)}")
    # Production hardening (Step 0): sliding-window limits for expensive endpoints.
    rate_limit_default: tuple[int, int] = (600, 60)      # every other request
    rate_limit_search: tuple[int, int] = (60, 60)        # catalogue listing
    rate_limit_upload: tuple[int, int] = (12, 60)        # POST /books
    rate_limit_generate: tuple[int, int] = (4, 60)       # render requests
    rate_limit_auth: tuple[int, int] = (10, 60)          # login/register/refresh
    worker_metrics_port: int = 9100
    # Low-memory hosts (a 4 GB Pi): unload TTS models after this many idle seconds and
    # reload on the next TTS job. 0 keeps models warm forever (the default).
    worker_idle_unload_seconds: float = 0.0   # AAB_WORKER_IDLE_UNLOAD_SECONDS
    # Low-memory hosts: exit the worker after this many idle seconds so the supervisor
    # restarts a cold process; guarantees the ONNX arena returns to the OS. 0 disables.
    worker_idle_exit_seconds: float = 0.0     # AAB_WORKER_IDLE_EXIT_SECONDS
    # Media-directory budget in GB (0 = unlimited). Ingest/render/upload refuse to start
    # new work once the directory is over it, instead of filling the disk.
    media_budget_gb: float = 0.0              # AAB_MEDIA_BUDGET_GB
    # After a chapter master is published, delete its per-segment WAVs (rows and files).
    # The master, manifest, bookmarks and progress stay; segments are a re-renderable
    # cache. Off by default; on for storage-constrained hosts.
    prune_segments_after_master: bool = False  # AAB_PRUNE_SEGMENTS_AFTER_MASTER
    # How long the per-revision text-hygiene diff logs are kept before deletion.
    text_cleanup_log_days: int = 7            # AAB_TEXT_CLEANUP_LOG_DAYS
    # Let the routed LLM review dictionary spelling proposals during ingest.
    spellcheck_llm: bool = True               # AAB_SPELLCHECK_LLM
    # Shared secret for Prometheus scrapes (API and worker). Empty leaves metrics open on
    # an instance with no other credentials; production deployments should set it.
    metrics_token: str = ""                   # AAB_METRICS_TOKEN
    # Account security: password policy + login lockout.
    min_password_length: int = 12
    login_max_attempts: int = 5
    login_lockout_seconds: float = 900.0
    # Phase 4 QC: ASR round-trip transcribes every render when faster-whisper is installed.
    qc_asr: bool = False
    # LLM-driven chapter detection + character discovery (aab_llm, replaces rule-only fallback).
    llm_provider: str = "ollama"              # AAB_LLM_PROVIDER: ollama | llama_server | auto | none
    llm_model: str = "lfm3-omni:2b"           # AAB_LLM_MODEL (text model for llama_server/OpenAI-compatible)
    llm_base_url: str = ""                    # AAB_LLM_BASE_URL (http://host:port/v1)
    llm_api_key: str = ""                     # AAB_LLM_API_KEY (optional Bearer token)
    ollama_base_url: str = "http://127.0.0.1:11434"  # AAB_OLLAMA_BASE_URL
    ollama_timeout: float = 600.0             # AAB_OLLAMA_TIMEOUT (vision OCR is slow)
    ocr_provider: str = "auto"                # AAB_OCR_PROVIDER: auto | ollama | tesseract
    ocr_dpi: int = 300                        # AAB_OCR_DPI (render resolution for OCR)
    ocr_workers: int = 0                      # AAB_OCR_WORKERS (0 = min(8, cpu_count))
    ocr_front_pages: int = 20                 # AAB_OCR_FRONT_PAGES (structure detection window)
    ocr_batch_pages: int = 16                 # AAB_OCR_BATCH_PAGES (streaming batch size)
    search_url: str = ""                      # AAB_SEARCH_URL (SearxNG JSON endpoint)
    search_limit: int = 5                     # AAB_SEARCH_LIMIT
    llm_scan_window: int = 5                  # AAB_LLM_SCAN_WINDOW (pages per LLM call)
    llm_scan_full: bool = False               # AAB_LLM_SCAN_FULL (scan to end after chapters found)
    llm_scan_max_empty: int = 2               # AAB_LLM_SCAN_MAX_EMPTY (consecutive empty windows → stop)
    llm_scan_timeout_min: float = 10.0        # AAB_LLM_SCAN_TIMEOUT_MIN (per-book wall clock)
    character_search_limit: int = 10          # AAB_CHARACTER_SEARCH_LIMIT (pages for character prompts)
    # Final cast verification: one strict LLM call decides which heuristic candidates are
    # real characters and supplies voice persona hints. auto skips it with no provider,
    # required fails ingest instead, off keeps the legacy heuristic cast.
    llm_verify_cast: str = "auto"             # AAB_LLM_VERIFY_CAST: auto | required | off
    # Printed chapter names completed/cleaned by the `chapters` route after parsing.
    # auto = one compact call per text-layer book when a route exists; off = parser titles.
    llm_chapter_titles: str = "auto"          # AAB_LLM_CHAPTER_TITLES: auto | off
    # Outline-guided chapter planning for suspicious splits (a Contents page, one giant
    # chapter, fallback chunks). auto = one bounded LLM call when needed; off = rules only.
    llm_structure: str = "auto"               # AAB_LLM_STRUCTURE: auto | off
    cast_verify_limit: int = 24               # AAB_CAST_VERIFY_LIMIT
    cast_context_snippets: int = 2            # AAB_CAST_CONTEXT_SNIPPETS
    persona_voices: bool = True               # AAB_PERSONA_VOICES (disable → rotation)
    # Chapter-level speaker attribution: one bounded pass over dialogue + narration at
    # render time. auto uses the LLM when a route is available and falls back to the
    # deterministic rules; required fails the render; off keeps rules only.
    llm_attribution: str = "auto"             # AAB_LLM_ATTRIBUTION: auto | required | off
    # Chapter-level narrative voice: who reads the non-dialogue prose. In a first-person
    # chapter that is the POV character, not the base narrator. auto applies the decision;
    # shadow computes and logs it without writing (for review); required fails the render;
    # off keeps the base voice.
    llm_pov_attribution: str = "auto"         # AAB_LLM_POV_ATTRIBUTION: auto | shadow | required | off
    # Dialogue attribution engine: legacy (default, unchanged), v7-shadow (compute/store
    # v7 proposals while keeping the legacy live result) or v7 (apply only dialogue rows).
    dialogue_attribution_engine: str = "legacy"  # AAB_DIALOGUE_ATTRIBUTION_ENGINE
    # Optional comma-separated work-id allowlist for v7. Empty enables every work; works
    # not listed always use legacy attribution.
    dialogue_attribution_v7_work_ids: str = ""   # AAB_DIALOGUE_ATTRIBUTION_V7_WORK_IDS
    # Pi-fit v7 request/prompt options (see V7_PI_FIT_REPORT).
    dialogue_v7_batch: int = 12               # AAB_DIALOGUE_V7_BATCH
    dialogue_v7_margin: int = 220             # AAB_DIALOGUE_V7_MARGIN
    dialogue_v7_max_span: int = 4000          # AAB_DIALOGUE_V7_MAX_SPAN
    dialogue_v7_num_ctx: int = 2048           # AAB_DIALOGUE_V7_NUM_CTX
    dialogue_v7_num_thread: int = 4           # AAB_DIALOGUE_V7_NUM_THREAD
    dialogue_v7_think: bool = False           # AAB_DIALOGUE_V7_THINK
    dialogue_v7_temperature: float = 0.0      # AAB_DIALOGUE_V7_TEMPERATURE
    dialogue_v7_seed: int = 42                # AAB_DIALOGUE_V7_SEED
    dialogue_v7_format: str = "schema"        # AAB_DIALOGUE_V7_FORMAT: schema | json | prompt
    dialogue_v7_max_calls: int = 40           # AAB_DIALOGUE_V7_MAX_CALLS
    # Release cached TTS models around local-Ollama narration/v7 calls and verify memory
    # before reloading them (only for the AAB service; normal Ollama use is untouched).
    llm_memory_handoff: bool = True           # AAB_LLM_MEMORY_HANDOFF
    llm_handoff_min_available_mb: int = 400   # AAB_LLM_HANDOFF_MIN_AVAILABLE_MB
    llm_handoff_max_worker_rss_mb: int = 1024  # AAB_LLM_HANDOFF_MAX_WORKER_RSS_MB
    llm_handoff_unload_timeout: float = 120.0  # AAB_LLM_HANDOFF_UNLOAD_TIMEOUT
    # Last-resort input budget when a provider declares no context window and the model
    # registry has no hint. Kept conservative so an unknown local model is not overfilled.
    attribution_context_tokens: int = 4096    # AAB_ATTRIBUTION_CONTEXT_TOKENS
    attribution_max_windows: int = 40         # AAB_ATTRIBUTION_MAX_WINDOWS
    # Normal users may point narration at their own provider. URLs are checked against
    # private-network ranges by default; a self-hoster whose models live on the LAN can
    # opt out explicitly.
    llm_allow_private_urls: bool = False      # AAB_LLM_ALLOW_PRIVATE_URLS

    @classmethod
    def load(cls) -> "Settings":
        home = Path(os.environ.get("AAB_HOME", Path.cwd() / "var")).resolve()
        home.mkdir(parents=True, exist_ok=True)
        media = Path(os.environ.get("AAB_MEDIA_DIR", home / "media")).resolve()
        media.mkdir(parents=True, exist_ok=True)
        models = Path(os.environ.get("AAB_MODELS_DIR", home / "models")).resolve()
        db = os.environ.get("AAB_DATABASE_URL", f"sqlite:///{home / 'aab.db'}")
        return cls(
            home=home,
            database_url=db,
            media_dir=media,
            models_dir=models,
            tts_provider=os.environ.get("AAB_TTS_PROVIDER", "auto"),
            allow_fake_fallback=os.environ.get(
                "AAB_ALLOW_FAKE_FALLBACK", "").lower() in {"1", "true", "yes", "on"},
            # AAB_TTS_DEVICE is the generic name; AAB_KOKORO_DEVICE remains an alias.
            tts_device=_choice_env("AAB_TTS_DEVICE",
                                   _choice_env("AAB_KOKORO_DEVICE", "auto",
                                               ("auto", "gpu", "cpu")),
                                   ("auto", "gpu", "cpu")),
            kokoro_device=_choice_env("AAB_KOKORO_DEVICE", "auto",
                                      ("auto", "gpu", "cpu")),
            tts_steps=_optional_int_env("AAB_TTS_STEPS"),
            admin_token=os.environ.get("AAB_ADMIN_TOKEN", ""),
            public_base_url=os.environ.get("AAB_PUBLIC_BASE_URL", "http://localhost:8000"),
            jwt_secret=os.environ.get("AAB_JWT_SECRET", ""),
            secrets_key=os.environ.get("AAB_SECRETS_KEY", ""),
            rate_limit_default=_parse_rate_limit(
                os.environ.get("AAB_RATE_LIMIT_DEFAULT"), (600, 60)),
            rate_limit_search=_parse_rate_limit(
                os.environ.get("AAB_RATE_LIMIT_SEARCH"), (60, 60)),
            rate_limit_upload=_parse_rate_limit(
                os.environ.get("AAB_RATE_LIMIT_UPLOAD"), (12, 60)),
            rate_limit_generate=_parse_rate_limit(
                os.environ.get("AAB_RATE_LIMIT_GENERATE"), (4, 60)),
            rate_limit_auth=_parse_rate_limit(
                os.environ.get("AAB_RATE_LIMIT_AUTH"), (10, 60)),
            worker_metrics_port=_int_env("AAB_WORKER_METRICS_PORT", 9100),
            worker_idle_unload_seconds=_float_env("AAB_WORKER_IDLE_UNLOAD_SECONDS", 0.0),
            worker_idle_exit_seconds=_float_env("AAB_WORKER_IDLE_EXIT_SECONDS", 0.0),
            media_budget_gb=_float_env("AAB_MEDIA_BUDGET_GB", 0.0),
            prune_segments_after_master=os.environ.get(
                "AAB_PRUNE_SEGMENTS_AFTER_MASTER", "").lower() in {"1", "true", "yes", "on"},
            text_cleanup_log_days=_int_env("AAB_TEXT_CLEANUP_LOG_DAYS", 7),
            spellcheck_llm=os.environ.get("AAB_SPELLCHECK_LLM", "1").lower()
                in {"1", "true", "yes", "on"},
            metrics_token=os.environ.get("AAB_METRICS_TOKEN", ""),
            min_password_length=_int_env("AAB_MIN_PASSWORD_LENGTH", 12),
            login_max_attempts=_int_env("AAB_LOGIN_MAX_ATTEMPTS", 5),
            login_lockout_seconds=_float_env("AAB_LOGIN_LOCKOUT_SECONDS", 900.0),
            qc_asr=os.environ.get("AAB_QC_ASR", "").lower() in {"1", "true", "yes"},
            llm_provider=os.environ.get("AAB_LLM_PROVIDER", "ollama"),
            llm_model=os.environ.get("AAB_LLM_MODEL", "lfm3-omni:2b"),
            llm_base_url=os.environ.get("AAB_LLM_BASE_URL", ""),
            llm_api_key=os.environ.get("AAB_LLM_API_KEY", ""),
            ollama_base_url=os.environ.get("AAB_OLLAMA_BASE_URL", "http://127.0.0.1:11434"),
            ollama_timeout=_float_env("AAB_OLLAMA_TIMEOUT", 600.0),
            ocr_provider=os.environ.get("AAB_OCR_PROVIDER", "auto"),
            ocr_dpi=_int_env("AAB_OCR_DPI", 300),
            ocr_workers=_int_env("AAB_OCR_WORKERS", 0),
            ocr_front_pages=_int_env("AAB_OCR_FRONT_PAGES", 20),
            ocr_batch_pages=_int_env("AAB_OCR_BATCH_PAGES", 16),
            search_url=os.environ.get("AAB_SEARCH_URL", ""),
            search_limit=_int_env("AAB_SEARCH_LIMIT", 5),
            llm_scan_window=_int_env("AAB_LLM_SCAN_WINDOW", 5),
            llm_scan_full=os.environ.get("AAB_LLM_SCAN_FULL", "").lower() in {"1", "true", "yes"},
            llm_scan_max_empty=_int_env("AAB_LLM_SCAN_MAX_EMPTY", 2),
            llm_scan_timeout_min=_float_env("AAB_LLM_SCAN_TIMEOUT_MIN", 10.0),
            character_search_limit=_int_env("AAB_CHARACTER_SEARCH_LIMIT", 10),
            llm_verify_cast=_choice_env("AAB_LLM_VERIFY_CAST", "auto",
                                        ("auto", "required", "off")),
            llm_chapter_titles=_choice_env("AAB_LLM_CHAPTER_TITLES", "auto",
                                           ("auto", "off")),
            llm_structure=_choice_env("AAB_LLM_STRUCTURE", "auto", ("auto", "off")),
            cast_verify_limit=_int_env("AAB_CAST_VERIFY_LIMIT", 24),
            cast_context_snippets=_int_env("AAB_CAST_CONTEXT_SNIPPETS", 2),
            persona_voices=os.environ.get("AAB_PERSONA_VOICES", "on").lower()
            not in {"0", "false", "no", "off"},
            llm_attribution=_choice_env("AAB_LLM_ATTRIBUTION", "auto",
                                        ("auto", "required", "off")),
            llm_pov_attribution=_choice_env("AAB_LLM_POV_ATTRIBUTION", "auto",
                                            ("auto", "shadow", "required", "off")),
            dialogue_attribution_engine=_choice_env(
                "AAB_DIALOGUE_ATTRIBUTION_ENGINE", "legacy",
                ("legacy", "v7-shadow", "v7")),
            dialogue_attribution_v7_work_ids=os.environ.get(
                "AAB_DIALOGUE_ATTRIBUTION_V7_WORK_IDS", ""),
            dialogue_v7_batch=_int_env("AAB_DIALOGUE_V7_BATCH", 12),
            dialogue_v7_margin=_int_env("AAB_DIALOGUE_V7_MARGIN", 220),
            dialogue_v7_max_span=_int_env("AAB_DIALOGUE_V7_MAX_SPAN", 4000),
            dialogue_v7_num_ctx=_int_env("AAB_DIALOGUE_V7_NUM_CTX", 2048),
            dialogue_v7_num_thread=_int_env("AAB_DIALOGUE_V7_NUM_THREAD", 4),
            dialogue_v7_think=os.environ.get(
                "AAB_DIALOGUE_V7_THINK", "").lower() in {"1", "true", "yes", "on"},
            dialogue_v7_temperature=_float_env("AAB_DIALOGUE_V7_TEMPERATURE", 0.0),
            dialogue_v7_seed=_int_env("AAB_DIALOGUE_V7_SEED", 42),
            dialogue_v7_format=_choice_env(
                "AAB_DIALOGUE_V7_FORMAT", "schema", ("schema", "json", "prompt")),
            dialogue_v7_max_calls=_int_env("AAB_DIALOGUE_V7_MAX_CALLS", 40),
            llm_memory_handoff=os.environ.get(
                "AAB_LLM_MEMORY_HANDOFF", "1").lower() not in {"0", "false", "no", "off"},
            llm_handoff_min_available_mb=_int_env(
                "AAB_LLM_HANDOFF_MIN_AVAILABLE_MB", 400),
            llm_handoff_max_worker_rss_mb=_int_env(
                "AAB_LLM_HANDOFF_MAX_WORKER_RSS_MB", 1024),
            llm_handoff_unload_timeout=_float_env(
                "AAB_LLM_HANDOFF_UNLOAD_TIMEOUT", 120.0),
            attribution_context_tokens=_int_env("AAB_ATTRIBUTION_CONTEXT_TOKENS", 4096),
            attribution_max_windows=_int_env("AAB_ATTRIBUTION_MAX_WINDOWS", 40),
            llm_allow_private_urls=os.environ.get(
                "AAB_LLM_ALLOW_PRIVATE_URLS", "").lower() in {"1", "true", "yes", "on"},
        )

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")


def ensure_media_bytes(settings: Settings, incoming: int = 0) -> None:
    """Raise StorageFull when the media directory is over its configured budget.

    Checked before new work is accepted (upload, import, ingest, render) so a full
    disk fails the request with a clear ``storage_full`` error instead of running out
    of space halfway through a render. ``incoming`` reserves room for a file about to
    be written. A budget of 0 disables the check.
    """
    budget = settings.media_budget_gb
    if budget <= 0:
        return
    limit = int(budget * 1024 ** 3)
    used = directory_size(settings.media_dir) + max(0, incoming)
    if used >= limit:
        raise StorageFull(
            f"media storage is full: {used / 1024 ** 3:.1f} GB used of "
            f"{budget:g} GB (AAB_MEDIA_BUDGET_GB). "
            "Delete old books or raise the budget.")
