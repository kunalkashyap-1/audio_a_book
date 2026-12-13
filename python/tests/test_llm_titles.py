"""LLM chapter-title cleanup (aab_llm.titles)."""

from __future__ import annotations

from aab_ingest import Chapter
from aab_llm.titles import apply_chapter_titles, clean_chapter_titles


class FakeClient:
    available = True

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[list[dict]] = []

    def chat_json(self, messages, **kwargs):
        self.calls.append(messages)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def _chapter(title: str, text: str = "Some prose follows.", confidence: float = 0.8):
    return Chapter(title=title, text=text, confidence=confidence)


def _names(*entries):
    return {"chapters": [{"index": index, "name": name}
                        for index, name in entries]}


def test_generic_heading_gets_the_printed_name_as_a_prefix() -> None:
    chapter = _chapter("Chapter I.", "Down the Rabbit-Hole\n\nAlice was beginning")
    client = FakeClient([_names((0, "Down the Rabbit-Hole"))])
    names = clean_chapter_titles([chapter], client)
    assert names == {0: "Down the Rabbit-Hole"}
    assert [c.title for c in apply_chapter_titles([chapter], names)] == [
        "Chapter I: Down the Rabbit-Hole"]


def test_partial_heading_is_completed_without_duplication() -> None:
    chapter = _chapter("The Psychology Of", "ASSERTIVENESS\n\nMany people think")
    client = FakeClient([_names((0, "The Psychology Of Assertiveness"))])
    names = clean_chapter_titles([chapter], client)
    assert [c.title for c in apply_chapter_titles([chapter], names)] == [
        "The Psychology Of Assertiveness"]


def test_an_already_complete_heading_is_kept() -> None:
    chapter = _chapter("Stave I: Marley's Ghost", "Marley was dead: to begin with.")
    client = FakeClient([_names((0, "Marley's Ghost"))])
    names = clean_chapter_titles([chapter], client)
    assert [c.title for c in apply_chapter_titles([chapter], names)] == [
        "Stave I: Marley's Ghost"]


def test_apostrophe_is_normalised_when_the_heading_is_the_name() -> None:
    chapter = _chapter("Nastenka’S Story", "“You know half of my story already.”")
    client = FakeClient([_names((0, "Nastenka's Story"))])
    names = clean_chapter_titles([chapter], client)
    assert [c.title for c in apply_chapter_titles([chapter], names)] == [
        "Nastenka's Story"]


def test_fallback_chunks_make_no_call() -> None:
    chapters = [_chapter(f"Part {n}", "Long prose.", confidence=0.3)
                for n in range(1, 4)]
    client = FakeClient([])
    assert clean_chapter_titles(chapters, client) == {}
    assert client.calls == []


def test_a_title_with_words_outside_the_heading_is_rejected() -> None:
    chapter = _chapter("Chapter I.",
                       "It is a truth universally acknowledged, that a single man")
    client = FakeClient([_names((0, "A Truth About Marriage"))])
    assert clean_chapter_titles([chapter], client) == {}


def test_an_added_question_word_is_rejected() -> None:
    chapter = _chapter("Chapter IV",
                       "THE KINGDOM OP DARIUS, OCCUPIED BY ALEX-\nANDER, DID NOT REBEL")
    client = FakeClient([_names((0, "Why the Kingdom of Darius"))])
    assert clean_chapter_titles([chapter], client) == {}


def test_ocr_words_are_matched_fuzzily() -> None:
    chapter = _chapter(
        "Chapter I",
        "THE VARIOUS KINDS OP GOVERNMENT AND THE\nWAYS BY WHIC1I THEY ARE ESTABLISHED")
    name = "The Various Kinds of Government and the Ways by Which They Are Established"
    client = FakeClient([_names((0, name))])
    assert clean_chapter_titles([chapter], client) == {0: name}


def test_invalid_json_keeps_the_parser_titles() -> None:
    chapter = _chapter("Chapter I.", "Prose.")
    client = FakeClient([ValueError("not JSON")])
    assert clean_chapter_titles([chapter], client) == {}


def test_no_client_is_silent() -> None:
    assert clean_chapter_titles([_chapter("Chapter I.")], None) == {}


def test_the_payload_carries_the_pov_label_and_subtitle() -> None:
    chapter = Chapter(title="Chapter I", text="WAYS BY WHIC1I THEY ARE ESTABLISHED\n\nALL states",
                      confidence=0.8, pov_label="The Various Kinds Op Government And The")
    client = FakeClient([_names((0, "The Various Kinds of Government"))])
    clean_chapter_titles([chapter], client)
    prompt = client.calls[0][0]["content"]
    assert "The Various Kinds Op Government And The" in prompt
    assert "WAYS BY WHIC1I THEY ARE ESTABLISHED" in prompt


def test_long_books_are_split_into_bounded_calls() -> None:
    chapters = [_chapter(f"Chapter {n}.", f"Subtitle {n}\n\nProse.") for n in range(1, 62)]
    client = FakeClient([{"chapters": []}, {"chapters": []}])
    assert clean_chapter_titles(chapters, client) == {}
    assert len(client.calls) == 2
