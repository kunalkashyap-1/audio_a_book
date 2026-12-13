from __future__ import annotations

import io
import zipfile

import pytest

from aab_core import InvalidInput
from aab_ingest import (clean_ocr_texts, detect_document_language, detect_format,
                        detect_segment_language, display_title, html_to_text,
                        markdown_to_text, parse, parse_docx, parse_pdf, split_chapters,
                        strip_gutenberg)

SAMPLE = """CHAPTER I

It was a bright cold day in April, and the clocks were striking thirteen. The wind was
sharp and the air was clear, and the town below the hill looked smaller than it had.

CHAPTER II

The road ran north for three miles before it turned, and by then the rain had started.
Nobody spoke for a while, which was unusual, and the silence did most of the talking.
"""


def test_detects_formats(tmp_path) -> None:
    assert detect_format("book.txt", b"hello") == "text"
    assert detect_format("book.md", b"# hi") == "text"
    assert detect_format("book.html", b"<p>hi</p>") == "html"
    assert detect_format("book.epub", b"PK\x03\x04rest") == "epub"
    assert detect_format("book.pdf", b"%PDF-1.7") == "pdf"
    assert detect_format("book.docx", b"PK\x03\x04word") == "docx"
    with pytest.raises(InvalidInput):
        detect_format("book.mobi", b"MZ....")
    with pytest.raises(InvalidInput):
        detect_format("book.epub", b"nope")
    with pytest.raises(InvalidInput):
        detect_format("book.docx", b"not a zip")
    with pytest.raises(InvalidInput):
        detect_format("book.pdf", b"nope")


def test_chapters_from_headings() -> None:
    chapters = split_chapters(SAMPLE)
    assert [c.title for c in chapters] == ["Chapter I", "Chapter II"]
    assert "striking thirteen" in chapters[0].text
    assert "The road ran north" in chapters[1].text


def test_two_chapter_book_is_not_collapsed() -> None:
    """Regression: requiring three headings turned a novella into one blob called "Part 1"."""
    chapters = split_chapters(SAMPLE)
    assert len(chapters) == 2
    assert not chapters[0].title.startswith("Part")


def test_chapter_reference_inside_prose_is_not_a_heading() -> None:
    text = (
        "The letter arrived on a Tuesday, and it said that Chapter IV had been removed by\n"
        "the censor, which annoyed everyone at the office for the rest of the week.\n\n"
        + "More prose follows here, with no heading at all. " * 20
    )
    chapters = split_chapters(text)
    assert len(chapters) == 1
    assert "Chapter IV had been removed" in chapters[0].text


def test_chapter_confidence() -> None:
    chapters = split_chapters(SAMPLE)
    assert all(chapter.confidence == 0.8 for chapter in chapters)
    plain = split_chapters("Just some words here. More words follow.")
    assert plain[0].confidence == 0.3


def _docx_bytes(paragraphs: list[tuple[str, str | None]]) -> bytes:
    """Minimal DOCX archive: ``word/document.xml`` with ``(text, style)`` paragraphs."""
    import zipfile
    from xml.etree import ElementTree as ET
    NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    document = ET.Element(f"{{{NS}}}document")
    body = ET.SubElement(document, f"{{{NS}}}body")
    for text, style in paragraphs:
        paragraph = ET.SubElement(body, f"{{{NS}}}p")
        if style:
            pPr = ET.SubElement(paragraph, f"{{{NS}}}pPr")
            pStyle = ET.SubElement(pPr, f"{{{NS}}}pStyle")
            pStyle.set("val", style)
        run = ET.SubElement(paragraph, f"{{{NS}}}r")
        node = ET.SubElement(run, f"{{{NS}}}t")
        node.text = text
    buffer = io.BytesIO()
    ET.ElementTree(document).write(buffer, encoding="utf-8")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("word/document.xml", buffer.getvalue())
    return out.getvalue()


def test_docx_parse_with_headings() -> None:
    book = parse_docx(_docx_bytes([
        ("CHAPTER ONE", "Heading1"),
        ("It was a bright cold day in April, and the clocks were striking thirteen.", None),
        ("CHAPTER TWO", "Heading1"),
        ("The road ran north for three miles before it turned by the old stone bridge, "
         "where she paused to look back at the town below the hill.", None),
    ]))
    assert [chapter.title for chapter in book.chapters] == ["Chapter One", "Chapter Two"]
    assert all(chapter.confidence == 0.8 for chapter in book.chapters)


