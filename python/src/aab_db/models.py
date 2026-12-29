"""Database schema — SQLAlchemy Core, portable between SQLite and PostgreSQL.

The MVP ships one schema namespace. PostgreSQL schema-level tenancy separation
(shared/private/ops) is a defence-in-depth measure that returns when the backend moves to
Postgres; until then tenancy is enforced in the repository layer and tested there.
"""

from __future__ import annotations

import sqlalchemy as sa

metadata = sa.MetaData()

users = sa.Table(
    "users", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("email", sa.String(320), nullable=False, unique=True),
    sa.Column("password_hash", sa.String(200), nullable=False),
    sa.Column("role", sa.String(20), nullable=False, server_default="user"),
    # Optional name the person chose to be called by. Deliberately the only profile
    # field: no avatars, phone numbers or preference blobs.
    sa.Column("display_name", sa.String(120)),
    sa.Column("created_at", sa.DateTime, nullable=False),
    # Set once when the account has seen the introductory guide. NULL means "not yet";
    # the guide is per account, not per browser or device.
    sa.Column("onboarded_at", sa.DateTime),
)

series = sa.Table(
    "series", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("title", sa.String(300), nullable=False),
    sa.Column("author", sa.String(300)),
    sa.Column("created_at", sa.DateTime, nullable=False),
    sa.UniqueConstraint("title", "author", name="uq_series_title_author"),
)

