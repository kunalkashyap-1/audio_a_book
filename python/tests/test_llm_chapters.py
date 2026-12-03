"""LLM chapter identification (aab_llm.chapters)."""

from __future__ import annotations

from aab_ingest import Chapter
from aab_llm.chapters import (CHAPTERS_PROMPT, ChapterOut, chapters_are_weak,
                              chapters_from_rules, chapters_prompt,
                              fill_chapter_ranges, identify_chapters)
from aab_llm.ocr import OcrPage
from aab_llm.provider import LLMError


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def chat_json(self, messages, **kwargs):
        self.calls.append(messages)
        if not self.responses:
            return []
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def window(start, count):
    return [OcrPage(start + i, None, f"text of page {start + i}") for i in range(count)]


def test_identify_chapters_basic(settings):
    client = FakeClient([[
        {"title": "Chapter One", "start_page": 2, "quotes": "the first quote"},
        {"title": "Chapter Two", "start_page": 4},
    ]])
    out = identify_chapters(window(1, 5), client, settings, total_pages=10)
    assert [c.title for c in out] == ["Chapter One", "Chapter Two"]
    assert out[0].start_page == 2
    assert out[0].quotes == "the first quote"
    assert client.calls, "client was called"


def test_identify_chapters_accepts_page_key_and_clamps(settings):
    client = FakeClient([[{"title": "X", "page": 3}]])
    out = identify_chapters(window(1, 5), client, settings)
    assert out[0].title == "X"
    assert out[0].start_page == 3


def test_identify_chapters_invalid_json_is_empty(settings):
    assert identify_chapters(window(1, 5), FakeClient([LLMError()]), settings) == []
    assert identify_chapters(window(1, 5), FakeClient([{"title": "", "start_page": 1}]), settings) == []
    assert identify_chapters(window(1, 5), FakeClient([[{"no_title": True}]]), settings) == []


def test_identify_chapters_empty_window_is_empty(settings):
    assert identify_chapters([], FakeClient([[{"title": "X", "start_page": 1}]]), settings) == []


def test_fill_chapter_ranges(settings):
    found = {
        "chapter a": ChapterOut("Chapter A", 2),
        "chapter b": ChapterOut("Chapter B", 5),
    }
    out = fill_chapter_ranges(found, 12)
    assert [(c.title, c.start_page, c.end_page) for c in out] == [
        ("Chapter A", 2, 4), ("Chapter B", 5, 12)]


def test_chapters_are_weak():
    assert chapters_are_weak([])
    assert chapters_are_weak([Chapter("Part 1", "x", 0.3)])
    assert not chapters_are_weak([Chapter("Chapter One", "x", 0.8)])


def test_chapter_prompt_follows_the_book_language():
    assert chapters_prompt("en") == CHAPTERS_PROMPT
    assert "Capítulo" in chapters_prompt("es")
    assert "Chapitre" in chapters_prompt("fr-FR")
    assert "第1章" in chapters_prompt("zh") or "第一章" in chapters_prompt("zh")
    assert "Chapter" in chapters_prompt("xx")  # unknown language keeps the base prompt

    client = FakeClient([[{"title": "Chapitre 1", "start_page": 1}]])
    identify_chapters(window(1, 2), client, None, language="fr")
    assert "Chapitre" in client.calls[0]


def test_chapters_from_rules_finds_real_chapters():
    text = ("CHAPTER I\n\n"
            "The first chapter is long enough to have real body text here with several "
            "sentences and enough words so the heuristic keeps it as a chapter.\n\n"
            "CHAPTER II\n\n"
            "The second chapter body is also long enough to be kept as a chapter by the "
            "heuristic when the book has no chapters of its own.\n")
    chapters = chapters_from_rules(text)
    assert [c.title for c in chapters] == ["Chapter I", "Chapter II"]