def test_docx_parse_plain_text() -> None:
    book = parse_docx(_docx_bytes([("Just some text here. More text.", None)]))
    assert len(book.chapters) == 1
    assert book.chapters[0].confidence == 0.3


def _pdf_bytes(text: str) -> bytes:
    """Minimal one-page PDF: a Flate-compressed content stream with one ``Tj`` string."""
    import zlib
    stream = zlib.compress(f"BT /F1 12 Tf 50 700 Td ({text}) Tj ET".encode())
    objs = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /Contents 4 0 R >>\nendobj\n",
        b"4 0 obj\n<< /Length %d /Filter /FlateDecode >>\nstream\n%s\nendstream\nendobj\n"
        % (len(stream), stream),
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for obj in objs:
        offsets.append(out.tell())
        out.write(obj)
    xref = out.tell()
    out.write(b"xref\n0 %d\n" % (len(objs) + 1))
    out.write(b"0000000000 65535 f \n")
    for offset in offsets:
        out.write(b"%010d 00000 n \n" % offset)
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
              % (len(objs) + 1, xref))
    return out.getvalue()


def test_pdf_parse() -> None:
    book = parse_pdf(_pdf_bytes("This is a simple PDF test page with some words."))
    assert book.chapters
    assert "simple PDF test page" in book.chapters[0].text


def test_pdf_skips_large_image_streams() -> None:
    """A photo-heavy PDF must not fail the text-size cap on its embedded images."""
    import zlib

    image = zlib.compress(b"\x00" * (40 * 1024 * 1024), 9)
    text = zlib.compress(b"BT /F1 12 Tf 50 700 Td (Text survives a photo-heavy PDF.) Tj ET")
    pdf = (
        b"%PDF-1.4\n"
        b"1 0 obj\n<< /Type /XObject /Subtype /Image /Width 4000 /Height 4000 "
        b"/Filter /FlateDecode >>\nstream\n" + image + b"\nendstream\nendobj\n"
        b"2 0 obj\n<< /Length " + str(len(text)).encode() + b" /Filter /FlateDecode >>\n"
        b"stream\n" + text + b"\nendstream\nendobj\n%%EOF\n"
    )
    book = parse_pdf(pdf)
    assert book.chapters
    assert "photo-heavy PDF" in book.chapters[0].text


def test_gutenberg_boilerplate_is_stripped() -> None:
    text = (
        "Some front matter.\n\n"
        "*** START OF THE PROJECT GUTENBERG EBOOK FOO ***\n\n"
        + SAMPLE
        + "\n*** END OF THE PROJECT GUTENBERG EBOOK FOO ***\n\nlicence text"
    )
    chapters = split_chapters(text)
    assert "Some front matter" not in chapters[0].text
    assert "licence text" not in chapters[-1].text
    assert len(chapters) == 2


def test_unstructured_text_is_chunked() -> None:
    paragraph = "Sentence number one stands here. Sentence number two follows it closely. "
    body = "\n\n".join([paragraph * 40] * 12)
    chapters = split_chapters(body)
    assert len(chapters) >= 2
    assert all(c.title.startswith("Part ") for c in chapters)
    assert sum(len(c.text.split()) for c in chapters) > 3000


def test_parse_text_file() -> None:
    book = parse("sample.txt", SAMPLE.encode())
    assert book.word_count > 40
    assert len(book.chapters) == 2
    assert book.parser_version.startswith("ingest-")


def test_markdown_headings_and_syntax() -> None:
    markdown = (
        "# The Orchard\n\nIntro paragraph with **bold** and a [link](https://example.com).\n\n"
        "## Chapter One\n\n" + SAMPLE.split("CHAPTER I")[1].split("CHAPTER II")[0] + "\n\n"
        "## Chapter Two\n\n" + SAMPLE.split("CHAPTER II")[1]
    )
    book = parse("book.md", markdown.encode())
    assert [c.title for c in book.chapters] == ["Chapter One", "Chapter Two"]
    assert "**" not in book.chapters[0].text
    assert "https://example.com" not in markdown_to_text(markdown)
    assert "link" in markdown_to_text(markdown)


