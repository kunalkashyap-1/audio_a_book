"""Bytes in, structured chapters out. Pure functions: no database, no network.

Supported: .txt, .md, .html, .epub, .docx, .pdf.
"""

from __future__ import annotations

import html
import io
import logging
import re
import shutil
import subprocess
import tempfile
import unicodedata
import zipfile
import zlib
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import PurePosixPath
from typing import TYPE_CHECKING
from xml.etree import ElementTree as ET

from .frontmatter import front_matter_end, strip_known_boilerplate
from .headings import HEADING_WORDS as _HEADING_WORDS
from .hygiene import (CleanedText, DiffLog, HygieneNote, clean_chapter_text,
                     correct_spellings, page_furniture_lines)
from .structure import needs_structure_review

from aab_core import InvalidInput, Paused, normalise_speech_text, normalise_text

if TYPE_CHECKING:
    from aab_llm.characters import LLMCharacter

PARSER_VERSION = "ingest-0.3"

log = logging.getLogger(__name__)
_HEADING = re.compile(
    rf"^\s{{0,3}}((?:{_HEADING_WORDS})\b[^\n]{{0,400}})\s*$",
    re.IGNORECASE,
)
# A standalone Roman numeral ("I.", "II", "[IV]") is a chapter heading in many books.
_ROMAN_HEADING = re.compile(r"^\s{0,3}[\[('\u2018]?\s*([IVXLCDM]{1,7})\s*[\])'\u2019.:]?\s*$")
# CJK headings are numbered rather than word-prefixed: 第1章 / 第三章 / 第一部 / 제3장.
_CJK_HEADING = re.compile(
    r"^\s{0,3}(?:第?\s*[0-9０-９一二三四五六七八九十百千]+\s*[章部話话回节節]"
    r"|[序終终]章)\s*[:：.、\-]?\s*.{0,40}$"
)
_ALL_CAPS = re.compile(r"^\s{0,3}([A-Z][A-Z0-9 '’\-]{2,58})\s*$")
_GUTENBERG_START = re.compile(r"\*\*\*\s*START OF (THE|THIS) PROJECT GUTENBERG.*?\*\*\*", re.I)
_GUTENBERG_END = re.compile(r"\*\*\*\s*END OF (THE|THIS) PROJECT GUTENBERG.*?\*\*\*", re.I)


def language_code(value: str | None) -> str | None:
    """Normalise a BCP-47 tag to the base language used by the voice bank.

    ``en-US`` → ``en``, ``zh_Hans`` → ``zh``. Returns ``None`` for junk so callers can
    keep their fallback instead of silently defaulting the whole book to English.
    """
    text = (value or "").strip().replace("_", "-").lower()
    if not text:
        return None
    base = text.split("-", 1)[0]
    return base if re.fullmatch(r"[a-z]{2,3}", base) else None


_SCRIPT_PATTERNS: dict[str, re.Pattern[str]] = {
    "cyrillic": re.compile(r"[\u0400-\u052F]"),
    "arabic": re.compile(r"[\u0600-\u06FF]"),
    "devanagari": re.compile(r"[\u0900-\u097F]"),
    "greek": re.compile(r"[\u0370-\u03FF]"),
    "hebrew": re.compile(r"[\u0590-\u05FF]"),
    "thai": re.compile(r"[\u0E00-\u0E7F]"),
    "hangul": re.compile(r"[\uAC00-\uD7AF]"),
    "kana": re.compile(r"[\u3040-\u30FF]"),
    "han": re.compile(r"[\u4E00-\u9FFF]"),
}
_SCRIPT_LANGS = {
    "cyrillic": {"ru", "uk", "bg", "sr", "mk"},
    "arabic": {"ar", "fa", "ur"},
    "devanagari": {"hi", "mr", "ne", "sa"},
    "greek": {"el"},
    "hebrew": {"he"},
    "thai": {"th"},
    "hangul": {"ko"},
    "kana": {"ja"},
    "han": {"zh", "ja"},
}
_SCRIPT_DEFAULT = {
    "cyrillic": "ru", "arabic": "ar", "devanagari": "hi", "greek": "el",
    "hebrew": "he", "thai": "th", "hangul": "ko", "kana": "ja", "han": "zh",
}
_NON_LATIN_LANGS = frozenset().union(*_SCRIPT_LANGS.values())


def detect_segment_language(text: str, fallback: str) -> str:
    """Per-segment script detection for mixed-language books.

    Latin-script languages cannot be told apart without a model, so those keep the
    book language. A segment that is overwhelmingly Cyrillic, Arabic, Devanagari, CJK
    and so on is narrated with a voice bank for that script instead of the wrong one.

    The reverse case matters just as much: an English title page, copyright notice or
    scanner watermark inside a Devanagari book must not be handed to the Hindi
    phonemizer. When nearly all letters are Latin, ``en`` is the only safe choice.
    """
    fallback = language_code(fallback) or "en"
    letters = sum(1 for char in text if char.isalpha())
    if letters < 20:
        return fallback
    latin = sum(1 for char in text if char.isascii() and char.isalpha())
    if fallback in _NON_LATIN_LANGS and latin / letters >= 0.8:
        return "en"
    counts = {name: len(pattern.findall(text)) for name, pattern in _SCRIPT_PATTERNS.items()}
    script, count = max(counts.items(), key=lambda item: item[1])
    if count == 0 or count / letters < 0.5:
        return fallback
    if script == "han" and "kana" in counts and counts["kana"] > 0:
        script = "kana"
    if script in {"han", "kana"} and fallback in {"ja", "zh"}:
        return fallback
    if fallback in _SCRIPT_LANGS[script]:
        return fallback
    return _SCRIPT_DEFAULT[script]


def detect_document_language(text: str, fallback: str = "en") -> str:
    """Detect a whole document's language from the script it is written in.

    The upload form and catalogue metadata are often wrong (scanned Hindi/Sanskrit text
    is routinely labelled ``en``). A document dominated by a non-Latin script is strong
    evidence, so it overrides the declared language instead of narrating Devanagari with
    an English voice. Latin-script documents keep ``fallback``: telling English from
    French needs a statistical model, not a script check.
    """
    return detect_segment_language(text, fallback)


# ---------------------------------------------------------------- OCR boilerplate

