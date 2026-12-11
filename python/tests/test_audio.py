"""Audio mastering: mixed input rates must not change speech speed or pitch."""

from __future__ import annotations

import math
import shutil
import struct
import subprocess
import wave
from pathlib import Path

import pytest

from aab_audio import build_master_with_report

FFMPEG = shutil.which("ffmpeg")
pytestmark = pytest.mark.skipif(FFMPEG is None, reason="ffmpeg is not installed")


def _wav(path: Path, rate: int, seconds: float, freq: float | None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    frames = int(rate * seconds)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        if freq is None:
            handle.writeframes(b"\x00\x00" * frames)
            return
        samples = b"".join(
            struct.pack("<h", int(0.5 * 32767 * math.sin(2 * math.pi * freq * i / rate)))
            for i in range(frames)
        )
        handle.writeframes(samples)


def _decode(path: Path, target: Path) -> tuple[list[int], int]:
    subprocess.run(
        [FFMPEG, "-v", "error", "-y", "-i", str(path), "-ar", "24000", "-ac", "1",
         "-c:a", "pcm_s16le", str(target)],
        check=True, capture_output=True)
    with wave.open(str(target), "rb") as handle:
        rate = handle.getframerate()
        frames = handle.readframes(handle.getnframes())
    values = [int.from_bytes(frames[i:i + 2], "little", signed=True)
              for i in range(0, len(frames), 2)]
    return values, rate


def _frequency(values: list[int], rate: int, start_s: float) -> float:
    segment = values[int(start_s * rate):]
    crossings = sum(1 for i in range(1, len(segment))
                    if (segment[i - 1] < 0) != (segment[i] < 0))
    return crossings / (2 * len(segment) / rate) if segment else 0.0


def test_mixed_rates_keep_speech_duration_and_pitch(tmp_path: Path) -> None:
    silence_24 = tmp_path / "silence-24k.wav"
    tone_44 = tmp_path / "tone-44k.wav"
    _wav(silence_24, 24000, 0.060, None)
    _wav(tone_44, 44100, 1.0, 880.0)

    master, report = build_master_with_report(
        [silence_24, tone_44], [0, 0], tmp_path / "mixed")

    assert report.input_rates == {24000: 1, 44100: 1}
    assert report.normalized == 1
    assert report.mixed is True

    values, rate = _decode(master, tmp_path / "mixed-decoded.wav")
    duration = len(values) / rate
    frequency = _frequency(values, rate, start_s=0.1)
    # The old concat produced ~1.897 s at ~479 Hz. A repaired master keeps both.
    assert 1.00 < duration < 1.15, duration
    assert 800 < frequency < 950, frequency


def test_uniform_24k_inputs_are_not_reencoded(tmp_path: Path) -> None:
    first = tmp_path / "first.wav"
    second = tmp_path / "second.wav"
    _wav(first, 24000, 0.2, 440.0)
    _wav(second, 24000, 0.2, 440.0)

    _master, report = build_master_with_report(
        [first, second], [0, 60], tmp_path / "uniform")

    assert report.input_rates == {24000: 2}
    assert report.normalized == 0
    assert report.mixed is False
