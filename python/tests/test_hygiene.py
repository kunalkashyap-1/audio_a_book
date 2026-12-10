"""Text hygiene: page furniture goes, the book stays, the diff log expires."""

from __future__ import annotations

import os
import time

from aab_ingest import DiffLog, clean_chapter_text


def test_removes_page_numbers_but_keeps_years() -> None:
    text = "The farm was sold in 1984.\n[ 4 ]\n12\n— 13 —\nPage 14\nChapter IV"
    result = clean_chapter_text(text)
    assert result.text == "The farm was sold in 1984.\nChapter IV"
    assert {note.rule for note in result.notes} == {"page-number"}


def test_removes_imprint_and_archive_stamps() -> None:
    text = ("Printed in Great Britain\nPenguin Books\nAll rights reserved\n"
            "ISBN 978-0-14-103613-9\nDigitized by Internet Archive\n"
            "Mr. Jones locked the hen-houses.")
    result = clean_chapter_text(text)
    assert result.text == "Mr. Jones locked the hen-houses."
    assert {note.rule for note in result.notes} == {"imprint", "archive-stamp"}


def test_removes_running_heads_whose_number_varies() -> None:
    text = ("ANIMAL FARM 12\nThe animals gathered in the barn.\n"
            "ANIMAL FARM 13\nSnowball spoke first.\nANIMAL FARM 14\n")
    result = clean_chapter_text(text)
    assert result.text == "The animals gathered in the barn.\nSnowball spoke first.\n"
    assert {note.rule for note in result.notes} == {"running-head"}


def test_does_not_treat_dialogue_or_one_off_headings_as_furniture() -> None:
    text = "Yes.\nYes.\nYes.\nCHAPTER I\nThe animals were silent."
    assert clean_chapter_text(text).text == text


def test_rejoins_words_broken_across_lines() -> None:
    result = clean_chapter_text("Old Ma¬ jor spoke of an exam-\nple to follow.")
    assert result.text == "Old Major spoke of an example to follow."
    assert {note.rule for note in result.notes} == {"dehyphenate"}


def test_keeps_ordinary_prose_untouched() -> None:
    text = ("It was a warm evening in early March, and the animals\n"
            "had all come together in the big barn.\n\n"
            "Old Major cleared his throat.")
    result = clean_chapter_text(text)
    assert result.text == text
    assert result.notes == ()


def test_diff_log_is_written_and_expires_after_the_retention(tmp_path) -> None:
    log = DiffLog(tmp_path / "logs", "rev_1", keep_days=7)
    result = clean_chapter_text("[ 4 ]\nReal line")
    log.record("Chapter I", result.notes)

    files = list((tmp_path / "logs").glob("*.jsonl"))
    assert len(files) == 1
    assert "page-number" in files[0].read_text()

    stale = tmp_path / "logs" / "old-rev.jsonl"
    stale.write_text("{}\n")
    old = time.time() - 8 * 86400
    os.utime(stale, (old, old))

    assert log.prune() == 1
    assert not stale.exists()
    assert files[0].exists()


def test_nothing_is_logged_without_changes(tmp_path) -> None:
    log = DiffLog(tmp_path / "logs", "rev_2")
    log.record("Chapter I", clean_chapter_text("Just a sentence.").notes)
    assert not (tmp_path / "logs").exists()


class _Dictionary:
    """Stand-in for pyspellchecker: a fixed vocabulary and first-neighbour map."""

    words = {"animals", "could", "door", "sheep", "gather", "the", "squealer"}
    neighbours = {"anmials": "animals", "conld": "could", "dooor": "door",
                  "sheeep": "sheep", "gathere": "gather"}

    def known(self, words):
        return {w for w in words if w in self.words}

    def correction(self, word):
        return self.neighbours.get(word)


def test_spelling_fixes_rare_lowercase_ocr_errors() -> None:
    from aab_ingest import correct_spellings

    text = ("The anmials were quiet. The conld not open the dooor, but the sheeep "
            "waited. Squealer spoke: a second dooor opened.")
    result = correct_spellings(text, dictionary=_Dictionary())
    assert "animals" in result.text and "could" in result.text
    assert "door" in result.text and "sheep" in result.text
    assert {note.rule for note in result.notes} == {"spelling"}


def test_spelling_leaves_names_and_recurring_words_alone() -> None:
    from aab_ingest import correct_spellings

    dictionary = _Dictionary()
    dictionary.neighbours["squealer"] = "squeal"
    # Capitalised in the text, and a token seen three times, are both trusted.
    text = "Squealer spoke. squealer spoke again. squealer left."
    assert correct_spellings(text, dictionary=dictionary).text == text


def test_spelling_verifier_can_veto_or_replace() -> None:
    from aab_ingest import correct_spellings

    text = "The anmials and the gathere crowd."
    seen = {}

    def verifier(items):
        seen["items"] = items
        return {"anmials": None, "gathere": "gathered"}

    result = correct_spellings(text, dictionary=_Dictionary(), verifier=verifier)
    assert result.text == "The anmials and the gathered crowd."
    assert seen["items"] and len(seen["items"]) == 2


def test_spelling_keeps_dictionary_fix_when_the_verifier_fails() -> None:
    from aab_ingest import correct_spellings

    def verifier(_items):
        raise RuntimeError("provider down")

    result = correct_spellings("The conld not stop.", dictionary=_Dictionary(),
                               verifier=verifier)
    assert result.text == "The could not stop."


def test_spelling_without_a_dictionary_is_a_no_op() -> None:
    import aab_ingest.hygiene as hygiene

    original = hygiene._default_dictionary
    hygiene._default_dictionary = lambda _language=None: None
    try:
        text = "The conld not stop."
        assert hygiene.correct_spellings(text).text == text
    finally:
        hygiene._default_dictionary = original


def test_chapter_markers_are_never_treated_as_running_heads() -> None:
    from aab_ingest import clean_chapter_text

    text = ("CHAPTER 3\nThe first thing.\nCHAPTER 4\nThe second thing.\n"
            "CHAPTER 5\nThe third thing.")
    assert clean_chapter_text(text).text == text


def test_house_names_are_imprints_but_prose_is_kept() -> None:
    from aab_ingest import clean_chapter_text

    text = ("Penguin Books\nMacmillan was late that day.\n"
            "A wonderful book about farm life.\n")
    result = clean_chapter_text(text)
    assert result.text == "Macmillan was late that day.\nA wonderful book about farm life.\n"


def test_dictionary_follows_the_book_language() -> None:
    pytest = __import__("pytest")
    pytest.importorskip("spellchecker")
    import aab_ingest.hygiene as hygiene

    assert hygiene._default_dictionary("hi") is None      # no Hindi dictionary
    assert hygiene._default_dictionary("pl") is None      # unknown language: skip
    french = hygiene._default_dictionary("fr")
    english = hygiene._default_dictionary("en")
    assert french is not None and english is not None
    assert french.known(["bonjour"]) == {"bonjour"}
    assert english.known(["bonjour"]) == set()


def test_unsupported_language_is_left_untouched() -> None:
    from aab_ingest import correct_spellings

    text = "The conld not stop."       # English typo, but the book is Hindi
    assert correct_spellings(text, language="hi").text == text


def test_cyrillic_tokens_can_be_checked() -> None:
    from aab_ingest import correct_spellings

    class Russian:
        def known(self, words):
            return {w for w in words if w in {"привет", "мир"}}

        def correction(self, word):
            return {"привт": "привет"}.get(word)

    result = correct_spellings("привт мир", dictionary=Russian())
    assert result.text == "привет мир"