# Scanned books carry running heads ("TITLE : 42", "42 : TITLE") and scanner watermarks
# that the OCR splices into body paragraphs. They are learned from the book itself:
# OCR turns page digits into danda/bars/letters often enough that the page token must be
# deliberately loose, but a phrase is only removed once it repeats across the book.
_OCR_PAGE_TOKEN = r"[0-9\u0966-\u096F\[\]!।|Il]{1,4}"
_OCR_PHRASE = r"[^\s:;]{1,40}(?:\s+[^\s:;]{1,40}){0,5}"
_HEADER_PATTERNS = (
    # (pattern, phrase group, page-token group)
    (re.compile(rf"^\s*({_OCR_PHRASE})\s*[:;]\s*({_OCR_PAGE_TOKEN})(?=\s|$)", re.I), 1, 2),
    (re.compile(rf"^\s*({_OCR_PAGE_TOKEN})\s*[:;]\s*({_OCR_PHRASE})(?=\s|$)", re.I), 2, 1),
    (re.compile(rf"(?:^|\s)({_OCR_PHRASE})\s*[:;]\s*({_OCR_PAGE_TOKEN})\s*$", re.I), 1, 2),
    (re.compile(rf"(?:^|\s)({_OCR_PAGE_TOKEN})\s*[:;]\s*({_OCR_PHRASE})\s*$", re.I), 2, 1),
)
_WATERMARK_HINTS = re.compile(
    r"(?:digitized|scanned|uploaded)\s+by|cc[- ]?0(?:\.|\b)|"
    r"(?:library|collection).{0,40}(?:digit|scan)|https?://|www\.", re.I)


def _page_like(token: str) -> bool:
    """A page number, including the OCR confusables seen in scanned books."""
    return bool(re.search(r"[0-9\u0966-\u096F]", token)) or bool(
        re.search(r"[\[\]!।|]", token))


def _header_fragments(text: str) -> list[str]:
    out: list[str] = []
    for pattern, phrase_group, token_group in _HEADER_PATTERNS:
        match = pattern.search(text)
        if match and _page_like(match.group(token_group)):
            out.append(match.group(phrase_group))
    return out


def _watermark_like(text: str, allow_latin: bool) -> bool:
    letters = [char for char in text if char.isalpha()]
    if not letters or len(text) > 300:
        return False
    if _WATERMARK_HINTS.search(text):
        return True
    if not allow_latin:
        # A repeated English line in an English book is a refrain, not scanner
        # furniture. Only a book written in another script can safely call a Latin
        # line a watermark without a hint.
        return False
    latin = sum(1 for char in letters if char.isascii())
    return latin / len(letters) >= 0.6


def _phrase_pattern(phrase: str) -> re.Pattern[str]:
    return re.compile(r"\s+".join(re.escape(part) for part in phrase.split()), re.I)


def _learn_watermarks(texts: Sequence[str], min_repeats: int,
                      allow_latin: bool) -> list[str]:
    counts = Counter(text for text in texts if text)
    return sorted((text for text, count in counts.items()
                   if count >= min_repeats and _watermark_like(text, allow_latin)),
                  key=len, reverse=True)


def _learn_running_heads(texts: Sequence[str], min_repeats: int) -> list[str]:
    counts: Counter[str] = Counter()
    for text in texts:
        for phrase in _header_fragments(text):
            words = phrase.split()
            # A header can follow body text on the OCR line; count its suffixes too so
            # the title itself accumulates evidence rather than the sentence before it.
            for size in range(1, min(len(words), 6) + 1):
                candidate = " ".join(words[-size:])
                if not any(char.isalpha() for char in candidate):
                    continue
                if size == 1 and len(candidate) < 4:
                    continue
                counts[candidate] += 1

    # Keep only the longest recurring form: "गुनाहों का देवता" wins over "का देवता".
    ordered = sorted((phrase for phrase, count in counts.items()
                      if count >= min_repeats),
                     key=lambda phrase: (-len(phrase.split()), -counts[phrase], phrase))
    kept: list[str] = []
    for phrase in ordered:
        size = len(phrase.split())
        if any(len(other.split()) > size
               and phrase == " ".join(other.split()[-size:]) for other in kept):
            continue
        kept.append(phrase)
    return kept


def _strip_running_head(text: str, phrase: str) -> str:
    body = _phrase_pattern(phrase).pattern
    # A quote or dash often lands in front of the OCR'd title ("'गुनाहों का देवता : 69").
    lead = r"[\"'“”‘’(\[\-–—]*"
    forward = re.compile(
        rf"(?:(?<=\s)|^){lead}(?:{body})\s*[:;]\s*{_OCR_PAGE_TOKEN}(?=\s|$)", re.I)
    reverse = re.compile(
        rf"(?:(?<=\s)|^){_OCR_PAGE_TOKEN}\s*[:;]\s*(?:{body})(?=\s|$)", re.I)
    return reverse.sub(" ", forward.sub(" ", text))


def clean_ocr_texts(texts: Sequence[str], *, min_repeats: int = 3) -> list[str]:
    """Strip learned OCR furniture from every segment of one book.

    Watermarks are repeated whole lines (often Latin inside a Devanagari book), while
    running heads are a recurring phrase next to a page number. Body sentences that
    merely mention the title are untouched: a phrase is only removed in header shape.
    Text with no letters or digits after cleaning becomes ``""`` so the TTS can emit
    silence instead of reading OCR punctuation.
    """
    prepared = [normalise_speech_text(text) for text in texts]
    letters = [char for text in prepared for char in text if char.isalpha()]
    non_latin = sum(1 for char in letters if not char.isascii())
    allow_latin = bool(letters) and non_latin / len(letters) >= 0.5
    watermarks = _learn_watermarks(prepared, min_repeats, allow_latin)
    watermark_patterns = [_phrase_pattern(item) for item in watermarks]
    without_watermarks = [
        re.sub(r"\s+", " ", _strip_all(text, watermark_patterns)).strip()
        for text in prepared
    ]
    heads = _learn_running_heads(without_watermarks, min_repeats)

    cleaned: list[str] = []
    for text, base in zip(prepared, without_watermarks):
        value = base
        for phrase in heads:
            value = _strip_running_head(value, phrase)
        value = re.sub(r"\s+", " ", value).strip()
        if not any(char.isalnum() for char in value):
            value = ""
        cleaned.append(value)
    return cleaned


def _strip_all(text: str, patterns: Sequence[re.Pattern[str]]) -> str:
    for pattern in patterns:
        text = pattern.sub(" ", text)
    return text


@dataclass(frozen=True)
class Chapter:
    title: str
    text: str
    confidence: float = 0.5
    # Document-derived structure hints. ``pov_label`` groups chapters that share a POV
    # marker ("The Hunter", "Addie"); ``structure_source`` records how it was found.
    pov_label: str | None = None
    part: str | None = None
    structure_source: str | None = None


@dataclass(frozen=True)
class ParsedBook:
    title: str | None
    language: str
    chapters: list[Chapter]
    parser_version: str = PARSER_VERSION
    # Optional LLM-discovered cast (aab_llm), e.g. for scanned PDFs parsed via OCR.
    characters: list["LLMCharacter"] | None = None
    # Embedded cover art as ``(bytes, mime)``; cached by the ingest worker.
    cover: tuple[bytes, str] | None = None

    @property
    def word_count(self) -> int:
        return sum(len(c.text.split()) for c in self.chapters)


