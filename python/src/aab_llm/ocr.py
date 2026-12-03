"""OCR for scanned PDFs: page render + vision model, with tesseract fallback.

`ocr_pages(pdf_path, settings, start, end)` returns OcrPage(page_number, image_path, text).

Validated on your book (`Hunting_Adeline_-_HD_Carlton (highlighted).pdf`): the Ollama
vision model extracts clean page text (pages 1–5, ~50–65 s/page).
"""

from __future__ import annotations

import base64
import logging
import os
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from aab_core import Settings

from .providers import provider_from_settings

log = logging.getLogger("aab.llm.ocr")

# Validated prompt on the real book (pages 1–5): returns clean page text.
OCR_PROMPT = ("Extract the visible text of this page as-is, one line per line. "
              "Preserve chapter headings and paragraph breaks. No commentary.")

# Tesseract uses ISO 639-2/3 traineddata names, not the BCP-47 base codes the app stores.
_TESSERACT_LANGS = {
    "en": "eng", "es": "spa", "fr": "fra", "de": "deu", "it": "ita", "pt": "por",
    "hi": "hin", "ja": "jpn", "zh": "chi_sim", "ru": "rus", "ar": "ara", "nl": "nld",
    "pl": "pol", "tr": "tur", "uk": "ukr", "el": "ell", "he": "heb", "ko": "kor",
    "th": "tha", "vi": "vie", "sv": "swe", "da": "dan", "fi": "fin", "no": "nor",
    "cs": "ces", "ro": "ron", "hu": "hun", "id": "ind",
}


def ocr_prompt(language: str | None) -> str:
    if not language or language == "en":
        return OCR_PROMPT
    return (OCR_PROMPT + f" The page is written in '{language}'; keep accents, "
            "diacritics and non-Latin scripts exactly as printed.")


class OcrError(Exception):
    """Raised when the PDF cannot be rendered or OCR-ed."""


@dataclass(frozen=True)
class OcrPage:
    page_number: int
    image_path: Path | None
    text: str


class OcrProvider(Protocol):
    def ocr_page(self, pdf_path: str, page_number: int) -> str: ...


# ---------------------------------------------------------------- rendering


def _need(binary: str, name: str) -> str:
    path = shutil.which(binary)
    if not path:
        raise OcrError(f"{name} is not installed or not on PATH; "
                       f"install poppler-utils (pdftoppm/pdfinfo)")
    return path


def page_count(pdf_path: str) -> int:
    pdfinfo = _need("pdfinfo", "pdfinfo")
    out = subprocess.run([pdfinfo, pdf_path], capture_output=True, text=True, timeout=60)
    for line in out.stdout.splitlines():
        if line.startswith("Pages:"):
            try:
                return int(line.split(":", 1)[1].strip())
            except ValueError:
                break
    raise OcrError(f"could not determine page count of {pdf_path}")


def render_page(pdf_path: str, page_number: int, tmpdir: Path | None = None,
                *, dpi: int = 300) -> Path:
    """Render one PDF page to PNG with `pdftoppm`; returns the PNG path."""
    pdftoppm = _need("pdftoppm", "pdftoppm")
    tmpdir = tmpdir or Path(tempfile.mkdtemp(prefix="aab_ocr_"))
    prefix = tmpdir / f"page{page_number:04d}"
    subprocess.run([pdftoppm, "-png", "-r", str(max(72, dpi)),
                    "-f", str(page_number), "-l", str(page_number),
                    pdf_path, str(prefix)], check=True, capture_output=True, timeout=300)
    candidates = sorted(tmpdir.glob(f"{prefix.name}-*.png"))
    if not candidates:
        candidates = sorted(tmpdir.glob(f"{prefix.name}.png"))
    if not candidates:
        raise OcrError(f"pdftoppm produced no page image for page {page_number}")
    return candidates[0]


def ocr_workers(settings: Settings) -> int:
    """Pages are independent, so tesseract scales across cores; cap at 8 by default."""
    configured = int(getattr(settings, "ocr_workers", 0) or 0)
    if configured > 0:
        return min(configured, 16)
    return max(1, min(8, os.cpu_count() or 1))


# ---------------------------------------------------------------- providers


class OllamaOcrProvider:
    """Vision OCR via the local Ollama omni model (`OllamaProvider.chat` with images)."""

    def __init__(self, provider, *, dpi: int = 300, language: str | None = None):
        self._provider = provider
        self._dpi = dpi
        self._prompt = ocr_prompt(language)

    def ocr_page(self, pdf_path: str, page_number: int) -> str:
        with tempfile.TemporaryDirectory(prefix="aab_ocr_") as tmp:
            image = render_page(pdf_path, page_number, Path(tmp), dpi=self._dpi)
            image_b64 = base64.b64encode(image.read_bytes()).decode()
            messages = [{"role": "user", "content": self._prompt,
                         "images": [image_b64]}]
            return self._provider.chat(messages, timeout=self._provider.timeout).strip()