# A series character owns the voice across every book in the series. The first book that
# introduces the character binds the preset; later books reuse that binding instead of
# re-picking from the bank, so "Darcy" sounds identical in books one through three.
series_characters = sa.Table(
    "series_characters", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("series_id", sa.String(40), sa.ForeignKey("series.id"), nullable=False),
    sa.Column("canonical_name", sa.String(200), nullable=False),
    sa.Column("aliases", sa.JSON),
    sa.Column("preset_id", sa.String(80)),
    sa.Column("model_family", sa.String(80)),
    sa.Column("params", sa.JSON, nullable=False, server_default="{}"),
    sa.Column("persona", sa.JSON, nullable=False, server_default="{}"),
    sa.Column("locked", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("created_at", sa.DateTime, nullable=False),
    sa.UniqueConstraint("series_id", "canonical_name", name="uq_series_character_name"),
)

works = sa.Table(
    "works", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("title", sa.String(500), nullable=False),
    sa.Column("author", sa.String(300)),
    sa.Column("language", sa.String(12), nullable=False, server_default="en"),
    sa.Column("rights_basis", sa.String(40), nullable=False, server_default="public_domain_us"),
    sa.Column("shareable", sa.Boolean, nullable=False, server_default=sa.true()),
    sa.Column("owner_id", sa.String(40)),
    sa.Column("status", sa.String(20), nullable=False, server_default="new"),
    sa.Column("description", sa.Text),
    sa.Column("cover_url", sa.String(500)),
    sa.Column("series_id", sa.String(40), sa.ForeignKey("series.id")),
    sa.Column("series_position", sa.Integer),
    sa.Column("created_at", sa.DateTime, nullable=False),
)

editions = sa.Table(
    "editions", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("work_id", sa.String(40), sa.ForeignKey("works.id"), nullable=False),
    sa.Column("source", sa.String(40), nullable=False, server_default="upload"),
    sa.Column("external_id", sa.String(120)),
    sa.Column("language", sa.String(12), nullable=False, server_default="en"),
    sa.Column("rights_basis", sa.String(40), nullable=False, server_default="unknown"),
    sa.Column("territories", sa.JSON),
)

revisions = sa.Table(
    "revisions", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("work_id", sa.String(40), sa.ForeignKey("works.id"), nullable=False),
    sa.Column("edition_id", sa.String(40), sa.ForeignKey("editions.id")),
    sa.Column("source_path", sa.String(500), nullable=False),
    sa.Column("text_sha256", sa.String(64)),
    sa.Column("minhash_sig", sa.JSON),
    sa.Column("parser_version", sa.String(40), nullable=False, server_default="ingest-0.1"),
    sa.Column("language", sa.String(12), nullable=False, server_default="en"),
    sa.Column("word_count", sa.Integer, nullable=False, server_default="0"),
    sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
    sa.Column("error", sa.Text),
    sa.Column("created_at", sa.DateTime, nullable=False),
)

chapters = sa.Table(
    "chapters", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("revision_id", sa.String(40), sa.ForeignKey("revisions.id"), nullable=False),
    sa.Column("ordinal", sa.Integer, nullable=False),
    sa.Column("title", sa.String(300)),
    sa.Column("char_start", sa.Integer, nullable=False, server_default="0"),
    sa.Column("char_end", sa.Integer, nullable=False, server_default="0"),
    sa.Column("word_count", sa.Integer, nullable=False, server_default="0"),
    sa.Column("confidence", sa.Float, nullable=False, server_default="0.5"),
    # Document-derived structure hints. ``pov_label`` groups chapters that share a POV
    # marker ("The Hunter", "Addie"); ``structure_source`` records how it was found.
    sa.Column("pov_label", sa.String(200)),
    sa.Column("part", sa.String(200)),
    sa.Column("structure_source", sa.String(40)),
    sa.UniqueConstraint("revision_id", "ordinal", name="uq_chapter_ordinal"),
)

blocks = sa.Table(
    "blocks", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("chapter_id", sa.String(40), sa.ForeignKey("chapters.id"), nullable=False),
    sa.Column("ordinal", sa.Integer, nullable=False),
    sa.Column("kind", sa.String(20), nullable=False),
    sa.Column("text", sa.Text, nullable=False),
    sa.Column("text_hash", sa.String(64), nullable=False),
    sa.UniqueConstraint("chapter_id", "ordinal", name="uq_block_ordinal"),
)

characters = sa.Table(
    "characters", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("work_id", sa.String(40), sa.ForeignKey("works.id"), nullable=False),
    sa.Column("canonical_name", sa.String(200), nullable=False),
    sa.Column("role", sa.String(60)),
    sa.Column("description", sa.Text),
    sa.Column("confidence", sa.Float, nullable=False, server_default="0"),
    sa.Column("status", sa.String(20), nullable=False, server_default="auto"),
    sa.Column("aliases", sa.JSON),
    sa.Column("evidence", sa.JSON),
    # Links this book-local row to the series-wide identity that owns the voice.
    sa.Column("series_character_id", sa.String(40),
              sa.ForeignKey("series_characters.id")),
    # Verified voice-casting metadata, snapshotted into voice_profiles.persona at render.
    sa.Column("persona", sa.JSON, nullable=False, server_default="{}"),
    sa.UniqueConstraint("work_id", "canonical_name", name="uq_character_name"),
)

voice_profiles = sa.Table(
    "voice_profiles", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("scope", sa.String(10), nullable=False, server_default="system"),
    sa.Column("owner_id", sa.String(40)),
    sa.Column("character_id", sa.String(40), sa.ForeignKey("characters.id")),
    sa.Column("work_id", sa.String(40), sa.ForeignKey("works.id")),
    sa.Column("revision", sa.Integer, nullable=False, server_default="1"),
    sa.Column("source_type", sa.String(20), nullable=False, server_default="preset"),
    sa.Column("reference_path", sa.String(500)),
    sa.Column("preset_id", sa.String(80)),
    sa.Column("model_family", sa.String(80), nullable=False),
    sa.Column("params", sa.JSON, nullable=False, server_default="{}"),
    sa.Column("persona", sa.JSON, nullable=False, server_default="{}"),
    sa.Column("locked", sa.Boolean, nullable=False, server_default=sa.false()),
)

narration_segments = sa.Table(
    "narration_segments", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("revision_id", sa.String(40), sa.ForeignKey("revisions.id"), nullable=False),
    sa.Column("chapter_id", sa.String(40), sa.ForeignKey("chapters.id"), nullable=False),
    sa.Column("ordinal", sa.Integer, nullable=False),
    sa.Column("kind", sa.String(20), nullable=False),
    sa.Column("text", sa.Text, nullable=False),
    sa.Column("text_hash", sa.String(64), nullable=False),
    sa.Column("phon_hash", sa.String(64), nullable=False),
    sa.Column("language", sa.String(12), nullable=False, server_default="en"),
    sa.Column("speaker_kind", sa.String(20), nullable=False),
    sa.Column("character_id", sa.String(40), sa.ForeignKey("characters.id")),
    sa.Column("char_count", sa.Integer, nullable=False, server_default="0"),
    sa.Column("gap_after_ms", sa.Integer, nullable=False, server_default="120"),
    sa.Column("attribution_state", sa.String(20), nullable=True),
    # Where the current speaker came from: manual correction, the LLM chapter pass, the
    # deterministic ingest rules, or nothing. Lets a re-run override guesses without
    # touching operator corrections.
    sa.Column("attribution_source", sa.String(20), nullable=True),
    # Stable grouping metadata for dialogue reconstruction: every chunk split from one
    # source unit shares ``source_unit_ordinal`` and ``paragraph_ordinal``. The
    # deterministic ingest guess is kept separately so an attribution pass can reset
    # non-manual rows to their baseline without losing it.
    sa.Column("source_unit_ordinal", sa.Integer, nullable=True),
    sa.Column("paragraph_ordinal", sa.Integer, nullable=True),
    sa.Column("fallback_character_id", sa.String(40), nullable=True),
    sa.UniqueConstraint("chapter_id", "ordinal", name="uq_segment_ordinal"),
)

# One cache/diagnostics row per chapter attribution pass. The assignments themselves live
# on narration_segments; this table says whether the pass that produced them is still valid.
chapter_attributions = sa.Table(
    "chapter_attributions", metadata,
    sa.Column("chapter_id", sa.String(40), sa.ForeignKey("chapters.id"), primary_key=True),
    sa.Column("content_hash", sa.String(64), nullable=False),
    sa.Column("cast_hash", sa.String(64), nullable=False),
    sa.Column("prompt_version", sa.String(40), nullable=False),
    sa.Column("route_stamp", sa.String(80), nullable=False),
    sa.Column("provider_id", sa.String(40)),
    sa.Column("model", sa.String(200)),
    sa.Column("context_window", sa.Integer),
    sa.Column("status", sa.String(20), nullable=False),
    sa.Column("segments_total", sa.Integer, nullable=False, server_default="0"),
    sa.Column("segments_attributed", sa.Integer, nullable=False, server_default="0"),
    sa.Column("windows", sa.Integer, nullable=False, server_default="0"),
    sa.Column("error", sa.Text),
    sa.Column("updated_at", sa.DateTime, nullable=False),
)

# v7 dialogue-attribution cache. Kept next to (not inside) the legacy cache so shadow
# runs can keep the live legacy result and its cache intact. ``applied`` says whether
# the live dialogue rows currently carry this v7 pass; active cache hits require True,
# shadow cache hits require False.
dialogue_attributions_v7 = sa.Table(
    "dialogue_attributions_v7", metadata,
    sa.Column("chapter_id", sa.String(40), sa.ForeignKey("chapters.id"), primary_key=True),
    sa.Column("content_hash", sa.String(64), nullable=False),
    sa.Column("cast_hash", sa.String(64), nullable=False),
    sa.Column("context_hash", sa.String(64), nullable=False),
    sa.Column("config_hash", sa.String(64), nullable=False),
    sa.Column("prompt_version", sa.String(40), nullable=False),
    sa.Column("route_stamp", sa.String(80), nullable=False),
    sa.Column("provider_id", sa.String(40)),
    sa.Column("model", sa.String(200)),
    sa.Column("context_window", sa.Integer),
    sa.Column("status", sa.String(20), nullable=False),
    sa.Column("groups_total", sa.Integer, nullable=False, server_default="0"),
    sa.Column("groups_answered", sa.Integer, nullable=False, server_default="0"),
    sa.Column("batches", sa.Integer, nullable=False, server_default="0"),
    sa.Column("error", sa.Text),
    sa.Column("applied", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("updated_at", sa.DateTime, nullable=False),
)

# Per-quote/group diagnostics for the v7 pass, including protected groups that were
# deliberately excluded from the prompt. One row per quote group, replaced atomically.
dialogue_attribution_proposals_v7 = sa.Table(
    "dialogue_attribution_proposals_v7", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("chapter_id", sa.String(40), sa.ForeignKey("chapters.id"), nullable=False),
    sa.Column("quote_index", sa.Integer, nullable=False),
    sa.Column("source_unit_ordinal", sa.Integer),
    sa.Column("paragraph_ordinal", sa.Integer),
    sa.Column("segment_ids", sa.JSON, nullable=False, server_default="[]"),
    sa.Column("text", sa.Text, nullable=False, server_default=""),
    sa.Column("proposed_name", sa.String(200)),
    sa.Column("proposed_character_id", sa.String(40)),
    sa.Column("fallback_character_id", sa.String(40)),
    sa.Column("status", sa.String(20), nullable=False),
    sa.Column("forced_reason", sa.String(40)),
    sa.Column("cue", sa.JSON),
    sa.Column("options", sa.JSON),
    sa.Column("raw_answer", sa.Text),
    sa.Column("updated_at", sa.DateTime, nullable=False),
    sa.UniqueConstraint("chapter_id", "quote_index",
                        name="uq_dialogue_v7_proposal"),
)

# The resolved narrative voice of one chapter. Kept separate from the dialogue-attribution
# cache so a cached dialogue pass can never hide a narration decision (or vice versa).
# ``state`` is ``bound`` (first-person POV bound to ``character_id``), ``third_person``
# (base narrator), ``mixed``/``unresolved`` (no safe chapter-level answer), ``manual``
# (operator override) or ``off`` (feature disabled). Shadow-mode rows are prefixed
# ``shadow:`` so auto mode never applies an unreviewed decision.
chapter_narration_voices = sa.Table(
    "chapter_narration_voices", metadata,
    sa.Column("chapter_id", sa.String(40), sa.ForeignKey("chapters.id"), primary_key=True),
    sa.Column("content_hash", sa.String(64), nullable=False),
    sa.Column("cast_hash", sa.String(64), nullable=False),
    sa.Column("prompt_version", sa.String(40), nullable=False),
    sa.Column("route_stamp", sa.String(80), nullable=False),
    sa.Column("mode", sa.String(20), nullable=False),
    sa.Column("character_id", sa.String(40), sa.ForeignKey("characters.id")),
    sa.Column("confidence", sa.Float, nullable=False, server_default="0"),
    sa.Column("evidence", sa.Text),
    sa.Column("state", sa.String(20), nullable=False),
    sa.Column("error", sa.Text),
    sa.Column("updated_at", sa.DateTime, nullable=False),
)

# Operator override for a chapter's narrative voice. Work-scoped by chapter ordinal so it
# survives reprocessing (a new revision gets new chapter ids but keeps the same ordinals).
narration_overrides = sa.Table(
    "narration_overrides", metadata,
    sa.Column("work_id", sa.String(40), sa.ForeignKey("works.id"), primary_key=True),
    sa.Column("chapter_ordinal", sa.Integer, primary_key=True),
    sa.Column("character_id", sa.String(40), sa.ForeignKey("characters.id"),
              nullable=False),
    sa.Column("updated_at", sa.DateTime, nullable=False),
)

# Per-account narration voice. It wins over the operator's global override for that
# account only; clearing it falls back to the global entry (or the automatic decision).
user_narration_overrides = sa.Table(
    "user_narration_overrides", metadata,
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id"), primary_key=True),
    sa.Column("work_id", sa.String(40), sa.ForeignKey("works.id"), primary_key=True),
    sa.Column("chapter_ordinal", sa.Integer, primary_key=True),
    sa.Column("character_id", sa.String(40), sa.ForeignKey("characters.id"),
              nullable=False),
    sa.Column("updated_at", sa.DateTime, nullable=False),
)

performance_directives = sa.Table(
    "performance_directives", metadata,
    sa.Column("segment_id", sa.String(40), sa.ForeignKey("narration_segments.id"),
              primary_key=True),
    sa.Column("emotion", sa.String(20), nullable=False, server_default="neutral"),
    sa.Column("intensity", sa.Integer, nullable=False, server_default="1"),
    sa.Column("pace", sa.String(10), nullable=False, server_default="normal"),
    sa.Column("style", sa.String(20), nullable=False, server_default="plain"),
    sa.Column("source", sa.String(20), nullable=False, server_default="rules"),
    sa.Column("confidence", sa.Float, nullable=False, server_default="1"),
)

render_sets = sa.Table(
    "render_sets", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("chapter_id", sa.String(40), sa.ForeignKey("chapters.id"), nullable=False),
    sa.Column("revision_id", sa.String(40), sa.ForeignKey("revisions.id"), nullable=False),
    sa.Column("scope", sa.String(10), nullable=False, server_default="system"),
    sa.Column("owner_id", sa.String(40)),
    sa.Column("policy_version", sa.String(40), nullable=False),
    sa.Column("model_family", sa.String(80), nullable=False),
    sa.Column("status", sa.String(20), nullable=False, server_default="draft"),
    sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("progress", sa.Integer, nullable=False, server_default="0"),
    sa.Column("total", sa.Integer, nullable=False, server_default="0"),
    sa.Column("job_id", sa.String(40)),
    sa.Column("master_path", sa.String(500)),
    sa.Column("manifest_path", sa.String(500)),
    # A forced re-render keeps the same render set (the audio cache is shared) but needs a
    # fresh job idempotency key and a fresh master URL. The generation is that epoch.
    sa.Column("render_generation", sa.Integer, nullable=False, server_default="1"),
    # Identity of the voice assignments used for the current master. When the selected
    # profile or its revision changes, the API queues a new generation on request.
    sa.Column("voice_hash", sa.String(64)),
    sa.Column("created_at", sa.DateTime, nullable=False),
    sa.UniqueConstraint("chapter_id", "policy_version", "model_family", name="uq_render_set"),
)

assets = sa.Table(
    "assets", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("kind", sa.String(30), nullable=False),
    sa.Column("path", sa.String(500), nullable=False, unique=True),
    sa.Column("sha256", sa.String(64), nullable=False),
    sa.Column("bytes", sa.Integer, nullable=False),
    sa.Column("mime", sa.String(80), nullable=False),
    sa.Column("duration_ms", sa.Integer),
    sa.Column("created_at", sa.DateTime, nullable=False),
)

audio_renders = sa.Table(
    "audio_renders", metadata,
    sa.Column("render_key", sa.String(80), primary_key=True),
    sa.Column("segment_id", sa.String(40), sa.ForeignKey("narration_segments.id"),
              nullable=False),
    sa.Column("asset_id", sa.String(40), sa.ForeignKey("assets.id"), nullable=False),
    sa.Column("voice_profile_id", sa.String(40), nullable=False),
    sa.Column("voice_profile_rev", sa.Integer, nullable=False),
    sa.Column("model_id", sa.String(80), nullable=False),
    sa.Column("model_version", sa.String(40), nullable=False),
    sa.Column("render_set_id", sa.String(40), nullable=False),
    sa.Column("duration_ms", sa.Integer, nullable=False),
    sa.Column("qc_status", sa.String(20), nullable=False, server_default="passed"),
    sa.Column("generated_by", sa.String(20), nullable=False, server_default="system"),
    sa.Column("shareable", sa.Boolean, nullable=False, server_default=sa.true()),
    sa.Column("created_at", sa.DateTime, nullable=False),
    sa.Index("ix_render_segment", "segment_id"),
    sa.Index("ix_render_set", "render_set_id"),
)

jobs = sa.Table(
    "jobs", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("kind", sa.String(40), nullable=False),
    sa.Column("target_type", sa.String(40), nullable=False),
    sa.Column("target_id", sa.String(40), nullable=False),
    sa.Column("priority", sa.Integer, nullable=False, server_default="100"),
    sa.Column("state", sa.String(20), nullable=False, server_default="queued"),
    sa.Column("idempotency_key", sa.String(200), nullable=False, unique=True),
    sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
    sa.Column("max_attempts", sa.Integer, nullable=False, server_default="3"),
    sa.Column("lease_owner", sa.String(40)),
    sa.Column("lease_expires_at", sa.DateTime),
    sa.Column("progress", sa.Integer, nullable=False, server_default="0"),
    sa.Column("total", sa.Integer, nullable=False, server_default="0"),
    sa.Column("error", sa.JSON),
    # Task-specific input carried from the enqueuer to the handler (e.g. the
    # catalogue card metadata for a public import). Never read by the job engine.
    sa.Column("payload", sa.JSON),
    sa.Column("created_at", sa.DateTime, nullable=False),
    sa.Column("updated_at", sa.DateTime, nullable=False),
    # Who asked for this job. Worker-side LLM resolution uses this account's private
    # provider when one exists; NULL means the system/operator configuration.
    sa.Column("requested_by", sa.String(40)),
    # Where the request came from, captured by the API middleware for the audit trail
    # (best effort behind a proxy: see the request-context helper in aab_core).
    sa.Column("request_ip", sa.String(45)),
    sa.Column("request_user_agent", sa.String(300)),
    sa.Index("ix_jobs_claim", "state", "priority", "created_at"),
)

job_events = sa.Table(
    "job_events", metadata,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("job_id", sa.String(40), sa.ForeignKey("jobs.id"), nullable=False),
    sa.Column("event", sa.String(40), nullable=False),
    sa.Column("detail", sa.JSON),
    sa.Column("created_at", sa.DateTime, nullable=False),
)

render_claims = sa.Table(
    "render_claims", metadata,
    sa.Column("render_key", sa.String(80), primary_key=True),
    sa.Column("job_id", sa.String(40), nullable=False),
    sa.Column("expires_at", sa.DateTime, nullable=False),
)

uploads = sa.Table(
    "uploads", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("filename", sa.String(300), nullable=False),
    sa.Column("path", sa.String(500), nullable=False),
    sa.Column("size", sa.Integer, nullable=False, server_default="0"),
    sa.Column("status", sa.String(20), nullable=False, server_default="received"),
    sa.Column("work_id", sa.String(40), sa.ForeignKey("works.id")),
    sa.Column("token_hash", sa.String(64)),
    sa.Column("expires_at", sa.DateTime),
    sa.Column("error", sa.Text),
    sa.Column("created_at", sa.DateTime, nullable=False),
)

duplicate_candidates = sa.Table(
    "duplicate_candidates", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("revision_id", sa.String(40), sa.ForeignKey("revisions.id"), nullable=False),
    sa.Column("candidate_id", sa.String(40), sa.ForeignKey("revisions.id"), nullable=False),
    sa.Column("similarity", sa.Float, nullable=False, server_default="0"),
    sa.Column("created_at", sa.DateTime, nullable=False),
)

catalogue_connectors = sa.Table(
    "catalogue_connectors", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("adapter_id", sa.String(80), nullable=False, unique=True),
    sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()),
    sa.Column("health_status", sa.String(40)),
    sa.Column("error", sa.Text),
    sa.Column("last_run_at", sa.DateTime),
    sa.Column("updated_at", sa.DateTime, nullable=False),
)

chapter_summaries = sa.Table(
    "chapter_summaries", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("revision_id", sa.String(40), sa.ForeignKey("revisions.id"), nullable=False),
    sa.Column("chapter_id", sa.String(40), sa.ForeignKey("chapters.id"), nullable=False),
    sa.Column("text", sa.Text, nullable=False),
    sa.Column("created_at", sa.DateTime, nullable=False),
)

scenes = sa.Table(
    "scenes", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("revision_id", sa.String(40), sa.ForeignKey("revisions.id"), nullable=False),
    sa.Column("chapter_id", sa.String(40), sa.ForeignKey("chapters.id"), nullable=False),
    sa.Column("start_block", sa.Integer, nullable=False),
    sa.Column("end_block", sa.Integer, nullable=False),
    sa.Column("summary", sa.Text),
    sa.Column("created_at", sa.DateTime, nullable=False),
)

dialogue_corrections = sa.Table(
    "dialogue_corrections", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("work_id", sa.String(40), sa.ForeignKey("works.id"), nullable=False),
    sa.Column("segment_text_hash", sa.String(64), nullable=False),
    sa.Column("speaker_name", sa.String(300), nullable=False),
    sa.Column("reason", sa.Text),
    sa.Column("created_at", sa.DateTime, nullable=False),
)

config_versions = sa.Table(
    "config_versions", metadata,
    sa.Column("version", sa.Integer, primary_key=True),
    sa.Column("actor_id", sa.String(80), nullable=False),
    sa.Column("note", sa.String(500)),
    sa.Column("data", sa.JSON),
    sa.Column("created_at", sa.DateTime, nullable=False),
)

feature_flags = sa.Table(
    "feature_flags", metadata,
    sa.Column("key", sa.String(80), primary_key=True),
    sa.Column("value", sa.JSON, nullable=False),
    sa.Column("updated_at", sa.DateTime, nullable=False),
)

# Operator-managed LLM providers. Keys are Fernet ciphertext (see aab_core.secretbox) and
# are decrypted only when a client is built, never returned by the API.
llm_providers = sa.Table(
    "llm_providers", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("name", sa.String(80), nullable=False, unique=True),
    sa.Column("kind", sa.String(30), nullable=False, server_default="openai_compatible"),
    sa.Column("base_url", sa.String(500), nullable=False),
    sa.Column("default_model", sa.String(200), nullable=False),
    sa.Column("api_key_enc", sa.Text),
    sa.Column("capabilities", sa.JSON, nullable=False, server_default="{}"),
    sa.Column("timeout_s", sa.Float, nullable=False, server_default="90"),
    sa.Column("max_tokens", sa.Integer, nullable=False, server_default="1200"),
    # Optional admin override. When NULL the runtime asks the provider (Ollama /api/show,
    # llama.cpp /props, OpenAI-compatible /v1/models), then falls back to the model-name
    # registry and finally Settings.attribution_context_tokens.
    sa.Column("context_window", sa.Integer),
    sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()),
    sa.Column("created_at", sa.DateTime, nullable=False),
    sa.Column("updated_at", sa.DateTime, nullable=False),
)