def detect_format(filename: str, content: bytes) -> str:
    suffix = PurePosixPath(filename.lower()).suffix
    if suffix in {".mobi", ".azw", ".azw3"}:
        raise InvalidInput(f"{suffix} is not supported yet. Convert to EPUB or TXT.")
    if suffix in {".epub", ".docx"} and content[:4] != b"PK\x03\x04":
        raise InvalidInput(f"file is not a valid {suffix} archive")
    if suffix == ".pdf" and not content.startswith(b"%PDF-"):
        raise InvalidInput("file is not a PDF (missing %PDF- magic bytes)")
    if content[:4] == b"PK\x03\x04" and suffix not in {".epub", ".docx"}:
        raise InvalidInput(f"a ZIP archive is not a valid {suffix or 'book'}")
    if suffix == ".epub":
        return "epub"
    if suffix == ".docx":
        return "docx"
    if suffix == ".pdf":
        return "pdf"
    if suffix in {".txt", ".md", ".markdown"}:
        return "text"
    if suffix in {".html", ".htm", ".xhtml"}:
        return "html"
    raise InvalidInput(f"unsupported format: {suffix or 'unknown'}")


def parse(filename: str, content: bytes, language: str = "en",
          structure_resolver=None) -> ParsedBook:
    fmt = detect_format(filename, content)
    if fmt == "epub":
        return parse_epub(content, language)
    if fmt == "docx":
        return parse_docx(content, language, structure_resolver=structure_resolver)
    if fmt == "pdf":
        return parse_pdf(content, language, structure_resolver=structure_resolver)
    text = content.decode("utf-8", errors="replace")
    if fmt == "html":
        text = html_to_text(text)
    elif PurePosixPath(filename.lower()).suffix in {".md", ".markdown"}:
        text = markdown_to_text(text)
    return ParsedBook(title=None, language=language,
                      chapters=split_chapters(normalise_text(text),
                                              structure_resolver=structure_resolver))


# ---------------------------------------------------------------- metadata preview

@dataclass(frozen=True)
class BookMetadata:
    """Best-effort metadata read before an upload is stored.

    The upload form shows these values for confirmation; the client sends back whatever
    the user accepts, so ingest never has to overwrite a confirmed field.
    """

    title: str | None = None
    author: str | None = None
    description: str | None = None
    language: str | None = None
    cover: tuple[bytes, str] | None = None


def extract_metadata(filename: str, content: bytes,
                     language: str = "en") -> BookMetadata:
    """Document metadata without splitting chapters (cheap enough for a preview)."""
    fmt = detect_format(filename, content)
    if fmt == "epub":
        return _epub_metadata(content, language)
    if fmt == "docx":
        return _docx_metadata(content, language)
    if fmt == "pdf":
        return _pdf_metadata(content, language)
    text = content.decode("utf-8", errors="replace")
    if fmt == "html":
        return _html_metadata(text, language)
    return _text_metadata(filename, text, language)


def _epub_metadata(content: bytes, language: str) -> BookMetadata:
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile as exc:
        raise InvalidInput("not a valid EPUB archive") from exc
    infos = archive.infolist()
    if len(infos) > MAX_EPUB_ENTRIES:
        raise InvalidInput("EPUB archive has too many entries")
    if sum(info.file_size for info in infos) > MAX_EPUB_UNCOMPRESSED:
        raise InvalidInput("EPUB archive expands beyond the size cap")
    names = set(archive.namelist())
    if "META-INF/container.xml" not in names:
        raise InvalidInput("EPUB is missing META-INF/container.xml")
    container = ET.fromstring(archive.read("META-INF/container.xml"))
    rootfile = _first_attr(container, "rootfile", "full-path")
    if not rootfile or rootfile not in names:
        raise InvalidInput("EPUB package document not found")
    opf = ET.fromstring(archive.read(rootfile))
    ns = {"opf": "http://www.idpf.org/2007/opf"}
    base = PurePosixPath(rootfile).parent
    manifest: dict[str, str] = {}
    media_type: dict[str, str] = {}
    for item in opf.findall(".//opf:manifest/opf:item", ns):
        iid, href = item.get("id"), item.get("href")
        if iid and href:
            manifest[iid] = str(base / href) if base.name else href
            media_type[iid] = item.get("media-type", "")
    return BookMetadata(
        title=_metadata_value(opf, "title") or None,
        author=_metadata_value(opf, "creator") or None,
        description=_metadata_value(opf, "description") or None,
        language=language_code(_metadata_value(opf, "language")) or language,
        cover=_epub_cover(archive, opf, ns, manifest, media_type, names),
    )


_DOCX_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
              ".gif": "image/gif", ".webp": "image/webp"}


def _docx_cover(archive: zipfile.ZipFile) -> tuple[bytes, str] | None:
    """First embedded image in a DOCX, capped; most covers live in word/media."""
    for info in archive.infolist():
        if not info.filename.startswith("word/media/"):
            continue
        mime = _DOCX_MIME.get(PurePosixPath(info.filename).suffix.lower())
        if not mime or info.file_size > COVER_MAX_BYTES:
            continue
        try:
            data = archive.read(info.filename)
        except (KeyError, zipfile.BadZipFile):
            continue
        if data:
            return data, mime
    return None


def _docx_metadata(content: bytes, language: str) -> BookMetadata:
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile as exc:
        raise InvalidInput("not a valid DOCX archive") from exc
    if "word/document.xml" not in archive.namelist():
        raise InvalidInput("DOCX is missing word/document.xml")
    title = author = description = None
    if "docProps/core.xml" in archive.namelist():
        try:
            root = ET.fromstring(archive.read("docProps/core.xml"))
        except ET.ParseError:
            root = None
        if root is not None:
            dc = "{http://purl.org/dc/elements/1.1/}"
            title = (root.findtext(f"{dc}title") or "").strip() or None
            author = (root.findtext(f"{dc}creator") or "").strip() or None
            description = (root.findtext(f"{dc}description") or "").strip() or None
            language = (root.findtext(f"{dc}language") or "").strip() or language
    return BookMetadata(title=title, author=author, description=description,
                        language=language, cover=_docx_cover(archive))


def _html_metadata(text: str, language: str) -> BookMetadata:
    title_match = re.search(r"<title[^>]*>(.*?)</title>", text, re.IGNORECASE | re.DOTALL)
    title = html.unescape(title_match.group(1)).strip() if title_match else None
    language = detect_document_language(html_to_text(text), language)

    def meta(name: str) -> str | None:
        for pattern in (
            rf'<meta[^>]+name=["\']{name}["\'][^>]*content=["\']([^"\']*)["\']',
            rf'<meta[^>]+content=["\']([^"\']*)["\'][^>]*name=["\']{name}["\']',
        ):
            match = re.search(pattern, text, re.IGNORECASE)
            if match:
                return html.unescape(match.group(1)).strip() or None
        return None

    return BookMetadata(title=title or None, author=meta("author"),
                        description=meta("description"), language=language)


