"""Pure structure helpers (aab_ingest.structure)."""

from __future__ import annotations

from aab_ingest import Chapter, split_chapters
from aab_ingest.structure import (OutlineEntry, SkeletonLine, align_outline,
                                  build_skeleton, front_matter_packet,
                                  needs_structure_review, similarity)


def test_contents_is_found_past_a_long_acknowledgements_section() -> None:
    lines = ["ACKNOWLEDGEMENTS"] + [f"Thanks to reader {i}." for i in range(400)]
    lines += ["CONTENTS", "White Nights 1", "A Faint Heart 176", "", "Body"]
    packet = front_matter_packet("\n".join(lines))
    assert "CONTENTS" in packet
    assert "A Faint Heart" in packet


def test_skeleton_starts_at_the_body_not_the_toc_tail() -> None:
    text = "\n".join([
        "CONTENTS", "White Nights 1", "A Faint Heart 176", "",
        "White Nights", "", "A Sentimental Story", "", "FIRST NIGHT", "",
        "It was a wonderful night, such a night as is only possible when we are",
        "young, dear reader, and the sky was so starry.",
        "", "A Faint Heart", "", "Under the same roof lived two young men.",
    ])
    rows = build_skeleton(text, contents_after=0)
    assert rows[0].text == "White Nights"
    assert rows[0].line == 4
    assert all(row.line > 0 for row in rows)


def test_wrapped_prose_is_not_a_heading_block() -> None:
    text = ("I have mentioned already that I had felt worried for three\n"
            "whole days before I guessed the cause of my uneasiness.\n\n"
            "Next paragraph.")
    rows = build_skeleton(text)
    assert all(not (row.kind == "heading" and row.text.startswith("I have mentioned"))
               for row in rows)


def test_ocr_damaged_heading_is_still_a_candidate() -> None:
    text = "TfflRD  NIGHT\n\nYesterday was our third interview."
    rows = build_skeleton(text)
    assert any(row.text.startswith("TfflRD") for row in rows)


def test_alignment_keeps_order_and_skips_noise() -> None:
    outline = [OutlineEntry("White Nights"), OutlineEntry("A Faint Heart")]
    rows = [
        SkeletonLine(10, "White Nights", "heading", 2),
        SkeletonLine(20, "It was a wonderful night ...", "opening", 9),
        SkeletonLine(100, "A Faint Heart", "heading", 3),
    ]
    matches = align_outline(outline, rows)
    assert [match.line for match in matches] == [10, 100]


def test_alignment_matches_a_noisy_title() -> None:
    outline = [OutlineEntry("Part I: Underground")]
    rows = [SkeletonLine(30, "PART  I.  UNDERGROUND", "heading", 3)]
    matches = align_outline(outline, rows)
    assert len(matches) == 1 and matches[0].line == 30


def test_similarity_tolerates_ocr() -> None:
    assert similarity("Third Night", "TfflRD NIGHT") > 0.5
    assert similarity("Down the Rabbit-Hole", "Down the Rabbit-Hole") == 1.0


def _chapter(title: str, words: int, confidence: float = 0.8) -> Chapter:
    return Chapter(title=title, text="word " * words, confidence=confidence)


def test_review_gate_skips_a_clean_book() -> None:
    chapters = [_chapter(f"Chapter {n}", 3000) for n in range(1, 6)]
    assert not needs_structure_review(chapters, "CHAPTER I\n\nprose")


def test_review_gate_flags_a_giant_chapter() -> None:
    chapters = [_chapter("Chapter I", 9000), _chapter("Chapter II", 1000)]
    assert needs_structure_review(chapters, "CHAPTER I\n\nprose")


def test_review_gate_flags_fallback_chunks_and_numerals() -> None:
    assert needs_structure_review([_chapter("Part 1", 4000, confidence=0.3)],
                                  "prose")
    assert needs_structure_review(
        [_chapter("Chapter I", 3000), _chapter("Vii", 3000)], "prose")


def test_split_uses_a_resolver_only_when_the_gate_fires() -> None:
    calls: list[str] = []

    def resolver(text: str):
        calls.append(text)
        return [Chapter("Planned A", "a " * 100), Chapter("Planned B", "b " * 100)]

    suspicious = "word " * 12000  # no headings: fallback chunks at confidence 0.3
    chapters = split_chapters(suspicious, structure_resolver=resolver)
    assert [chapter.title for chapter in chapters] == ["Planned A", "Planned B"]
    assert len(calls) == 1

    clean = ("CHAPTER I\n\n" + "word " * 5000
             + "\n\nCHAPTER II\n\n" + "word " * 5000)
    calls.clear()
    split_chapters(clean, structure_resolver=resolver)
    assert calls == []