def test_parse_html() -> None:
    markup = (
        "<html><head><title>t</title><style>p{color:red}</style></head><body>"
        "<h1>CHAPTER I</h1><p>" + SAMPLE.split("CHAPTER I")[1][:400] + "</p></body></html>"
    )
    book = parse("sample.html", markup.encode())
    assert "color:red" not in book.chapters[0].text
    assert len(book.chapters) >= 1


def test_html_to_text_drops_scripts() -> None:
    text = html_to_text("<p>Hello</p><script>alert('x')</script><p>World</p>")
    assert "alert" not in text
    assert "Hello" in text and "World" in text


def test_epub_round_trip() -> None:
    container = (
        '<?xml version="1.0"?>'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        '<rootfiles><rootfile full-path="OEBPS/content.opf" '
        'media-type="application/oebps-package+xml"/></rootfiles></container>'
    )
    opf = (
        '<?xml version="1.0"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="2.0">'
        "<metadata><title>Test Book</title></metadata><manifest>"
        '<item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/>'
        '<item id="c2" href="c2.xhtml" media-type="application/xhtml+xml"/>'
        "</manifest><spine>"
        '<itemref idref="c1"/><itemref idref="c2"/></spine></package>'
    )
    body = "word " * 120
    c1 = f"<html><body><h1>One</h1><p>{body}</p></body></html>"
    c2 = f"<html><body><h1>Two</h1><p>{body}</p></body></html>"

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("META-INF/container.xml", container)
        archive.writestr("OEBPS/content.opf", opf)
        archive.writestr("OEBPS/c1.xhtml", c1)
        archive.writestr("OEBPS/c2.xhtml", c2)

    book = parse("test.epub", buffer.getvalue())
    assert book.title == "Test Book"
    assert [c.title for c in book.chapters] == ["One", "Two"]


def test_epub_without_container_is_rejected() -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("random.txt", "nothing here")
    with pytest.raises(InvalidInput):
        parse("broken.epub", buffer.getvalue())


def test_empty_document_is_rejected() -> None:
    with pytest.raises(InvalidInput):
        split_chapters("   \n\n  \n")


@pytest.mark.parametrize("raw,expected", [
    ("CHAPTER I", "Chapter I"),
    ("CHAPTER II", "Chapter II"),
    ("CHAPTER XIV", "Chapter XIV"),
    ("PART ONE", "Part One"),
    ("The Orchard", "The Orchard"),
    ("STAVE I: MARLEY'S GHOST", "Stave I: Marley's Ghost"),
    ("CHAPTER I.]", "Chapter I."),
    ("Chapter I.]", "Chapter I."),
])
def test_display_title(raw: str, expected: str) -> None:
    assert display_title(raw) == expected


def test_strip_gutenberg_is_idempotent() -> None:
    text = "body only"
    assert strip_gutenberg(strip_gutenberg(text)) == text


# ---------------------------------------------------------------- front matter

_PROSE_ONE = (
    "It was a bright cold day in April, and the clocks were striking thirteen. "
    "The wind was sharp and the air was clear, and the town below the hill looked "
    "smaller than it had. Nobody spoke for a while, which was unusual."
)
_PROSE_TWO = (
    "The road ran north for three miles before it turned, and by then the rain had "
    "started. The silence did most of the talking, and the town behind them faded "
    "into the valley. They walked until the lights were gone."
)
_PROSE_THREE = (
    "By morning the river had risen over the stones, and the ferryman stood at the "
    "edge with his hands in his pockets. He said nothing about the night before, "
    "and neither did anyone else."
)


def test_front_matter_title_page_and_toc_are_not_chapters() -> None:
    text = (
        "THE ORCHARD\nA NOVEL\nJANE DOE\n\n"
        "CONTENTS\n\n"
        "Chapter I ........ 3\nChapter II ....... 17\n\n"
        f"CHAPTER I\n\n{_PROSE_ONE}\n\n"
        f"CHAPTER II\n\n{_PROSE_TWO}\n"
    )
    chapters = split_chapters(text)
    assert [chapter.title for chapter in chapters] == ["Chapter I", "Chapter II"]
    assert all("THE ORCHARD" not in chapter.text for chapter in chapters)
    assert all("CONTENTS" not in chapter.text for chapter in chapters)