def _text_metadata(filename: str, text: str, language: str) -> BookMetadata:
    title = None
    if PurePosixPath(filename.lower()).suffix in {".md", ".markdown"}:
        match = re.search(r"^\s*#\s+(.+)$", text, re.MULTILINE)
        title = match.group(1).strip() if match else None
        text = markdown_to_text(text)
    return BookMetadata(title=title,
                        language=detect_document_language(text, language))


_PDF_STRING = rb"(\((?:\\.|[^\\()])*\)|<[0-9A-Fa-f\s]+>)"
_PDF_INFO = {
    field: re.compile(rb"/" + field + rb"\s*" + _PDF_STRING)
    for field in (b"Title", b"Author", b"Subject")
}


def _pdf_string(raw: bytes) -> str:
    raw = raw.strip()
    if raw.startswith(b"<"):
        digits = re.sub(rb"\s+", b"", raw[1:-1])
        if len(digits) % 2:
            digits += b"0"
        try:
            data = bytes.fromhex(digits.decode("ascii"))
        except (ValueError, UnicodeDecodeError):
            return ""
    else:
        data = raw[1:-1]
        data = re.sub(rb"\\([nrtbf()\\])", lambda m: {
            b"n": b"\n", b"r": b"\r", b"t": b"\t", b"b": b"\b", b"f": b"\f",
        }.get(m.group(1), m.group(1)), data)
    if data.startswith(b"\xfe\xff"):
        return data[2:].decode("utf-16-be", "replace").strip()
    return data.decode("utf-8", "replace").strip()


def _pdf_metadata(content: bytes, language: str) -> BookMetadata:
    def field(name: bytes) -> str | None:
        match = _PDF_INFO[name].search(content)
        return (_pdf_string(match.group(1)) or None) if match else None

    return BookMetadata(title=field(b"Title"), author=field(b"Author"),
                        description=field(b"Subject"), language=language,
                        cover=_pdf_cover(content))


def _pdf_cover(content: bytes) -> tuple[bytes, str] | None:
    """Render page 1 with poppler when available; a missing cover is never fatal."""
    exe = shutil.which("pdftoppm")
    if not exe:
        return None
    with tempfile.TemporaryDirectory() as tmp:
        prefix = f"{tmp}/cover"
        try:
            proc = subprocess.run(
                [exe, "-f", "1", "-l", "1", "-png", "-r", "80", "-singlefile", "-", prefix],
                input=content, capture_output=True, timeout=PDFTOTEXT_TIMEOUT_S)
        except (OSError, subprocess.SubprocessError):
            return None
        target = f"{prefix}.png"
        if proc.returncode != 0:
            return None
        try:
            with open(target, "rb") as handle:
                data = handle.read(COVER_MAX_BYTES + 1)
        except OSError:
            return None
    if not data or len(data) > COVER_MAX_BYTES:
        return None
    return data, "image/png"


# ---------------------------------------------------------------- text

def strip_gutenberg(text: str) -> str:
    start = _GUTENBERG_START.search(text)
    if start:
        text = text[start.end():]
    end = _GUTENBERG_END.search(text)
    if end:
        text = text[:end.start()]
    return text


def normalise(text: str) -> str:
    text = normalise_text(text)
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)        # de-hyphenate line breaks
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


_NUMERAL = re.compile(r"^[IVXLCDM0-9]{1,7}$", re.I)
_HEADING_NUMERAL = re.compile(
    rf"^(?:{_HEADING_WORDS})\.?\s+[IVXLCDM0-9ivxlcdm]{{1,7}}$", re.I)


def is_heading(line: str) -> bool:
    stripped = line.strip()
    if _CJK_HEADING.match(stripped):
        return len(stripped) <= 70 and not stripped.endswith((".", "。"))
    roman = _ROMAN_HEADING.match(stripped)
    if roman and _ROMAN_VALID.match(roman.group(1)):
        return True
    if _HEADING.match(stripped):
        # "Part of me gets the feeling she made me wait on purpose, like a" is prose,
        # not a heading: heading labels are short and do not end like a sentence.
        # An all-caps chapter title is a label even when it is long ("CHAPTER I.
        # TREATS OF THE PLACE WHERE OLIVER TWIST WAS BORN ...").
        words = stripped.split()
        all_caps = stripped.upper() == stripped and any(ch.isalpha() for ch in stripped)
        # "CHAPTER VI: The Reverend Arthur Beebe, ..." is a real, very long heading.
        # A numbered label may carry a long title; everything else stays short.
        numbered_label = bool(re.match(
            rf"^(?:{_HEADING_WORDS})\.?\s+[IVXLCDM0-9]{{1,7}}\b", stripped, re.I))
        max_len = 400 if numbered_label else (160 if all_caps else 70)
        max_words = 60 if numbered_label else (30 if all_caps else 10)
        if len(stripped) > max_len or len(words) > max_words:
            return False
        first = words[0].strip(".,;:")
        # "letter had she entertained a hope" starts with a heading word but is a
        # wrapped prose line: a label is capitalised or carries a numeral next.
        if not first[:1].isupper() and not (
                len(words) > 1 and _NUMERAL.match(words[1].strip(".,;:"))):
            return False
        if not stripped.endswith((".", ",", ";", ":", "!", "?")):
            return True
        if numbered_label and (all_caps or stripped.endswith(("!", "?"))
                               or re.match(rf"^(?:{_HEADING_WORDS})\.?\s+"
                                           rf"[IVXLCDM0-9]{{1,7}}\s*[:.\-–—]",
                                           stripped, re.I)):
            # "CHAPTER XI. Who Stole the Tarts?" is a title, not a sentence; a long
            # all-caps label may also end on a comma from a wrapped OCR line; and a
            # numbered label followed by ": " or ". " introduces a title.
            return True
        # OCR keeps sentence punctuation on real labels ("CHAPTER IX,"): accept only
        # the keyword + numeral shape, never a sentence.
        return bool(_HEADING_NUMERAL.match(stripped.rstrip(".,;:")))
    m = _ALL_CAPS.match(stripped)
    if m and len(stripped) <= 59 and not stripped.endswith("."):
        # Reject all-caps sentences: headings rarely contain more than six words.
        return len(stripped.split()) <= 6
    return False


_ROMAN = re.compile(r"\b[IVXLCDM]{1,7}\b")
_ROMAN_TOKEN = re.compile(r"\b([ivxlcdm]{1,7})\b", re.I)
_ROMAN_VALID = re.compile(
    r"^M{0,4}(CM|CD|D?C{0,3})(XC|XL|L?X{0,3})(IX|IV|V?I{0,3})$")
_HEADING_LEAD = re.compile(rf"^(?:{_HEADING_WORDS})\b", re.I)


