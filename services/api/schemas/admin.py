"""Pydantic IO models for the admin plane. Every admin route has a typed response."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class AdminJob(BaseModel):
    id: str
    kind: str
    state: str
    target_type: str
    target_id: str
    priority: int
    attempts: int
    max_attempts: int
    progress: int
    total: int
    error: dict | None
    lease_owner: str | None
    # Timeline counts (e.g. provider_fallback) for the list badge.
    event_counts: dict[str, int] = Field(default_factory=dict)
    # Identifiable requester data: the account, its address and client.
    requested_by: str | None = None
    request_ip: str | None = None
    request_user_agent: str | None = None
    created_at: datetime
    updated_at: datetime


class AdminJobPage(BaseModel):
    items: list[AdminJob]
    total: int
    limit: int
    offset: int


class JobEvent(BaseModel):
    event: str
    detail: dict | None
    created_at: datetime


class AdminJobDetail(BaseModel):
    job: AdminJob
    events: list[JobEvent]


class JobAction(BaseModel):
    """Optional reason recorded in the audit trail for a retry/cancel."""

    reason: str | None = Field(default=None, max_length=500)


class AdminWork(BaseModel):
    id: str
    title: str
    author: str | None
    language: str
    rights_basis: str
    shareable: bool
    owner_id: str | None
    owner_email: str | None = None
    status: str
    chapters: int
    created_at: datetime
    # Voice-casting state: which engine the book's profiles are assigned for, and how
    # many profiles exist. A book cast for another engine needs an explicit recast.
    voice_model_family: str | None = None
    voice_count: int = 0
    series_id: str | None = None
    series_title: str | None = None
    series_position: int | None = None


class AdminWorkPage(BaseModel):
    items: list[AdminWork]
    total: int


class AdminSeries(BaseModel):
    id: str
    title: str
    author: str | None
    works: int = 0
    characters: int = 0


class AdminSeriesPage(BaseModel):
    items: list[AdminSeries]


class AdminSeriesWork(BaseModel):
    id: str
    title: str
    author: str | None
    position: int | None = None


class AdminSeriesCharacter(BaseModel):
    id: str
    canonical_name: str
    aliases: list[str] = Field(default_factory=list)
    preset_id: str | None = None
    model_family: str | None = None
    locked: bool = False


class AdminSeriesDetail(BaseModel):
    series: AdminSeries
    works: list[AdminSeriesWork]
    characters: list[AdminSeriesCharacter]


class AdminWorkSeriesSet(BaseModel):
    """Link a work to a series (create it by title if needed), or pass no title to unlink."""

    title: str | None = Field(default=None, max_length=300)
    author: str | None = Field(default=None, max_length=300)
    position: int | None = Field(default=None, ge=0, le=10_000)
    reason: str | None = Field(default=None, max_length=500)


class AdminSeriesMerge(BaseModel):
    into: str
    reason: str | None = Field(default=None, max_length=500)


class AdminAction(BaseModel):
    """One audit-trail row (Phase 6 audit browsing)."""

    id: str
    actor: str
    action: str
    target_type: str
    target_id: str
    before: Any
    after: Any
    reason: str | None
    created_at: datetime


class AdminAuditPage(BaseModel):
    items: list[AdminAction]
    total: int


class AdminBudget(BaseModel):
    id: str
    scope: str
    entity_id: str
    limit_ms: int
    used_ms: int = 0
    created_at: datetime
    updated_at: datetime


class AdminBudgetPage(BaseModel):
    items: list[AdminBudget]


class AdminBudgetSet(BaseModel):
    scope: str
    entity_id: str
    limit_ms: int = Field(ge=0)


KillSwitchMode = Literal["normal", "cache_only", "hard_stop"]


class KillSwitch(BaseModel):
    mode: KillSwitchMode
    updated_at: datetime | None = None


class KillSwitchSet(BaseModel):
    mode: KillSwitchMode
    reason: str | None = Field(default=None, max_length=500)


class WorkUpdate(BaseModel):
    """The only work fields an operator may change. Content bytes are never editable."""

    shareable: bool | None = None
    status: str | None = Field(default=None, max_length=20)
    reason: str | None = Field(default=None, max_length=500)


class WorkDeletePayload(BaseModel):
    """Optional body for a permanent delete: why, and nothing else."""

    reason: str | None = Field(default=None, max_length=500)


class AdminWorkDeletion(BaseModel):
    """Result of a permanent delete: the book is gone, files included."""

    work_id: str
    title: str
    deleted: bool
    files_removed: int = 0


class FeatureFlag(BaseModel):
    key: str
    value: Any
    updated_at: datetime


class FlagValue(BaseModel):
    value: Any
    reason: str | None = Field(default=None, max_length=500)


class ProviderInfo(BaseModel):
    id: str
    model_id: str
    model_version: str
    active: bool
    capabilities: dict
    presets: int
    note: str | None = None


class AdminOverview(BaseModel):
    queue: dict[str, int]
    jobs_by_state: dict[str, int]
    works_by_status: dict[str, int]
    users: int
    provider: ProviderInfo
    recent_actions: list[AdminAction]


# ---------------------------------------------------------------- catalogue


class AdminConnector(BaseModel):
    id: str
    name: str
    adapter_id: str
    enabled: bool
    health_status: str | None
    last_run_at: str | None


class AdminCataloguePage(BaseModel):
    connectors: list[AdminConnector]


class CatalogueImportPayload(BaseModel):
    adapter_id: str = Field(min_length=1, max_length=80)
    identifier: str = Field(min_length=1, max_length=300)


class AdminJobId(BaseModel):
    job_id: str
    created: bool


class AdminDuplicate(BaseModel):
    id: str
    revision_id: str
    candidate_id: str
    similarity: float


class AdminDuplicatePage(BaseModel):
    duplicates: list[AdminDuplicate]


class ConnectorEnabledPayload(BaseModel):
    enabled: bool
    reason: str = Field(min_length=1, max_length=500)


class ConnectorStatus(BaseModel):
    adapter_id: str
    enabled: bool


class ChapterRetitle(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    reason: str = Field(min_length=1, max_length=500)


class ChapterRetitleResult(BaseModel):
    chapter_id: str
    title: str
    confidence: float


class ChapterNarrationSet(BaseModel):
    """Set or clear the chapter's narrative voice.

    ``character_id`` wins over the model for this chapter. Omit it (or send null) to clear
    the override and let automatic POV resolution take over again.
    """

    character_id: str | None = Field(default=None, max_length=40)
    reason: str = Field(min_length=1, max_length=500)


class ChapterNarrationResult(BaseModel):
    chapter_id: str
    override_character_id: str | None = None
    override_character_name: str | None = None
    cleared: bool = False


class AdminCharacter(BaseModel):
    id: str
    work_id: str
    name: str
    role: str | None
    aliases: list[str]
    evidence: list[str]
    confidence: float
    status: str


class AdminCharactersPage(BaseModel):
    characters: list[AdminCharacter]


class CreateCharacterPayload(BaseModel):
    work_id: str = Field(min_length=1, max_length=40)
    name: str = Field(min_length=1, max_length=200)
    role: str | None = Field(default=None, max_length=60)
    description: str | None = Field(default=None, max_length=500)
    reason: str = Field(min_length=1, max_length=500)


class DialogueCorrectionPayload(BaseModel):
    segment_text_hash: str = Field(min_length=64, max_length=64)
    speaker_name: str = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=1, max_length=500)


class AdminDialogueCorrection(BaseModel):
    id: str
    work_id: str
    segment_text_hash: str
    speaker_name: str
    reason: str | None
    created_at: datetime


class AdminDialogueCorrectionPage(BaseModel):
    corrections: list[AdminDialogueCorrection]


# ---------------------------------------------------------------- LLM providers / routes

class LLMProviderInfo(BaseModel):
    id: str
    name: str
    kind: str
    base_url: str
    default_model: str
    has_key: bool
    key_hint: str | None = None
    capabilities: dict
    timeout_s: float
    max_tokens: int
    # Null means: ask the provider, then the model registry, then the env fallback.
    context_window: int | None = None
    enabled: bool
    updated_at: datetime


class LLMProviderCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    kind: Literal["ollama", "openai_compatible"] = "openai_compatible"
    base_url: str = Field(min_length=1, max_length=500)
    default_model: str = Field(min_length=1, max_length=200)
    # Write-only: never echoed back. Omit or leave empty for a keyless endpoint.
    api_key: str | None = Field(default=None, max_length=1000)
    capabilities: dict = Field(default_factory=dict)
    timeout_s: float = Field(default=90.0, ge=1, le=3600)
    max_tokens: int = Field(default=1200, ge=64, le=32768)
    context_window: int | None = Field(default=None, ge=512, le=4_000_000)
    enabled: bool = True


class LLMProviderUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    kind: Literal["ollama", "openai_compatible"] | None = None
    base_url: str | None = Field(default=None, min_length=1, max_length=500)
    default_model: str | None = Field(default=None, min_length=1, max_length=200)
    # Omit to keep the stored key; send an empty string with clear_key=true to remove it.
    api_key: str | None = Field(default=None, max_length=1000)
    clear_key: bool = False
    capabilities: dict | None = None
    timeout_s: float | None = Field(default=None, ge=1, le=3600)
    max_tokens: int | None = Field(default=None, ge=64, le=32768)
    context_window: int | None = Field(default=None, ge=512, le=4_000_000)
    enabled: bool | None = None


class LLMRouteInfo(BaseModel):
    task: str
    provider_id: str
    provider_name: str
    model: str | None = None
    fallback_provider_id: str | None = None
    fallback_provider_name: str | None = None
    updated_at: datetime


class LLMRouteSet(BaseModel):
    provider_id: str = Field(min_length=1, max_length=40)
    model: str | None = Field(default=None, max_length=200)
    fallback_provider_id: str | None = Field(default=None, max_length=40)


class LLMConfigPage(BaseModel):
    providers: list[LLMProviderInfo]
    routes: list[LLMRouteInfo]
    tasks: list[str]
    # Whether accounts without a private provider may use the admin-managed routes.
    shared_access: bool = True
    # Account-owned providers, for operator oversight. Keys are never included.
    user_configs: list["AdminUserLLMConfig"] = Field(default_factory=list)


class AdminUserLLMConfig(BaseModel):
    user_id: str
    email: str
    role: str
    kind: str
    base_url: str
    model: str
    has_key: bool
    key_hint: str | None = None
    timeout_s: float
    max_tokens: int
    context_window: int | None = None
    enabled: bool = True
    updated_at: datetime


class LLMSharedAccessSet(BaseModel):
    enabled: bool
    reason: str | None = Field(default=None, max_length=500)


class LLMSharedAccessInfo(BaseModel):
    key: str
    enabled: bool
    updated_at: datetime


class LLMProbeResult(BaseModel):
    ok: bool
    error: str | None = None
    latency_ms: int | None = None
    served_model: str | None = None
    routed_via: str | None = None
    # Redacted reasoning-off discovery report: knob names and token counts only.
    reasoning: dict | None = None


# ---------------------------------------------------------------- shared-model quotas

class SharedModelQuotaInfo(BaseModel):
    books_per_week: int
    chapters_per_day: int


class AdminUserQuota(BaseModel):
    user_id: str
    email: str
    role: str
    own_provider: bool
    books_used: int
    book_resets_at: datetime | None = None
    chapters_used: int
    chapter_resets_at: datetime | None = None


class SharedModelQuotaPage(BaseModel):
    limits: SharedModelQuotaInfo
    items: list[AdminUserQuota]


class SharedModelQuotaSet(BaseModel):
    books_per_week: int = Field(ge=1, le=100)
    chapters_per_day: int = Field(ge=1, le=1000)
    reason: str | None = Field(default=None, max_length=500)


# ---------------------------------------------------------------- TTS providers

class TTSProviderInfo(BaseModel):
    id: str
    name: str
    kind: str
    model_dir: str | None = None
    # NULL -> inherit; prefer GPU when usable.
    device: str | None = None
    total_steps: int
    enabled: bool
    updated_at: datetime
    # render-key model id for this engine; None for "auto" (no single model)
    model_id: str | None = None


class TTSProviderCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    kind: Literal["kokoro", "supertonic3", "fake", "auto"] = "kokoro"
    model_dir: str | None = Field(default=None, max_length=1000)
    device: Literal["auto", "cpu", "gpu"] | None = None
    total_steps: int = Field(default=8, ge=2, le=12)
    enabled: bool = True


class TTSProviderUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    kind: Literal["kokoro", "supertonic3", "fake", "auto"] | None = None
    model_dir: str | None = Field(default=None, max_length=1000)
    device: Literal["auto", "cpu", "gpu"] | None = None
    total_steps: int | None = Field(default=None, ge=2, le=12)
    enabled: bool | None = None


class VoiceRecastPayload(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


class VoiceAssignment(BaseModel):
    character_id: str | None
    name: str | None
    previous_preset_id: str | None = None
    preset_id: str | None
    model_family: str | None
    revision: int
    locked: bool


class VoiceRecastResult(BaseModel):
    work_id: str
    engine: str
    model_family: str
    preset_count: int
    profiles: int
    changed: int
    voices: list[VoiceAssignment]
    needs_rerender: bool
    warning: str


class TTSRouteInfo(BaseModel):
    task: str
    provider_id: str
    provider_name: str
    fallback_provider_id: str | None = None
    fallback_provider_name: str | None = None
    updated_at: datetime


class TTSRouteSet(BaseModel):
    provider_id: str = Field(min_length=1, max_length=40)
    fallback_provider_id: str | None = Field(default=None, max_length=40)


class TTSConfigPage(BaseModel):
    providers: list[TTSProviderInfo]
    routes: list[TTSRouteInfo]
    tasks: list[str]
    kinds: list[str]
    devices: list[str]
    # informational: is a GPU execution provider / hardware present on this host?
    gpu_available: bool
    gpu_hardware: bool
    default_device: str


class LLMModelsPage(BaseModel):
    models: list[str]


class HostMemory(BaseModel):
    total_bytes: int
    available_bytes: int
    used_bytes: int
    swap_total_bytes: int
    swap_used_bytes: int


class StorageStatus(BaseModel):
    """Media-directory usage against the optional budget, plus the filesystem."""

    media_bytes: int
    budget_bytes: int | None = None
    disk_total_bytes: int | None = None
    disk_free_bytes: int | None = None


class ServiceStatus(BaseModel):
    name: str
    active: bool | None = None


class WorkerStatus(BaseModel):
    online: bool
    state: str | None = None          # cold | warm | rendering | unknown
    model_loaded: bool | None = None
    rss_bytes: int | None = None


class SystemStatus(BaseModel):
    uptime_seconds: float | None = None
    load_average: list[float] | None = None
    cpu_count: int | None = None
    memory: HostMemory | None = None
    storage: StorageStatus
    temperature_c: float | None = None
    throttled: str | None = None
    api_rss_bytes: int | None = None
    services: list[ServiceStatus] = []
    worker: WorkerStatus
    queue: dict[str, int] = {}
