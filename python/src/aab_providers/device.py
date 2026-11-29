"""Execution-device selection for local TTS providers.

One resolution everywhere: an explicit ``cpu``/``gpu`` wins; ``auto`` (or unset) prefers
GPU when a GPU execution provider is *actually usable* and falls back to CPU otherwise.
Hardware presence alone is not enough: onnxruntime must have a GPU execution provider
(onnxruntime-gpu) and a working driver, otherwise the session silently runs on CPU.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
from pathlib import Path

log = logging.getLogger("aab.tts")

CPU = "cpu"
GPU = "gpu"
AUTO = "auto"
VALID_DEVICES = {AUTO, CPU, GPU}

CUDA = "CUDAExecutionProvider"
CPU_PROVIDER = "CPUExecutionProvider"
# Providers we will auto-select, in preference order. TensorRT is deliberately NOT in
# this list: onnxruntime-gpu advertises it, but it needs external TensorRT/CUDA libs and
# otherwise spams session setup with load errors. Select it explicitly only.
PREFERRED_GPU_PROVIDERS = [
    CUDA,
    "ROCMExecutionProvider",
    "CoreMLExecutionProvider",
    "DmlExecutionProvider",
    "MIGraphXExecutionProvider",
]


def normalize_device(value: str | None) -> str:
    """Accept auto|cpu|gpu (+ synonyms), reject anything else loudly."""
    text = (value or "").strip().lower()
    if not text:
        return AUTO
    if text in {"cpu", "cpu-only", "none"}:
        return CPU
    if text in {"gpu", "cuda", "nvidia", "rocm", "gpu-only"}:
        return GPU
    if text in {"auto", "any", "default"}:
        return AUTO
    raise ValueError(f"invalid device {value!r}; use auto, cpu or gpu")


def available_ort_providers() -> list[str]:
    try:
        import onnxruntime as rt
        return list(rt.get_available_providers())
    except Exception:
        return []


def ort_gpu_usable() -> bool:
    """True only when an auto-selectable GPU execution provider is registered."""
    available = set(available_ort_providers())
    return any(provider in available for provider in PREFERRED_GPU_PROVIDERS)


def gpu_hardware_present() -> bool:
    """Best-effort check that a GPU is actually exposed to this process.

    A GPU *execution provider* can be registered (onnxruntime-gpu always advertises
    CUDA) while no device is visible — e.g. a GPU image run without ``--gpus``. This
    check keeps ``auto`` from selecting GPU in that case; it never raises.
    """
    try:
        dev = Path("/dev")
        if any(dev.glob("nvidia[0-9]*")) or (dev / "nvidiactl").exists():
            return True
        if (dev / "kfd").exists():  # ROCm
            return True
    except Exception:
        pass
    # Platform GPU providers (macOS / Windows) only exist when the OS GPU is usable.
    providers = available_ort_providers()
    if any(p in {"CoreMLExecutionProvider", "DmlExecutionProvider"} for p in providers):
        return True
    exe = shutil.which("nvidia-smi")
    if not exe:
        return False
    try:
        result = subprocess.run([exe, "-L"], capture_output=True, timeout=3)
        return result.returncode == 0
    except Exception:
        return False


def resolve_device(requested: str | None, *, default: str = AUTO,
                   strict: bool = False) -> str:
    """Return ``cpu`` or ``gpu``.

    ``auto``/unset prefers GPU only when a GPU execution provider is registered *and*
    a device is actually visible. Explicit ``gpu`` is honoured when a device is visible;
    otherwise it logs and falls back to CPU unless ``strict=True``. The API process never
    renders and deliberately has no GPU in Compose, so it always resolves to CPU without
    warning — the admin device setting is shared with the worker.
    """
    choice = normalize_device(requested or default)
    if choice == CPU or os.environ.get("AAB_ROLE") == "api":
        return CPU
    usable = ort_gpu_usable() and gpu_hardware_present()
    if choice == GPU:
        if usable:
            return GPU
        message = ("GPU requested but no usable GPU device is visible "
                   "(no /dev/nvidia*, no working nvidia-smi, or no GPU provider); "
                   "falling back to CPU")
        if strict:
            raise RuntimeError(message)
        log.warning(message)
        return CPU
    return GPU if usable else CPU


def ort_providers_for(device: str, *, allow_fallback: bool = True) -> list[str]:
    """Ordered onnxruntime provider names for a resolved device.

    TensorRT is never auto-selected (it needs external TensorRT libraries); CUDA is
    first, then other usable GPU providers, and CPU last as a safety net.
    """
    if device == CPU:
        return [CPU_PROVIDER]
    available = set(available_ort_providers())
    gpu = [name for name in PREFERRED_GPU_PROVIDERS if name in available]
    if not gpu:
        if allow_fallback:
            return [CPU_PROVIDER]
        raise RuntimeError(
            f"GPU requested but no GPU execution provider is available "
            f"(have: {sorted(available) or 'none'}); install onnxruntime-gpu + CUDA "
            "or select device=cpu")
    ordered = gpu + ([CPU_PROVIDER] if allow_fallback else [])
    return ordered
