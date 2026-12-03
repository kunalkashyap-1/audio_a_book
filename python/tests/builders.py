"""Synthetic book files for the ingest/upload tests.

Everything here is generated in memory from text invented for the tests — the same
shape for every supported format, so a smoke test can upload the format end to end.
"""

from __future__ import annotations

import io
import zipfile
import zlib
from xml.etree import ElementTree as ET

PROSE = (
    "The rain had stopped by noon, and the path behind the cottage was soft underfoot. "
    "Elizabeth walked without hurrying, because the morning had already asked enough of her. "
    "Darcy followed at a distance, carrying the folder he had brought from the city. "
    "Neither of them spoke until the orchard came into view, grey and quiet and waiting. "
) * 4


# ---------------------------------------------------------------- text-like


def text_bytes(title: str, chapters: list[tuple[str, str]] | None = None) -> bytes:
    chapters = chapters or parse_default_chapters()
    return ("\n\n".join(f"{heading}\n\n{body}" for heading, body in chapters)).encode()


def markdown_bytes(title: str, chapters: list[tuple[str, str]] | None = None) -> bytes:
    chapters = chapters or parse_default_chapters()
    body = f"# {title}\n\n"
    body += "\n\n".join(f"## {heading}\n\n{text}" for heading, text in chapters)
    return body.encode()


def html_bytes(title: str, chapters: list[tuple[str, str]] | None = None) -> bytes:
    chapters = chapters or parse_default_chapters()
    parts = [
        "<html><head><title>" + title + "</title>"
        "<style>body{color:red}</style><script>alert('x')</script></head><body>",
        f"<h1>{title}</h1>",
    ]
    for heading, text in chapters:
        parts.append(f"<h2>{heading}</h2><p>{text}</p>")
    parts.append("</body></html>")
    return "".join(parts).encode()


# ---------------------------------------------------------------- docx


def docx_bytes(paragraphs: list[tuple[str, str | None]]) -> bytes:
    """Minimal DOCX: ``word/document.xml`` with ``(text, style)`` paragraphs."""
    ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    document = ET.Element(f"{{{ns}}}document")
    body = ET.SubElement(document, f"{{{ns}}}body")
    for text, style in paragraphs:
        paragraph = ET.SubElement(body, f"{{{ns}}}p")
        if style:
            p_pr = ET.SubElement(paragraph, f"{{{ns}}}pPr")
            p_style = ET.SubElement(p_pr, f"{{{ns}}}pStyle")
            p_style.set("val", style)
        run = ET.SubElement(paragraph, f"{{{ns}}}r")
        node = ET.SubElement(run, f"{{{ns}}}t")
        node.text = text
    buffer = io.BytesIO()
    ET.ElementTree(document).write(buffer, encoding="utf-8")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("word/document.xml", buffer.getvalue())
    return out.getvalue()


def docx_book_bytes() -> bytes:
    paragraphs: list[tuple[str, str | None]] = []
    for heading, text in parse_default_chapters():
        paragraphs.append((heading, "Heading1"))
        paragraphs.append((text, None))
    return docx_bytes(paragraphs)


# ---------------------------------------------------------------- pdf


def pdf_bytes(text: str) -> bytes:
    """Minimal one-page text PDF with a Flate-compressed content stream."""
    stream = zlib.compress(f"BT /F1 12 Tf 50 700 Td ({text}) Tj ET".encode())
    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /Contents 4 0 R >>\nendobj\n",
        b"4 0 obj\n<< /Length %d /Filter /FlateDecode >>\nstream\n%s\nendstream\nendobj\n"
        % (len(stream), stream),
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for obj in objects:
        offsets.append(out.tell())
        out.write(obj)
    xref = out.tell()
    out.write(b"xref\n0 %d\n" % (len(objects) + 1))
    out.write(b"0000000000 65535 f \n")
    for offset in offsets:
        out.write(b"%010d 00000 n \n" % offset)
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
              % (len(objects) + 1, xref))
    return out.getvalue()


def pdf_book_bytes() -> bytes:
    chapters = parse_default_chapters()
    return pdf_bytes(" ".join(f"{heading}. {body}" for heading, body in chapters))


# ---------------------------------------------------------------- epub


def epub_bytes(
    title: str,
    chapters: list[tuple[str, str]] | None = None,
    *,
    cover: bytes | None = None,
    cover_mime: str = "image/jpeg",
    language: str | None = None,
) -> bytes:
    chapters = chapters or parse_default_chapters()
    container = (
        '<?xml version="1.0"?>'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        '<rootfiles><rootfile full-path="OEBPS/content.opf" '
        'media-type="application/oebps-package+xml"/></rootfiles></container>'
    )
    manifest = "".join(
        f'<item id="c{i}" href="c{i}.xhtml" media-type="application/xhtml+xml"/>'
        for i in range(1, len(chapters) + 1)
    )
    spine = "".join(f'<itemref idref="c{i}"/>' for i in range(1, len(chapters) + 1))
    cover_meta = ""
    cover_item = ""
    if cover:
        suffix = "png" if cover_mime == "image/png" else "jpg"
        cover_meta = '<meta name="cover" content="cover-image"/>'
        cover_item = (
            f'<item id="cover-image" href="cover.{suffix}" media-type="{cover_mime}" '
            'properties="cover-image"/>'
        )
    language_meta = f"<dc:language>{language}</dc:language>" if language else ""
    opf = (
        '<?xml version="1.0"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" version="2.0">'
        f"<metadata><dc:title>{title}</dc:title>{language_meta}{cover_meta}</metadata>"
        f"<manifest>{manifest}{cover_item}</manifest>"
        f"<spine>{spine}</spine></package>"
    )

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("META-INF/container.xml", container)
        archive.writestr("OEBPS/content.opf", opf)
        for index, (heading, text) in enumerate(chapters, start=1):
            archive.writestr(
                f"OEBPS/c{index}.xhtml",
                f"<html><body><h1>{heading}</h1><p>{text}</p></body></html>",
            )
        if cover:
            suffix = "png" if cover_mime == "image/png" else "jpg"
            archive.writestr(f"OEBPS/cover.{suffix}", cover)
    return buffer.getvalue()


def parse_default_chapters() -> list[tuple[str, str]]:
    return [("Chapter One", PROSE), ("Chapter Two", PROSE)]


# A tiny but structurally valid JPEG payload (not decodable art on purpose).
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"aab-test-cover" * 32 + b"\xff\xd9"
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"aab-test-cover" * 32