def _canonical_heading(line: str) -> bool:
    """A chapter-like heading: a heading word at the start of a real heading line."""
    stripped = line.strip()
    return bool(_HEADING_LEAD.match(stripped)) and is_heading(stripped)


def display_title(raw: str) -> str:
    """``CHAPTER IV`` → ``Chapter IV``; leave mixed-case titles untouched."""
    title = raw.strip()
    # OCR sometimes leaves the closing bracket of a printed marginal note.
    title = re.sub(r"\.\]$", ".", title)
    if not title.isupper():
        return title
    title = title.title()
    # ``str.title`` capitalises after an apostrophe ("Marley'S"); fix possessives
    # without touching names such as D'Artagnan.
    title = re.sub(r"'S\b", "'s", title)
    if not _HEADING_LEAD.match(title):
        return title
    def _numeral(match: re.Match[str]) -> str:
        token = match.group(1)
        upper = token.upper()
        return upper if _ROMAN_VALID.match(upper) else token
    return _ROMAN_TOKEN.sub(_numeral, title)


def split_chapters(text: str, structure_resolver=None) -> list[Chapter]:
    """Split a document into chapters.

    ``structure_resolver`` is an optional callable ``(text) -> list[Chapter] | None``
    supplied by the caller (the worker wires it to the LLM outline planner). It runs
    only when the rule split looks suspicious, and its answer is validated by the
    caller-side planner; any failure keeps the deterministic result.
    """
    text = strip_known_boilerplate(strip_gutenberg(normalise(text)))
    if not text:
        raise InvalidInput("document is empty")
    chapters = _split_normalized(text)
    if structure_resolver is not None:
        try:
            if needs_structure_review(chapters, text):
                planned = structure_resolver(text)
                if planned:
                    return planned
        except Paused:
            raise
        except Exception:
            log.info("structure planner failed; keeping the rule split", exc_info=True)
    return chapters


