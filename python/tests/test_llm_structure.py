"""LLM outline planning and deterministic alignment (aab_llm.structure)."""

from __future__ import annotations

from aab_ingest.structure import OutlineEntry, OutlineMatch
from aab_llm.structure import chapters_from_matches, resolve_book_structure

FRONT = "CONTENTS\nWhite Nights 1\nA Faint Heart 176\n"
BODY = (
    "White Nights\n\nA Sentimental Story\n\nFIRST NIGHT\n\n"
    + "It was a wonderful night, such a night as is only possible when we are young. " * 20
    + "\n\nA Faint Heart\n\nA Story\n\n"
    + "Under the same roof lived two young men. " * 20
)
TEXT = FRONT + "\n" + BODY


class FakeClient:
    available = True

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list = []

    def chat_json(self, messages, **kwargs):
        self.calls.append(messages)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def test_outline_plan_becomes_chapters() -> None:
    client = FakeClient([{
        "outline": [{"title": "White Nights", "level": 1},
                    {"title": "A Faint Heart", "level": 1}],
    }])
    chapters = resolve_book_structure(TEXT, client)
    assert chapters is not None
    assert [chapter.title for chapter in chapters] == ["White Nights", "A Faint Heart"]
    assert chapters[0].structure_source == "outline"


def test_invalid_json_keeps_the_rule_split() -> None:
    assert resolve_book_structure(TEXT, FakeClient([ValueError("not JSON")])) is None


def test_no_client_is_silent() -> None:
    assert resolve_book_structure(TEXT, None) is None


def test_unprinted_outline_titles_are_dropped() -> None:
    client = FakeClient([{
        "outline": [{"title": "The Odyssey", "level": 1},
                    {"title": "Another Book", "level": 1}],
    }])
    assert resolve_book_structure(TEXT, client) is None


def test_a_single_matched_entry_is_not_enough() -> None:
    client = FakeClient([{
        "outline": [{"title": "White Nights", "level": 1},
                    {"title": "The Odyssey", "level": 1}],
    }])
    assert resolve_book_structure(TEXT, client) is None


def test_a_bare_child_label_keeps_its_parent_context() -> None:
    text = "\n".join([
        "Notes from Underground", "", *["word"] * 100,
        "Part I", "", *["word"] * 200,
    ])
    matches = [
        OutlineMatch(OutlineEntry("Notes from Underground", 1), 0, 0,
                     "Notes from Underground", 0.9),
        OutlineMatch(OutlineEntry("Part I", 2), 0, 2, "Part I", 0.9),
    ]
    chapters = chapters_from_matches(text, matches)
    assert [chapter.title for chapter in chapters] == ["Notes from Underground: Part I"]
    assert chapters[0].part == "Notes from Underground"


def test_a_named_child_is_not_prefixed() -> None:
    text = "\n".join([
        "Notes from Underground", "", *["word"] * 100,
        "Part I: Underground", "", *["word"] * 200,
    ])
    matches = [
        OutlineMatch(OutlineEntry("Notes from Underground", 1), 0, 0,
                     "Notes from Underground", 0.9),
        OutlineMatch(OutlineEntry("Part I: Underground", 2), 0, 2,
                     "Part I: Underground", 0.9),
    ]
    chapters = chapters_from_matches(text, matches)
    assert [chapter.title for chapter in chapters] == ["Part I: Underground"]