# Which provider serves each reasoning task. ``model`` overrides the provider default;
# ``fallback_provider_id`` is opt-in, so a weak local model is never silently substituted
# for the cast verification decision.
# ---------------------------------------------------------------- TTS providers
tts_providers = sa.Table(
    "tts_providers", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("name", sa.String(80), nullable=False, unique=True),
    # kokoro | supertonic3 | fake
    sa.Column("kind", sa.String(40), nullable=False, server_default="kokoro"),
    sa.Column("model_dir", sa.Text),
    # NULL -> inherit (AAB_TTS_DEVICE/AAB_KOKORO_DEVICE, then prefer GPU when usable).
    sa.Column("device", sa.String(20)),
    sa.Column("total_steps", sa.Integer, nullable=False, server_default="8"),
    sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()),
    sa.Column("created_at", sa.DateTime, nullable=False),
    sa.Column("updated_at", sa.DateTime, nullable=False),
)

tts_routes = sa.Table(
    "tts_routes", metadata,
    sa.Column("task", sa.String(40), primary_key=True),
    sa.Column("provider_id", sa.String(40),
              sa.ForeignKey("tts_providers.id"), nullable=False),
    sa.Column("fallback_provider_id", sa.String(40),
              sa.ForeignKey("tts_providers.id")),
    sa.Column("updated_at", sa.DateTime, nullable=False),
)