class TesseractOcrProvider:
    """Offline OCR (tesseract): ~0.5–1 s/page, the fast default for scanned books."""

    def __init__(self, *, dpi: int = 300, language: str | None = None):
        self._dpi = dpi
        base = (language or "en").strip().lower().replace("_", "-").split("-", 1)[0]
        self._language = _TESSERACT_LANGS.get(base, "eng")

    def ocr_page(self, pdf_path: str, page_number: int) -> str:
        tesseract = _need("tesseract", "tesseract")
        with tempfile.TemporaryDirectory(prefix="aab_ocr_") as tmp:
            image = render_page(pdf_path, page_number, Path(tmp), dpi=self._dpi)
            command = [tesseract, str(image), "stdout", "-l", self._language]
            proc = subprocess.run(command, capture_output=True, timeout=600)
            if proc.returncode != 0 and self._language != "eng":
                # Missing traineddata for the book language: English still gets text out.
                log.warning("tesseract has no '%s' data; falling back to eng",
                            self._language)
                proc = subprocess.run([tesseract, str(image), "stdout", "-l", "eng"],
                                      capture_output=True, timeout=600)
            if proc.returncode != 0:
                raise OcrError(proc.stderr.decode("utf-8", "replace").strip()[:300]
                               or "tesseract failed")
            return proc.stdout.decode("utf-8", errors="replace").strip()


class ChatOcrProvider:
    """Vision OCR through a routed :class:`ChatClient` (local Ollama or an OpenAI router).

    The provider builds the request in its own wire format via ``image_messages``, so the
    same OCR code works for Ollama's ``images`` field and OpenAI's ``image_url`` blocks.
    """

    def __init__(self, client, *, dpi: int = 300, language: str | None = None):
        self._client = client
        self._dpi = dpi
        self._prompt = ocr_prompt(language)

    def ocr_page(self, pdf_path: str, page_number: int) -> str:
        with tempfile.TemporaryDirectory(prefix="aab_ocr_") as tmp:
            image = render_page(pdf_path, page_number, Path(tmp), dpi=self._dpi)
            image_b64 = base64.b64encode(image.read_bytes()).decode()
            messages = self._client.provider.image_messages(self._prompt, image_b64)
            timeout = getattr(self._client.provider, "timeout", None)
            return self._client.chat(messages, timeout=timeout).strip()


def ocr_provider_from_settings(settings: Settings, client=None,
                               *, language: str | None = None) -> OcrProvider | None:
    """``auto``: tesseract (fast) first, then the vision model (slow, highest quality).

    ``client`` is the ``vision`` route resolved by the provider registry. When it is
    supplied, scanned pages are read by that route; otherwise the legacy env-configured
    provider is used. ``language`` selects the tesseract traineddata and the OCR prompt,
    so a Spanish scan is not read with English letter heuristics.
    """
    mode = (settings.ocr_provider or "auto").strip().lower()
    if mode in ("none", "off"):
        return None
    dpi = int(getattr(settings, "ocr_dpi", 300) or 300)
    if mode == "ollama":
        if client is not None:
            return ChatOcrProvider(client, dpi=dpi, language=language)
        provider = provider_from_settings(settings)
        return (OllamaOcrProvider(provider, dpi=dpi, language=language)
                if provider is not None else None)
    if mode == "tesseract":
        return (TesseractOcrProvider(dpi=dpi, language=language)
                if shutil.which("tesseract") else None)
    if shutil.which("tesseract"):
        return TesseractOcrProvider(dpi=dpi, language=language)
    if client is not None:
        return ChatOcrProvider(client, dpi=dpi, language=language)
    provider = provider_from_settings(settings)
    return (OllamaOcrProvider(provider, dpi=dpi, language=language)
            if provider is not None else None)


# ---------------------------------------------------------------- driver


def ocr_pages(pdf_path: str, settings: Settings,
              start: int = 1, end: int | None = None,
              ocr_provider: OcrProvider | None = None,
              *, workers: int | None = None,
              language: str | None = None) -> list[OcrPage]:
    """OCR pages [start, end] of the PDF; returns one OcrPage per page, in order."""
    provider = ocr_provider or ocr_provider_from_settings(settings, language=language)
    if provider is None:
        raise OcrError("no OCR provider available "
                       "(AAB_OCR_PROVIDER=none or Ollama/tesseract missing)")
    total = page_count(pdf_path)
    end = total if end is None else min(end, total)
    numbers = list(range(start, end + 1))
    if not numbers:
        return []
    workers = ocr_workers(settings) if workers is None else max(1, workers)

    def one(number: int) -> str:
        try:
            return provider.ocr_page(pdf_path, number)
        except (OcrError, OSError, subprocess.SubprocessError) as exc:
            log.warning("OCR failed on page %d of %s: %s", number, pdf_path, exc)
            return ""

    if workers <= 1 or len(numbers) == 1:
        texts = [one(number) for number in numbers]
    else:
        with ThreadPoolExecutor(max_workers=min(workers, len(numbers))) as pool:
            texts = list(pool.map(one, numbers))
    return [OcrPage(page_number=number, image_path=None, text=text)
            for number, text in zip(numbers, texts)]
