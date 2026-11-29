"""Audio QC for rendered segments (spec roadmap Phase 4).

Cheap local checks run on every render: minimum duration, clipping (peak near full
scale), excessive silence. With ``AAB_QC_ASR=1`` and faster-whisper installed, an ASR
round-trip transcribes each segment and compares with the expected text — the result
lands in the manifest as ``qc_status``/``qc_notes``.

Silence is measured over 20 ms RMS frames, not individual samples. Speech crosses zero
constantly, so counting near-zero *samples* flags most healthy speech as silent; an RMS
frame check only flags real dead air (and a long contiguous silent run).
"""

from __future__ import annotations

import array
import difflib
import math
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from aab_providers import AudioPart


@dataclass(frozen=True)
class QCResult:
    passed: bool
    notes: list[str] = field(default_factory=list)

    def __bool__(self) -> bool:
        return self.passed


MIN_DURATION_MS = 200
SILENCE_FRAME_MS = 20
# 20*log10(327/32767) ~= -40 dBFS: below this a frame carries no useful speech.
SILENCE_RMS_THRESHOLD = 327
MAX_SILENT_FRACTION = 0.85
MAX_SILENT_RUN_MS = 3000


def qc_part(part: AudioPart) -> QCResult:
    """Local checks on a rendered segment: duration, clipping, dead air."""
    notes: list[str] = []
    if part.duration_ms < MIN_DURATION_MS:
        notes.append(f"duration {part.duration_ms}ms below {MIN_DURATION_MS}ms minimum")
    samples = array.array("h")
    samples.frombytes(part.pcm)
    if not samples:
        return QCResult(False, ["no audio in segment"])

    frame = max(1, int(part.sample_rate * SILENCE_FRAME_MS / 1000))
    total_frames = 0
    silent_frames = 0
    silent_run = 0
    longest_run = 0
    peak = 0
    for start in range(0, len(samples), frame):
        chunk = samples[start:start + frame]
        if not chunk:
            continue
        total_frames += 1
        frame_peak = max(abs(x) for x in chunk)
        peak = max(peak, frame_peak)
        rms = math.sqrt(sum(x * x for x in chunk) / len(chunk))
        if rms < SILENCE_RMS_THRESHOLD:
            silent_frames += 1
            silent_run += 1
            longest_run = max(longest_run, silent_run)
        else:
            silent_run = 0

    if peak >= 32767 - 8:
        notes.append(f"peak {peak} at full-scale: likely clipping")
    if silent_frames / total_frames > MAX_SILENT_FRACTION:
        notes.append(f"silence fraction above {MAX_SILENT_FRACTION:.0%}")
    if longest_run * SILENCE_FRAME_MS >= MAX_SILENT_RUN_MS:
        notes.append(f"silent run of {longest_run * SILENCE_FRAME_MS}ms")
    return QCResult(not notes, notes)


def qc_roundtrip(part: AudioPart, expected_text: str) -> QCResult:
    """ASR round-trip: transcribe with faster-whisper and compare with the expected text.

    Requires faster-whisper; without it the check passes (it is flag-gated anyway).
    """
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        return QCResult(True, ["asr skipped: faster-whisper not installed"])
    from aab_audio import write_wav

    with tempfile.NamedTemporaryFile(suffix=".wav") as tmp:
        write_wav(Path(tmp.name), part.pcm, part.sample_rate)
        segments, _info = WhisperModel("base").transcribe(tmp.name)
        got = " ".join(segment.text for segment in segments).strip()
    expected = expected_text.strip()
    ratio = difflib.SequenceMatcher(None, expected.lower(), got.lower()).ratio()
    if ratio < 0.6:
        return QCResult(False, [f"asr roundtrip similarity {ratio:.0%}: expected {expected[:80]!r} got {got[:80]!r}"])
    return QCResult(True, [])