llm_routes = sa.Table(
    "llm_routes", metadata,
    sa.Column("task", sa.String(20), primary_key=True),
    sa.Column("provider_id", sa.String(40),
              sa.ForeignKey("llm_providers.id"), nullable=False),
    sa.Column("model", sa.String(200)),
    sa.Column("fallback_provider_id", sa.String(40),
              sa.ForeignKey("llm_providers.id")),
    sa.Column("updated_at", sa.DateTime, nullable=False),
)

# One private narration provider per account. It is deliberately simpler than the
# admin-managed registry: a single endpoint/model serves every LLM task for that
# account's books. Absence of a row means "inherit the shared configuration when the
# administrator allows it".
user_llm_config = sa.Table(
    "user_llm_config", metadata,
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id"), primary_key=True),
    sa.Column("kind", sa.String(30), nullable=False,
              server_default="openai_compatible"),
    sa.Column("base_url", sa.String(500), nullable=False),
    sa.Column("model", sa.String(200), nullable=False),
    sa.Column("api_key_enc", sa.Text),
    sa.Column("capabilities", sa.JSON, nullable=False, server_default="{}"),
    sa.Column("timeout_s", sa.Float, nullable=False, server_default="90"),
    sa.Column("max_tokens", sa.Integer, nullable=False, server_default="1200"),
    sa.Column("context_window", sa.Integer),
    sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()),
    sa.Column("created_at", sa.DateTime, nullable=False),
    sa.Column("updated_at", sa.DateTime, nullable=False),
)

