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