def test_toc_entries_without_page_numbers_are_skipped() -> None:
    text = (
        "CONTENTS\n\nChapter I\nChapter II\n\n"
        f"CHAPTER I\n\n{_PROSE_ONE}\n\n"
        f"CHAPTER II\n\n{_PROSE_TWO}\n"
    )
    chapters = split_chapters(text)
    assert [chapter.title for chapter in chapters] == ["Chapter I", "Chapter II"]
    assert chapters[0].text.startswith("It was a bright cold day")


def test_running_heads_are_not_chapters() -> None:
    text = (
        f"THE PRINCE 7\n\nCHAPTER I\n\n{_PROSE_ONE}\n\n"
        f"THE PRINCE 9\n\nCHAPTER II\n\n{_PROSE_TWO}\n\n"
        f"THE PRINCE 11\n\nCHAPTER III\n\n{_PROSE_THREE}\n"
    )
    chapters = split_chapters(text)
    assert [chapter.title for chapter in chapters] == [
        "Chapter I", "Chapter II", "Chapter III"]
    assert all(not chapter.title.startswith("The Prince") for chapter in chapters)


def test_letter_and_stave_headings_survive_cleaning() -> None:
    from aab_ingest import clean_chapter_text

    text = (
        f"Letter 1\n\n{_PROSE_ONE}\n\n"
        f"Letter 2\n\n{_PROSE_TWO}\n\n"
        f"Letter 3\n\n{_PROSE_THREE}\n"
    )
    assert [chapter.title for chapter in split_chapters(text)] == [
        "Letter 1", "Letter 2", "Letter 3"]
    cleaned = clean_chapter_text(text)
    assert all(f"Letter {n}" in cleaned.text for n in (1, 2, 3))

    staves = (
        f"STAVE ONE\n\n{_PROSE_ONE}\n\n"
        f"STAVE TWO\n\n{_PROSE_TWO}\n"
    )
    assert [chapter.title for chapter in split_chapters(staves)] == [
        "Stave One", "Stave Two"]


def test_standard_ebooks_boilerplate_is_not_content() -> None:
    text = (
        "This ebook is the product of many hours of work by volunteers. "
        "It is free to read and share at standardebooks.org.\n\n"
        "THE BOOK\nJANE DOE\n\n"
        f"CHAPTER I\n\n{_PROSE_ONE}\n\n"
        "Uncopyright\n"
    )
    chapters = split_chapters(text)
    assert [chapter.title for chapter in chapters] == ["Chapter I"]
    assert "Uncopyright" not in chapters[0].text
    assert "standardebooks.org" not in chapters[0].text


def test_no_heading_book_starts_after_title_page() -> None:
    text = "THE BOOK\nJANE DOE\n\n" + (_PROSE_ONE + " ") * 6
    chapters = split_chapters(text)
    assert chapters[0].title.startswith("Part ")
    assert "THE BOOK" not in chapters[0].text
    assert chapters[0].text.startswith("It was a bright cold day")


def test_front_matter_trim_fails_open_for_a_huge_preface() -> None:
    preface = " ".join(["This preface explains the book."] * 100)
    body = " ".join(["The story begins here."] * 50)
    chapters = split_chapters(f"PREFACE\n\n{preface}\n\nCHAPTER I\n\n{body}")
    assert chapters[0].title == "Preface"
    assert "This preface explains" in chapters[0].text


def test_no_heading_book_skips_a_preface_when_a_section_follows() -> None:
    preface = " ".join(["This edition follows the first printing."] * 8)
    body = " ".join(["The first night was cold and the river was still."] * 30)
    chapters = split_chapters(f"PREFACE\n\n{preface}\n\nFIRST NIGHT\n\n{body}")
    assert chapters[0].title == "First Night"
    assert "This edition follows" not in chapters[0].text
    assert chapters[0].text.startswith("The first night was cold")