budgets = sa.Table(
    "budgets", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("scope", sa.String(20), nullable=False),
    sa.Column("entity_id", sa.String(80), nullable=False),
    sa.Column("limit_ms", sa.Integer, nullable=False),
    sa.Column("created_at", sa.DateTime, nullable=False),
    sa.Column("updated_at", sa.DateTime, nullable=False),
    sa.UniqueConstraint("scope", "entity_id", name="uq_budgets_scope_entity"),
)

spend_records = sa.Table(
    "spend_records", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("scope", sa.String(20), nullable=False),
    sa.Column("entity_id", sa.String(80), nullable=False),
    sa.Column("quantity_ms", sa.Integer, nullable=False, server_default="0"),
    sa.Column("cache_read", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("created_at", sa.DateTime, nullable=False),
    sa.Index("ix_spend_records_scope_entity", "scope", "entity_id"),
)

admin_audit = sa.Table(
    "admin_audit", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("actor", sa.String(120), nullable=False),
    sa.Column("action", sa.String(60), nullable=False),
    sa.Column("target_type", sa.String(40), nullable=False),
    sa.Column("target_id", sa.String(80), nullable=False),
    sa.Column("before", sa.JSON),
    sa.Column("after", sa.JSON),
    sa.Column("reason", sa.String(500)),
    sa.Column("created_at", sa.DateTime, nullable=False),
    sa.Index("ix_admin_audit_created", "created_at"),
)

sessions = sa.Table(
    "sessions", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id"), nullable=False),
    sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
    sa.Column("expires_at", sa.DateTime, nullable=False),
    sa.Column("revoked_at", sa.DateTime),
    sa.Column("created_at", sa.DateTime, nullable=False),
)

library_entries = sa.Table(
    "library_entries", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id"), nullable=False),
    sa.Column("work_id", sa.String(40), sa.ForeignKey("works.id"), nullable=False),
    sa.Column("created_at", sa.DateTime, nullable=False),
    sa.UniqueConstraint("user_id", "work_id", name="uq_library_user_work"),
)

# Per-user "remove from my view". The work, its assets and audio stay intact so other
# users keep seeing it and a later re-add reuses everything already rendered.
hidden_works = sa.Table(
    "hidden_works", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id"), nullable=False),
    sa.Column("work_id", sa.String(40), sa.ForeignKey("works.id"), nullable=False),
    sa.Column("created_at", sa.DateTime, nullable=False),
    sa.UniqueConstraint("user_id", "work_id", name="uq_hidden_user_work"),
)

playback_progress = sa.Table(
    "playback_progress", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id"), nullable=False),
    sa.Column("work_id", sa.String(40), sa.ForeignKey("works.id"), nullable=False),
    sa.Column("chapter_id", sa.String(40), sa.ForeignKey("chapters.id"), nullable=False),
    sa.Column("position_ms", sa.Integer, nullable=False, server_default="0"),
    sa.Column("duration_ms", sa.Integer),
    sa.Column("updated_at", sa.DateTime, nullable=False),
    sa.UniqueConstraint("user_id", "chapter_id", name="uq_progress_user_chapter"),
)

bookmarks = sa.Table(
    "bookmarks", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id"), nullable=False),
    sa.Column("work_id", sa.String(40), sa.ForeignKey("works.id"), nullable=False),
    sa.Column("chapter_id", sa.String(40), sa.ForeignKey("chapters.id"), nullable=False),
    sa.Column("position_ms", sa.Integer, nullable=False, server_default="0"),
    sa.Column("label", sa.String(200)),
    sa.Column("created_at", sa.DateTime, nullable=False),
    sa.Column("updated_at", sa.DateTime, nullable=False),
    sa.UniqueConstraint("user_id", "chapter_id", name="uq_bookmark_user_chapter"),
)
