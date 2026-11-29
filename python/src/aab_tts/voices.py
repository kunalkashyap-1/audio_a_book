"""Voice factory (spec roadmap Phase 4): persona → candidate voices → pick.

Deterministic candidates per persona/provider, and a deterministic pick so two installs
with the same work get the same voice assignment. The factory pass that curates
candidates (batching, QC, diversity checks, curator selection) and voice cloning are
future work (Phase 4 roadmap; voice cloning is Phase 7).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from aab_providers import TTSProvider, Voice


@dataclass(frozen=True)
class VoiceCandidate:
    preset_id: str | None
    persona: dict
    params: dict
    notes: tuple[str, ...] = ()


def persona_candidates(persona: dict, provider: TTSProvider, limit: int = 8) -> list[VoiceCandidate]:
    """Candidates for a persona: preset-bank voices with persona speed modulation.

    Candidates are deterministic per (persona, provider); picks are stable, so
    swapping a voice only re-renders the affected characters.
    """
    speed = float((persona or {}).get("speed", 1.0))
    presets = list(provider.presets)
    if not presets:
        presets = ["base"]
    count = max(1, min(limit, len(presets)))
    return [
        VoiceCandidate(preset_id=presets[i % len(presets)],
                       persona=dict(persona or {}),
                       params={"speed": round(speed * (1.0 + 0.1 * (i % 3)), 3)})
        for i in range(count)
    ]


def pick_voice(persona: dict, candidates: list[VoiceCandidate],
               character_id: str | None = None) -> VoiceCandidate:
    """Curator-style deterministic pick: hash of (persona, character_id) modulo candidates."""
    if not candidates:
        raise ValueError("no voice candidates")
    digest = hashlib.sha256(
        f"{character_id}|{json.dumps(persona or {}, sort_keys=True)}".encode()
    ).digest()
    return candidates[int.from_bytes(digest[:8], "big") % len(candidates)]


def voice_for(persona: dict, provider: TTSProvider,
              character_id: str | None = None,
              language: str | None = None) -> Voice:
    """Candidate + pick → the immutable voice object used by the tts handler.

    Phase 7 stub: ``language`` is part of the pick (per-language voice), so the same
    character in different languages selects different candidates when a language is
    given; without ``language`` behaviour is unchanged (single-language voice bank).
    """
    if language:
        persona = dict(persona or {})
        persona["language"] = language
    candidates = persona_candidates(persona, provider)
    candidate = pick_voice(persona, candidates, character_id=character_id)
    return Voice(preset_id=candidate.preset_id, speed=candidate.params.get("speed", 1.0))