def test_no_heading_preface_without_a_marker_is_kept() -> None:
    preface = " ".join(["The preface runs long."] * 300)
    body = " ".join(["The story begins here."] * 300)
    chapters = split_chapters(f"PREFACE\n\n{preface}\n\n{body}")
    assert chapters[0].text.startswith("The preface runs long.")


def test_parse_pdf_rejects_missing_text_layer() -> None:
    # A PDF with no text-layer strings looks scanned. `parse_pdf` itself rejects with a
    # clear message; the worker then OCRs the pages instead of failing the book.
    with pytest.raises(InvalidInput, match="OCR"):
        parse_pdf(b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n")


# ---------------------------------------------------------------- text-layer PDFs

def test_heading_rejects_prose_and_accepts_labels() -> None:
    from aab_ingest import is_heading

    assert not is_heading("Part of me gets the feeling she made me wait on purpose, like a")
    assert not is_heading("Chapter IV had been removed by the censor, which annoyed everyone.")
    assert is_heading("Part I")
    assert is_heading("Chapter 12")
    # OCR keeps sentence punctuation on real labels and hard-wraps prose that starts
    # with a heading word; both must be told apart.
    assert is_heading("CHAPTER I.")
    assert is_heading("CHAPTER IX,")
    assert not is_heading("letter had she entertained a hope of Wickham’s meaning")
    assert is_heading("EPILOGUE")


def test_heading_labels_in_other_languages() -> None:
    from aab_ingest import is_heading

    assert is_heading("Capítulo 3: El regreso")
    assert is_heading("Chapitre 2 — Le diamant")
    assert is_heading("Kapitel 7")
    assert is_heading("Capitolo IV")
    assert is_heading("Глава 5. Буря")
    assert is_heading("Rozdział 1")
    assert is_heading("第3章 风起")
    assert is_heading("第三章")
    assert not is_heading("Capítulo três foi escrito por ela, disse o editor.")


def test_mixed_script_segments_pick_a_voice_bank() -> None:
    assert detect_segment_language("Это длинный русский абзац текста.", "en") == "ru"
    assert detect_segment_language("هذا نص عربي طويل بما يكفي للكشف عن اللغة.", "en") == "ar"
    assert detect_segment_language("これは日本語の長い段落です。ひらがなとカタカナがあります。",
                                   "en") == "ja"
    assert detect_segment_language("这是一段很长的中文文字，用来测试脚本检测是否有效。", "en") == "zh"
    # Latin-script languages keep the book language; short quotes are ignored.
    assert detect_segment_language("Bonjour tout le monde, ceci reste anglais.", "en") == "en"
    assert detect_segment_language("Привет", "en") == "en"


def test_document_language_overrides_a_wrong_declared_language() -> None:
    """Scanned Hindi/Sanskrit imports are routinely declared ``en``; the script wins."""
    hindi = (
        "श्रीमद्भागवतमहापुराण में भगवान श्रीकृष्ण ने अर्जुन को कर्म का महत्व बताया। "
        "यह ग्रंथ संस्कृत और हिन्दी व्याख्या सहित प्रकाशित हुआ है। "
    ) * 4
    assert detect_document_language(hindi, "en") == "hi"
    assert detect_document_language(hindi, "hi") == "hi"
    # A declared language that uses the same script is preserved, so a genuine Sanskrit
    # edition surfaces as ``sa`` and can be rejected by the engine preflight instead of
    # silently being narrated as Hindi.
    assert detect_document_language(hindi, "sa") == "sa"
    # Latin-script documents keep the declared language; script cannot tell them apart.
    assert detect_document_language("A long English sentence about a quiet morning.", "en") == "en"
    assert detect_document_language("Un long texte français qui reste en français.", "fr") == "fr"
    assert detect_document_language("Short", "en") == "en"



def test_all_caps_subtitle_is_not_its_own_chapter() -> None:
    text = (
        "CHAPTER 1\n\nThe Diamond. She woke and the sunlight fell across the small room.\n\n"
        "ONE WEEK AGO\n\nShe remembered the night that changed everything.\n\n"
        "CHAPTER 2\n\nThe rain had stopped and the gardening men came down the lane.\n"
    )
    chapters = split_chapters(text)
    assert [chapter.title for chapter in chapters] == ["Chapter 1", "Chapter 2"]
    assert "ONE WEEK AGO" in chapters[0].text


def test_clean_pdf_pages_strips_watermarks_and_joins_drop_caps() -> None:
    from aab_ingest import _clean_pdf_pages

    pages = [
        "OceanofPDF.com\n\nS\n\nmell, the first of my senses.\n\n12",
        "OceanofPDF.com\n\nIt was a dark night and the rain fell hard.\n\n13",
    ]
    cleaned = _clean_pdf_pages(pages)
    joined = "\n".join(cleaned)
    assert "OceanofPDF" not in joined
    assert "Smell, the first of my senses." in joined
    assert not any(line.strip() == "12" for line in cleaned[0].splitlines())


def test_normalise_folds_ligatures() -> None:
    from aab_core import normalise_text

    assert normalise_text("ﬁrst ﬂow") == "first flow"


def test_latin_front_matter_inside_a_devanagari_book_is_english() -> None:
    """English copyright pages and scanner watermarks must not use the Hindi voice."""
    assert detect_segment_language(
        "CC-0. Nanaji Deshmukh Library, BJP, Jammu. Digitized by eGangotri", "hi") == "en"
    assert detect_segment_language(
        "Thirty-third Edition : 1999 Price : Rs. 100.00", "hi") == "en"
    assert detect_segment_language(
        "A long English sentence inside a Sanskrit edition.", "sa") == "en"
    # Real Devanagari prose keeps the declared language, even with an English name.
    assert detect_segment_language(
        "यह पूरी तरह हिन्दी में लिखा हुआ एक लंबा वाक्य है जिसमें एक English नाम है।",
        "hi") == "hi"


def test_clean_ocr_texts_strips_watermarks_and_running_heads() -> None:
    watermark = "CC-0. Nanaji Deshmukh Library, BJP, Jammu. Digitized by eGangotri"
    texts = [
        watermark,
        watermark,
        watermark,
        "गुनाहों का देवता : 9",
        "]0 : गुनाहों का देवता",
        "76 : गुनाहों का देवता",
        "गुनाहों का देवता ; 25",
        f"CC-0. Nanaji Deshmukh Library, BJP, Jammu. Digitized by eGangotri मामाजी, लल्ली |",
        "वह बोला कि यह बात सच है गुनाहों का देवता : ।!",
        "उसने गुनाहों का देवता पढ़ी और बहुत रोया।",
        "|”",
    ]
    cleaned = clean_ocr_texts(texts)

    assert cleaned[:3] == ["", "", ""]
    assert cleaned[3:7] == ["", "", "", ""]
    assert cleaned[7] == "मामाजी, लल्ली |"
    assert cleaned[8] == "वह बोला कि यह बात सच है"
    # A title mentioned in a real sentence is not page furniture.
    assert cleaned[9] == "उसने गुनाहों का देवता पढ़ी और बहुत रोया।"
    assert cleaned[10] == ""


def test_clean_ocr_texts_keeps_repeated_english_lines_in_english_books() -> None:
    """A chorus is not scanner furniture; only hinted watermarks may be stripped."""
    refrain = "I will always come back to you."
    texts = [refrain, refrain, refrain, "The morning was quiet and cold."]
    assert clean_ocr_texts(texts) == texts


def test_normalise_speech_text_folds_unsupported_devanagari() -> None:
    from aab_core import normalise_speech_text

    assert normalise_speech_text("श्लोक ॥ २ ॥\u200d") == "श्लोक । 2 ।"
    assert normalise_speech_text("बेदिङ्\u200c-गाउन") == "बेदिङ्-गाउन"
    # Hindi OCR misreads candrabindu as candra e; an anusvara marks a loanword vowel.
    assert normalise_speech_text("चन्दर हॅसा") == "चन्दर हँसा"
    # PDF line-break hyphens rejoin the word instead of reaching the model.
    assert normalise_speech_text("Old Ma\u00ac jor and plat\u00ac form") == "Old Major and platform"
    assert normalise_speech_text("बॅंक") == "बैंक"