def _split_normalized(text: str) -> list[Chapter]:
    lines = text.split("\n")
    front = front_matter_end(lines, is_heading=is_heading,
                             is_canonical=_canonical_heading)
    if front.start > 0:
        log.info("front matter trimmed: %d of %d words dropped (%s)",
                 front.dropped_words, front.total_words, front.reason)
        lines = lines[front.start:]
        text = "\n".join(lines)

    # Page furniture stays in the text for the per-chapter cleanup (which records
    # it in the diff log); here it is only ignored when looking for headings.
    furniture = page_furniture_lines(lines)
    marks: list[tuple[int, str]] = []
    for i, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or i in furniture or not is_heading(stripped):
            continue
        # A heading sits at a paragraph boundary: start of file, after a blank line,
        # or after page furniture such as a running head or a page number.
        # Without this, "Chapter IV" inside a sentence becomes a spurious split.
        if i != 0 and lines[i - 1].strip() and (i - 1) not in furniture:
            continue
        # An ALL-CAPS line immediately after a chapter heading is usually a subtitle or a
        # POV label ("ONE WEEK AGO", "THE DIAMOND"), not a chapter of its own. Keep real
        # headings such as "PART TWO" / "CHAPTER I" (they carry a heading keyword).
        if (_ALL_CAPS.match(stripped) and not _HEADING.match(stripped)
                and not _ROMAN_HEADING.match(stripped)
                and marks and i - marks[-1][0] <= 5):
            continue
        marks.append((i, stripped))

    # Too many "headings" means we are matching chapter references inside prose.
    # One or two headings are common (short stories, novellas), so the bar is low.
    plausible = 1 <= len(marks) <= max(400, len(text.split()) // 150)
    if plausible:
        chapters: list[Chapter] = []
        for idx, (line_no, title) in enumerate(marks):
            end = marks[idx + 1][0] if idx + 1 < len(marks) else len(lines)
            body = "\n".join(lines[line_no + 1:end]).strip()
            if len(body.split()) >= 12:
                chapters.append(Chapter(title=display_title(title), text=body,
                                        confidence=0.8))
        # Scans often turn the title page and colophon into "chapters". Once there
        # are real ones, drop fragments that are tiny next to the median and carry
        # no heading keyword (a short PROLOGUE or "Chapter I" is kept).
        if len(chapters) >= 3:
            sizes = sorted(len(chapter.text.split()) for chapter in chapters)
            floor = max(12, int(sizes[len(sizes) // 2] * 0.05))
            chapters = [chapter for chapter in chapters
                        if len(chapter.text.split()) >= floor
                        or _HEADING_LEAD.match(chapter.title)]
        # Reject the split if it lost most of the book: a stray heading in the front
        # matter must not silently discard the body text.
        covered = sum(len(c.text.split()) for c in chapters)
        if chapters and covered >= 0.5 * len(text.split()):
            return _apply_structure_hints(chapters)

    # No reliable structure: chunk on paragraph boundaries at ~4,000 words.
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    chunks: list[Chapter] = []
    buf: list[str] = []
    words = 0
    for para in paragraphs:
        buf.append(para)
        words += len(para.split())
        if words >= 4000:
            chunks.append(Chapter(title=f"Part {len(chunks) + 1}",
                                  text="\n\n".join(buf), confidence=0.3))
            buf, words = [], 0
    if buf:
        chunks.append(Chapter(title=f"Part {len(chunks) + 1}",
                              text="\n\n".join(buf), confidence=0.3))
    if not chunks:
        raise InvalidInput("no readable text found")
    return _apply_structure_hints(chunks)


# ---------------------------------------------------------------- structure hints

_GENERIC_TITLE = re.compile(
    rf"^(?:{_HEADING_WORDS})\b", re.I)
_TITLE_WORD = re.compile(r"^[A-Z][A-Za-z'’\-]*$")
_ALLCAPS_LABEL = re.compile(r"^\s*([A-Z][A-Z0-9 '’\-]{2,40})\s*$")
_PART_TITLE = re.compile(r"^(part|book|act|volume)\b", re.I)


def _title_word(token: str) -> bool:
    token = token.strip(".,;:!?\"'“”")
    return bool(token) and bool(_TITLE_WORD.match(token))


def _opening_prefixes(text: str) -> list[str]:
    """Title-case prefixes at the start of a chapter that look like a merged POV label.

    ``"The Diamond Smell, the first of my senses"`` yields ``["The Diamond"]``: the prefix
    is Title Case, and the remainder still starts a sentence. This is derived from the
    document, never from a list of known labels.
    """
    first = text.strip().split("\n", 1)[0].strip()
    tokens = first.split()
    out: list[str] = []
    # A label on its own line ("The Diamond\n\nSmell, ..."): short, Title Case, and not a
    # real heading. The repeated-prefix count below decides whether it is a label.
    lines = [line.strip() for line in text.strip().split("\n") if line.strip()]
    if (len(lines) > 1 and 1 <= len(tokens) <= 4
            and all(_title_word(word) for word in tokens)
            and not first.endswith((".", ",", ";", ":", "!", "?"))
            and not is_heading(first)):
        out.append(" ".join(word.strip(".,;:!?\"'“”") for word in tokens))
    for count in range(2, min(4, len(tokens) - 1) + 1):
        words, rest = tokens[:count], tokens[count:]
        if not rest or not rest[0][:1].isupper():
            continue
        if all(_title_word(word) for word in words):
            out.append(" ".join(word.strip(".,;:!?\"'“”") for word in words))
    return out


def _strip_prefix(text: str, prefix: str) -> str:
    """Remove a repeated POV label from the start of a chapter.

    A label on its own line is removed as a whole line, regardless of how the next line
    starts. PDF extraction often drops the first letter of that line (drop caps), so the
    old "remainder must start with a capital" guard left the label in the body: it then
    became a spoken heading and the chapter lost its POV label.
    """
    stripped = text.lstrip()
    if not stripped.casefold().startswith(prefix.casefold()):
        return text
    remainder = stripped[len(prefix):]
    tail = remainder.lstrip(" \t")
    if tail.startswith(("\n", "\r")):
        rest = tail.lstrip("\r\n \t")
        return rest if rest else text
    remainder = remainder.lstrip(" \t\r\n,;:—-")
    return remainder if remainder[:1].isupper() else text


def _apply_structure_hints(chapters: list[Chapter]) -> list[Chapter]:
    """Attach POV labels/parts and remove labels that would otherwise be read aloud.

    Two document signals are used, both frequency/shape based:
      - a repeated Title-Case prefix at the start of several chapters (PDF text often
        merges the label into the first body sentence);
      - a short all-caps subtitle line after a heading.
    """
    if not chapters:
        return chapters
    total = len(chapters)
    counts: dict[str, int] = {}
    for chapter in chapters:
        for prefix in _opening_prefixes(chapter.text):
            counts[prefix] = counts.get(prefix, 0) + 1
    minimum = max(2, int(0.12 * total) + 1)
    candidates = sorted(
        (prefix for prefix, count in counts.items()
         if minimum <= count < total and count <= 0.9 * total),
        key=lambda prefix: (-len(prefix.split()), -counts[prefix]))
    labels: list[str] = []
    for prefix in candidates:
        if any(prefix.startswith(other + " ") or other.startswith(prefix + " ")
               for other in labels):
            continue
        labels.append(prefix)

    repeated_titles: dict[str, int] = {}
    for chapter in chapters:
        if not _GENERIC_TITLE.match(chapter.title):
            repeated_titles[chapter.title] = repeated_titles.get(chapter.title, 0) + 1
    title_labels = {title for title, count in repeated_titles.items()
                    if count >= minimum and count < total}

    out: list[Chapter] = []
    for chapter in chapters:
        text, label, source = chapter.text, chapter.pov_label, chapter.structure_source
        if not label:
            for prefix in labels:
                stripped = _strip_prefix(text, prefix)
                if stripped is not text:
                    text, label, source = stripped, prefix, "prefix"
                    break
        if not label:
            first_line = text.strip().split("\n", 1)[0].strip()
            match = _ALLCAPS_LABEL.match(first_line)
            if match and len(match.group(1).split()) >= 2 and not is_heading(first_line):
                rest = text.strip()[len(first_line):].lstrip()
                if rest:
                    text, label, source = rest, display_title(first_line), "subtitle"
        if not label and chapter.title in title_labels:
            label, source = chapter.title, "title"
        part = chapter.part
        if not part and _PART_TITLE.match(chapter.title):
            part = chapter.title
        out.append(Chapter(title=chapter.title, text=text, confidence=chapter.confidence,
                           pov_label=label, part=part,
                           structure_source=source or chapter.structure_source))
    return out


# ---------------------------------------------------------------- html

class _TextExtractor(HTMLParser):
    BLOCK = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6",
             "blockquote", "section", "article", "tr", "td"}
    SKIP = {"script", "style", "head"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip_depth += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip_depth:
            self._skip_depth -= 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip_depth:
            self.parts.append(data)


def html_to_text(markup: str) -> str:
    parser = _TextExtractor()
    parser.feed(markup)
    return html.unescape("".join(parser.parts))


_ATX_HEADING = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+(.*?)[ \t#]*$", re.MULTILINE)
_MD_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_MD_EMPHASIS = re.compile(r"(\*\*|__|\*|_|`)([^*_`\n]+)\1")


def markdown_to_text(text: str) -> str:
    """Plain text from Markdown, keeping heading lines recognisable to ``split_chapters``."""
    text = re.sub(r"^[ \t]{0,3}([-*_][ \t]*){3,}$", "", text, flags=re.MULTILINE)
    text = _ATX_HEADING.sub(lambda match: match.group(1).strip(), text)
    text = re.sub(r"^[ \t]{0,3}>[ \t]?", "", text, flags=re.MULTILINE)
    text = _MD_LINK.sub(lambda match: match.group(1), text)
    text = _MD_EMPHASIS.sub(lambda match: match.group(2), text)
    return text


# ---------------------------------------------------------------- epub

# Decompression caps: the source file is ≤25 MB, but a crafted archive may
# expand far beyond that (the "zip bomb" class). Enforced on parse.
MAX_EPUB_ENTRIES = 2000
MAX_EPUB_UNCOMPRESSED = 32 * 1024 * 1024


def parse_epub(content: bytes, language: str = "en") -> ParsedBook:
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile as exc:
        raise InvalidInput("not a valid EPUB archive") from exc

    infos = archive.infolist()
    if len(infos) > MAX_EPUB_ENTRIES:
        raise InvalidInput("EPUB archive has too many entries")
    if sum(info.file_size for info in infos) > MAX_EPUB_UNCOMPRESSED:
        raise InvalidInput("EPUB archive expands beyond the size cap")

    names = set(archive.namelist())
    if "META-INF/container.xml" not in names:
        raise InvalidInput("EPUB is missing META-INF/container.xml")
    container = ET.fromstring(archive.read("META-INF/container.xml"))
    rootfile = _first_attr(container, "rootfile", "full-path")
    if not rootfile or rootfile not in names:
        raise InvalidInput("EPUB package document not found")

    opf = ET.fromstring(archive.read(rootfile))
    ns = {"opf": "http://www.idpf.org/2007/opf"}
    title = _metadata_value(opf, "title") or None
    embedded_language = language_code(_metadata_value(opf, "language"))
    base = PurePosixPath(rootfile).parent

    manifest: dict[str, str] = {}
    media_type: dict[str, str] = {}
    for item in opf.findall(".//opf:manifest/opf:item", ns):
        iid, href = item.get("id"), item.get("href")
        if iid and href:
            manifest[iid] = str(base / href) if base.name else href
            media_type[iid] = item.get("media-type", "")

    chapters: list[Chapter] = []
    for ref in opf.findall(".//opf:spine/opf:itemref", ns):
        iid = ref.get("idref")
        path = manifest.get(iid) if iid else None
        if not path or path not in names:
            continue
        if "html" not in media_type.get(iid, "html"):
            continue
        text = normalise(html_to_text(archive.read(path).decode("utf-8", "replace")))
        if len(text.split()) < 40:
            continue
        heading = _first_heading(archive.read(path).decode("utf-8", "replace"))
        chapters.append(Chapter(title=heading or f"Chapter {len(chapters) + 1}", text=text))

    if not chapters:
        raise InvalidInput("EPUB contains no readable chapters")
    return ParsedBook(title=title, language=embedded_language or language,
                      chapters=_apply_structure_hints(chapters),
                      cover=_epub_cover(archive, opf, ns, manifest, media_type, names))


COVER_EXT = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
}
COVER_MAX_BYTES = 8 * 1024 * 1024


def _epub_cover(archive: zipfile.ZipFile, opf, ns: dict, manifest: dict[str, str],
                media_type: dict[str, str], names: set[str]) -> tuple[bytes, str] | None:
    """Best-effort embedded cover: EPUB 2 ``meta name=cover`` or EPUB 3 properties."""
    items = opf.findall(".//opf:manifest/opf:item", ns)
    cover_id = None
    for meta in opf.findall(".//opf:metadata/opf:meta", ns):
        if (meta.get("name") or "").strip().lower() == "cover":
            cover_id = (meta.get("content") or "").strip()
            break

    item = None
    if cover_id:
        item = next((i for i in items if i.get("id") == cover_id), None)
    if item is None:
        item = next((i for i in items
                     if "cover-image" in (i.get("properties") or "")), None)
    if item is None:
        item = next((i for i in items
                     if (i.get("media-type") or "").startswith("image/")
                     and "cover" in f"{i.get('id', '')} {i.get('href', '')}".lower()),
                    None)
    if item is None:
        return None

    iid, href = item.get("id"), item.get("href")
    if not iid or not href:
        return None
    path = manifest.get(iid)
    if path is None or path not in names:
        return None
    info = archive.getinfo(path)
    if info.file_size <= 0 or info.file_size > COVER_MAX_BYTES:
        return None

    mime = (media_type.get(iid) or "").split(";", 1)[0].strip().lower()
    if mime not in COVER_EXT:
        suffix = PurePosixPath(path.lower()).suffix
        mime = next((m for m, ext in _COVER_EXT.items() if ext == suffix), "")
    if mime not in COVER_EXT:
        return None
    try:
        data = archive.read(path)
    except (KeyError, OSError, zipfile.BadZipFile):
        return None
    return (data, mime) if data else None


def _first_attr(tree, tag: str, attr: str) -> str | None:
    for element in tree.iter():
        if element.tag.endswith(tag) and element.get(attr):
            return element.get(attr)
    return None


def _text(element) -> str:
    if element is None:
        return ""
    return "".join(element.itertext()).strip()


def _metadata_value(opf, name: str) -> str:
    """Read a package-metadata field regardless of its namespace.

    EPUB 2/3 put ``title`` and ``language`` under the Dublin Core namespace
    (``dc:title``, ``dc:language``), not the OPF default namespace. Matching by local
    name keeps both real EPUBs and the minimal test fixtures working.
    """
    for element in opf.iter():
        local = element.tag.rsplit("}", 1)[-1].lower()
        if local == name:
            value = _text(element)
            if value:
                return value
    return ""


def _first_heading(markup: str) -> str | None:
    m = re.search(r"<h[12][^>]*>(.*?)</h[12]>", markup, re.I | re.S)
    if not m:
        return None
    text = re.sub(r"<[^>]+>", "", m.group(1))
    return html.unescape(text).strip()[:200] or None


# ---------------------------------------------------------------- docx

def parse_docx(content: bytes, language: str = "en", structure_resolver=None) -> ParsedBook:
    """Minimal DOCX reader (stdlib): paragraphs from ``word/document.xml``.

    Style-based headings are emitted as uppercased lines so ``split_chapters`` can see
    them as chapter marks (all-caps short lines are chapter headings).
    """
    from xml.etree import ElementTree as ET
    NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile as exc:
        raise InvalidInput("not a valid DOCX archive") from exc
    if "word/document.xml" not in archive.namelist():
        raise InvalidInput("DOCX is missing word/document.xml")
    try:
        root = ET.fromstring(archive.read("word/document.xml"))
    except ET.ParseError as exc:
        raise InvalidInput("DOCX has an invalid document.xml") from exc

    body = root.find(f"{NS}body")
    if body is None:
        body = root
    lines: list[str] = []
    for para in body.iter(f"{NS}p"):
        parts: list[str] = []
        for node in para.iter():
            if node.tag == f"{NS}t":
                parts.append(node.text or "")
            elif node.tag == f"{NS}tab":
                parts.append("\t")
            elif node.tag in (f"{NS}br", f"{NS}cr"):
                parts.append("\n")
        text = "".join(parts).strip()
        if not text:
            continue
        style = ""
        pstyle = para.find(f"{NS}pPr/{NS}pStyle")
        if pstyle is not None and pstyle.get("val"):
            style = pstyle.get("val") or ""
        if style.lower().startswith("heading"):
            lines.append(text.upper())
        else:
            lines.append(text)
    return ParsedBook(title=None, language=language,
                      chapters=split_chapters("\n\n".join(lines),
                                              structure_resolver=structure_resolver),
                      cover=_docx_cover(archive))


# ---------------------------------------------------------------- pdf

MAX_PDF_PAGES = 5000
MAX_PDF_UNCOMPRESSED = 64 * 1024 * 1024
# A single page-content stream that decompresses beyond this is not text we can use.
MAX_PDF_STREAM = 16 * 1024 * 1024
MAX_PDF_TEXT_BYTES = 32 * 1024 * 1024
PDFTOTEXT_TIMEOUT_S = 120

_PDF_STREAM_RE = re.compile(rb"stream\r?\n(.*?)\r?\nendstream", re.DOTALL)
_PDF_STRING_RE = re.compile(rb"\((?:\\.|[^\\()])*\)", re.DOTALL)
_PDF_LINE_OP_RE = re.compile(rb"(?:Td|TD|Tm|T\*)\b")
_PDF_ESCAPES = {b"n": "\n", b"r": "\r", b"t": "\t", b"b": "\b", b"f": "\f"}
# Images dominate the decompressed size of real-world PDFs and contain no book text.
_PDF_IMAGE_RE = re.compile(rb"/Subtype\s*/Image\b")
_PDF_NON_TEXT_FILTER_RE = re.compile(
    rb"/(?:DCTDecode|JPXDecode|CCITTFaxDecode|JBIG2Decode|RunLengthDecode)\b")

# Layout noise that must never reach the TTS: watermarks/domains, page numbers in the
# header/footer, and running heads repeated on most pages.
_DOMAIN_LINE = re.compile(
    r"^\s*(?:https?://\S+|www\.\S+|\S+\.(?:com|net|org|info|io|co|me|ly|pdf))\s*$",
    re.IGNORECASE)
_PAGE_NUMBER_LINE = re.compile(r"^\s*\d{1,4}\s*$")
_SENTENCE_END = (".", ",", ";", ":", "!", "?")
_DROP_CAP_LINE = re.compile(r"^[A-Za-z]$")


def parse_pdf(content: bytes, language: str = "en", structure_resolver=None) -> ParsedBook:
    """Extract PDF text, preferring poppler (CID/hex fonts) over the stdlib reader.

    ``pdftotext`` reads the embedded text layer of a real digital PDF in ~1 s for a
    whole book. The stdlib reader remains as a no-poppler fallback. When neither finds
    usable text the caller falls back to OCR for scanned books.
    """
    pages = _pdftotext_pages(content)
    if pages:
        pages = _clean_pdf_pages(pages)
        text_pages = sum(1 for page in pages if len(page.split()) >= 5)
        # A handful of text pages in a scan is just a cover/copyright page. Treat the
        # book as scanned so the caller can OCR the body instead of shipping fragments.
        if text_pages < max(1, int(0.3 * len(pages))):
            raise InvalidInput(_NO_PDF_TEXT)
        return ParsedBook(title=None, language=language,
                          chapters=split_chapters("\n\n".join(pages),
                                                  structure_resolver=structure_resolver),
                          cover=_pdf_cover(content))

    pages = _pdf_page_texts(content)
    if not pages:
        raise InvalidInput(_NO_PDF_TEXT)
    return ParsedBook(title=None, language=language,
                      chapters=split_chapters("\n\n".join(pages),
                                              structure_resolver=structure_resolver),
                      cover=_pdf_cover(content))


_NO_PDF_TEXT = ("no readable text found in PDF; install poppler and tesseract for "
                "scanned-page OCR, or convert the scan to an image-free PDF")


def _pdftotext_pages(content: bytes) -> list[str] | None:
    """Page texts via poppler's ``pdftotext``; None when unavailable or unusable."""
    exe = shutil.which("pdftotext")
    if not exe:
        return None
    try:
        proc = subprocess.run([exe, "-enc", "UTF-8", "-", "-"], input=content,
                              capture_output=True, timeout=PDFTOTEXT_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout or len(proc.stdout) > MAX_PDF_TEXT_BYTES:
        return None
    pages = proc.stdout.decode("utf-8", errors="replace").split("\f")
    while pages and not pages[-1].strip():
        pages.pop()
    return pages or None


def _clean_pdf_pages(pages: list[str]) -> list[str]:
    """Strip layout noise and repair drop caps; all rules are layout/frequency based."""
    total = max(1, len(pages))
    frequency: dict[str, int] = {}
    for page in pages:
        for line in {l.strip() for l in page.splitlines() if l.strip()}:
            frequency[line] = frequency.get(line, 0) + 1

    cleaned: list[str] = []
    for page in pages:
        lines = page.splitlines()
        nonempty = [i for i, line in enumerate(lines) if line.strip()]
        # Running heads/footers live at the page edges; body lines are never dropped
        # just because a sentence repeats elsewhere in the book.
        edges = set(nonempty[:2] + nonempty[-2:])
        kept: list[str] = []
        for i, line in enumerate(lines):
            stripped = line.strip()
            if not stripped:
                kept.append("")
                continue
            if _DOMAIN_LINE.match(stripped):
                continue
            if _PAGE_NUMBER_LINE.match(stripped) and i in edges:
                continue
            if (i in edges and 4 <= len(stripped) <= 60
                    and frequency.get(stripped, 0) >= 0.25 * total
                    and not stripped.endswith(_SENTENCE_END)):
                continue
            kept.append(line)
        cleaned.append(_join_drop_caps(kept))
    return cleaned


def _join_drop_caps(lines: list[str]) -> str:
    """``S`` / blank / ``mell,`` → ``Smell,`` (drop caps survive PDF extraction)."""
    out: list[str] = []
    i = 0
    while i < len(lines):
        stripped = lines[i].strip()
        if _DROP_CAP_LINE.match(stripped):
            j = i + 1
            while j < len(lines) and not lines[j].strip():
                j += 1
            if j < len(lines) and lines[j][:1].islower():
                out.append(stripped + lines[j].strip())
                i = j + 1
                continue
        out.append(lines[i])
        i += 1
    return "\n".join(out)


def _pdf_page_texts(content: bytes) -> list[str]:
    out: list[str] = []
    total = 0
    for stream in _PDF_STREAM_RE.finditer(content):
        # Look at the stream dictionary: images (and JPEG/JPEG2000/CCITT payloads) are
        # never page text. Skipping them keeps a photo-heavy book under the size cap.
        header = content[max(0, stream.start() - 1024):stream.start()]
        if _PDF_IMAGE_RE.search(header) or _PDF_NON_TEXT_FILTER_RE.search(header):
            continue

        data = stream.group(1)
        try:
            decompressor = zlib.decompressobj()
            data = decompressor.decompress(data, MAX_PDF_STREAM)
            if decompressor.unconsumed_tail:
                # One oversized stream (typically an embedded asset) — not usable text.
                continue
        except zlib.error:
            pass  # raw, uncompressed stream

        total += len(data)
        if total > MAX_PDF_UNCOMPRESSED:
            raise InvalidInput("PDF text expands beyond the size cap")
        text = _pdf_strings(data)
        if text:
            out.append(text)
    if len(out) > MAX_PDF_PAGES:
        raise InvalidInput("PDF has too many pages")
    return out


def _pdf_strings(data: bytes) -> str:
    parts: list[str] = []
    cursor = 0
    for match in _PDF_STRING_RE.finditer(data):
        if _PDF_LINE_OP_RE.search(data[cursor:match.start()]):
            parts.append("\n")
        parts.append(_pdf_unescape(match.group(0)[1:-1]))
        cursor = match.end()
    return "".join(parts)


def _pdf_unescape(raw: bytes) -> str:
    out: list[str] = []
    i = 0
    while i < len(raw):
        if raw[i:i + 1] == b"\\" and i + 1 < len(raw):
            nxt = raw[i + 1:i + 2]
            if nxt in _PDF_ESCAPES:
                out.append(_PDF_ESCAPES[nxt])
            else:
                out.append(nxt.decode("latin-1"))
            i += 2
        else:
            out.append(raw[i:i + 1].decode("latin-1"))
            i += 1
    return "".join(out)

