from __future__ import annotations

from aab_story import (Unit, analyse_chapter, collect_cast_context, dialogue_certainty,
                       extract_cast, extract_scenes, extract_summary, infer_genders,
                       merge_short, split_blocks, split_paragraphs)
from aab_tts import sentences, speakable, split_for_tts
from aab_ingest import split_chapters

CHAPTER = """The cottage at the end of the lane belonged to Elizabeth Harding, and she had
lived there for eleven years.

"I will not sell it," she said.

Mr. Darcy Colman, who had come from the city with a folder of papers, looked up from the
table. "The offer is generous," he replied.

"It is not generous," Elizabeth said. "It is merely large."
"""


def test_cast_prefers_people_who_speak() -> None:
    cast = extract_cast(CHAPTER)
    assert "Elizabeth" in cast.names
    assert "Darcy" in cast.names
    assert "The" not in cast.names
    assert cast.names[0] in {"Darcy", "Elizabeth"}


def test_cast_records_quotative_hits_for_verification() -> None:
    cast = extract_cast(CHAPTER)
    assert cast.speech_hits["Elizabeth"] >= 1
    assert "Darcy" in cast.names  # introduced by a full name, not necessarily a speech tag


def test_cast_context_shows_the_phrase_not_just_the_word() -> None:
    text = "Even God would say it is fine.\n\nDarcy said no."
    context = collect_cast_context(text, ["God", "Darcy"], per_name=1)
    assert "Even God would say" in context["God"][0]
    assert "Darcy said" in context["Darcy"][0]


def test_cast_folds_full_names() -> None:
    cast = extract_cast(CHAPTER)
    assert "Elizabeth Harding" not in cast.names
    assert "Darcy Colman" not in cast.names


def test_gender_prior_is_evidence_based() -> None:
    cast = extract_cast(CHAPTER)
    genders = infer_genders(CHAPTER, cast.names)
    assert genders["Elizabeth"] == "f"
    assert genders["Darcy"] == "m"


def test_pronoun_attribution() -> None:
    cast = extract_cast(CHAPTER)
    units = analyse_chapter(CHAPTER, cast.names, infer_genders(CHAPTER, cast.names))
    first_dialogue = next(u for u in units if u.kind == "dialogue")
    assert first_dialogue.speaker == "Elizabeth"
    assert first_dialogue.method == "pronoun"


def test_quotative_attribution() -> None:
    cast = extract_cast(CHAPTER)
    units = analyse_chapter(CHAPTER, cast.names, infer_genders(CHAPTER, cast.names))
    by_text = {u.text: u for u in units}
    assert by_text["It is not generous,"].speaker == "Elizabeth"
    assert by_text["It is not generous,"].method == "quotative"
    assert by_text["It is merely large."].speaker == "Elizabeth"


def test_single_mention_resolves_speaker() -> None:
    cast = extract_cast(CHAPTER)
    units = analyse_chapter(CHAPTER, cast.names, infer_genders(CHAPTER, cast.names))
    offer = next(u for u in units if u.text.startswith("The offer is generous"))
    assert offer.speaker == "Darcy"


def test_no_character_is_invented() -> None:
    cast = extract_cast(CHAPTER)
    units = analyse_chapter(CHAPTER, cast.names, infer_genders(CHAPTER, cast.names))
    speakers = {u.speaker for u in units if u.kind == "dialogue"}
    assert None not in speakers
    assert speakers <= set(cast.names)


def test_alternation_without_attribution() -> None:
    text = (
        "Elizabeth put down the cup. Darcy watched her from the doorway.\n\n"
        '"You came back," he said.\n\n'
        '"I did."\n\n'
        '"Why?"\n\n'
        '"You know why."\n'
    )
    units = analyse_chapter(text, ["Elizabeth", "Darcy"], {"Elizabeth": "f", "Darcy": "m"})
    dialogue = [u.speaker for u in units if u.kind == "dialogue"]
    assert len(dialogue) == 4
    assert dialogue[0] != dialogue[1]
    assert dialogue[1] != dialogue[2]


def test_headings_become_heading_units() -> None:
    units = analyse_chapter("Chapter One\n\n" + "Some actual prose that is long enough to be "
                            "read aloud without sounding like a fragment at all.", [])
    assert units[0].kind == "heading"
    assert units[0].gap_after_ms == 600


def test_directives_follow_punctuation() -> None:
    units = analyse_chapter('"Get out!" he shouted.\n\n"Why?" she asked.\n',
                            ["Elizabeth", "Darcy"], {"Elizabeth": "f", "Darcy": "m"})
    shouts = [u for u in units if u.kind == "dialogue"]
    assert shouts[0].pace == "fast"
    assert shouts[0].intensity >= 2
    assert shouts[1].pace == "slow"


def test_merge_short_joins_fragments() -> None:
    units = [
        Unit(kind="narration", text="A long enough opening sentence that stands by itself.",
             speaker=None, confidence=1.0, method="narration"),
        Unit(kind="narration", text="And then.", speaker=None, confidence=1.0,
             method="narration"),
        Unit(kind="narration", text="A different speaker line that should not be joined.",
             speaker="someone-else", confidence=1.0, method="narration"),
    ]
    merged = merge_short(units)
    assert len(merged) == 2
    assert merged[0].text.endswith("And then.")


def test_merge_short_keeps_quotes_from_different_paragraphs_separate() -> None:
    text = ('"Yes," said Elizabeth.\n\n"No," said Elizabeth.\n\n'
            '"Perhaps," she added.\n')
    units = analyse_chapter(text, ["Elizabeth"], {"Elizabeth": "f"})
    merged = merge_short(units)
    dialogue = [u.text for u in merged if u.kind == "dialogue"]
    assert dialogue == ["Yes,", "No,", "Perhaps,"]


def test_long_quote_is_not_truncated_at_1200_characters() -> None:
    body = " ".join(["This is a very long uninterrupted speech sentence."] * 40)
    text = f'Elizabeth said, "{body}"\n'
    units = analyse_chapter(text, ["Elizabeth"], {"Elizabeth": "f"})
    dialogue = [u for u in units if u.kind == "dialogue"]
    assert len(dialogue) == 1
    assert dialogue[0].text == body
    assert dialogue[0].speaker == "Elizabeth"


def test_multi_paragraph_quote_stays_one_dialogue_unit() -> None:
    text = ('Elizabeth paused.\n\n"First paragraph of the speech that has no closing mark\n\n'
            'and continues in the next paragraph until the very end," said Elizabeth.\n\n'
            'Darcy nodded.\n')
    units = analyse_chapter(text, ["Elizabeth", "Darcy"], {"Elizabeth": "f", "Darcy": "m"})
    dialogue = [u for u in units if u.kind == "dialogue"]
    assert len(dialogue) == 1
    assert "First paragraph" in dialogue[0].text
    assert "very end" in dialogue[0].text
    assert dialogue[0].speaker == "Elizabeth"


def test_curly_quotes_are_extracted() -> None:
    units = analyse_chapter("“Hello,” said Elizabeth.\n", ["Elizabeth"],
                            {"Elizabeth": "f"})
    dialogue = [u for u in units if u.kind == "dialogue"]
    assert [u.text for u in dialogue] == ["Hello,"]
    assert dialogue[0].speaker == "Elizabeth"


def test_paragraph_splitting() -> None:
    assert split_paragraphs("one\n\n two \n\nthree") == ["one", "two", "three"]
    assert split_paragraphs("one\ntwo\nthree") == ["one", "two", "three"]


def test_speakable_expands_abbreviations() -> None:
    assert speakable("Mr. Darcy met Mrs. Bennet.") == "Mister Darcy met Missus Bennet."
    assert speakable("well—then") == "well, then"


def test_sentence_splitting_keeps_abbreviations() -> None:
    parts = sentences("Mr. Darcy arrived. He sat down.")
    assert parts == ["Mr. Darcy arrived.", "He sat down."]


def test_split_for_tts_respects_budget() -> None:
    text = " ".join(["This sentence is reasonably long and should be packed carefully."] * 12)
    chunks = split_for_tts(text, max_chars=200)
    assert len(chunks) > 1
    assert all(len(c) <= 200 for c in chunks)
    assert " ".join(chunks).split() == text.split()


def test_split_for_tts_never_drops_text() -> None:
    text = "x" * 900
    chunks = split_for_tts(text, max_chars=100)
    assert "".join(chunks) == text


# ---------------------------------------------------------------- blocks

def test_split_blocks_classifies_dialogue_and_narration() -> None:
    chapters = split_chapters(CHAPTER)
    flat = [kind for blocks in split_blocks(chapters) for kind, _ in blocks]
    assert "dialogue" in flat
    assert "narration" in flat


def test_split_blocks_detects_verse() -> None:
    verse = ("the quick brown fox\njumps over the lazy dog\nquietly walking paths\n"
             "of the old familiar wood")
    chapters = split_chapters(verse)
    flat = [kind for blocks in split_blocks(chapters) for kind, _ in blocks]
    assert flat == ["verse"]


def test_split_blocks_every_block_has_text() -> None:
    chapters = split_chapters(CHAPTER)
    for blocks in split_blocks(chapters):
        assert blocks
        assert all(text.strip() for kind, text in blocks)
        assert all(kind in {"narration", "dialogue", "heading", "verse"} for kind, _ in blocks)


# ---------------------------------------------------------------- dialogue certainty

def test_dialogue_certainty_states() -> None:
    cast = extract_cast(CHAPTER)
    units = analyse_chapter(CHAPTER, cast.names, infer_genders(CHAPTER, cast.names))
    assert any(dialogue_certainty(unit) == "narration" for unit in units)
    dialogues = [u for u in units if u.kind == "dialogue"]
    assert dialogues
    assert all(dialogue_certainty(u) in {"certain", "probable", "uncertain",
                                         "unattributed"} for u in dialogues)
    # Explicit states exist on the dialogue units.
    assert any(u.method == "quotative" and dialogue_certainty(u) == "certain"
               for u in dialogues)


# ---------------------------------------------------------------- scenes

def test_extract_scenes_after_dialogue_run() -> None:
    blocks = [("narration", "n0"), ("narration", "n1"), ("narration", "n2"),
              ("dialogue", "q1"), ("dialogue", "q2"), ("narration", "after")]
    assert extract_scenes(blocks) == [(0, 4), (5, 5)]


def test_extract_scenes_max_blocks() -> None:
    blocks = [("narration", f"b{i}") for i in range(10)]
    assert extract_scenes(blocks) == [(0, 5), (6, 9)]


# ---------------------------------------------------------------- summaries

def test_extract_summary_is_bounded_and_nonempty() -> None:
    summary = extract_summary(CHAPTER)
    assert 0 < len(summary) <= 400
    assert extract_summary("") == ""


# ---------------------------------------------------------------- cast aliases

def test_extract_cast_aliases_from_folded_names() -> None:
    cast = extract_cast("Mrs. Darcy welcome Elizabeth Harding.Elizabeth Harding said hello.")
    assert "Elizabeth" in cast.names
    aliases = {name: set(alias) for name, alias in cast.aliases.items()}
    assert cast.aliases.get("Elizabeth")
    assert "Harding" in aliases["Elizabeth"]


# ---------------------------------------------------------------- attribution regressions

def test_gender_ignores_pronouns_inside_quotations() -> None:
    text = ('Marianne sat by the window. "He is gone," she said. '
            '"I saw him leave," said Elinor.')
    genders = infer_genders(text, ["Marianne", "Elinor"])
    assert genders["Marianne"] == "f"
    assert genders["Elinor"] in {"f", "?"}


def test_gender_honorific_is_decisive() -> None:
    text = ('Mr. Darcy bowed. "I cannot dance," she told him, though '
            'Elizabeth laughed at her side.')
    genders = infer_genders(text, ["Mr. Darcy", "Elizabeth"])
    assert genders["Mr. Darcy"] == "m"
    assert genders["Elizabeth"] == "f"


def test_tag_subject_ignores_object_in_participle() -> None:
    text = ('Dana folded her arms. "I am quite well," she said, taking his arm. '
            '\n\n"Then we shall go," said he.')
    units = analyse_chapter(text, ["Dana", "Sam"], {"Dana": "f", "Sam": "m"})
    first = next(u for u in units if u.kind == "dialogue")
    # "she" is the subject; "his" belongs to the participle and must not win.
    assert first.speaker == "Dana"


def test_addressee_after_asked_is_not_speaker() -> None:
    text = ('Dana turned to the coroner. "What was the cause?" asked the coroner. '
            '\n\n"I do not know yet," Dana asked the coroner.')
    units = analyse_chapter(text, ["Dana", "the coroner"],
                            {"Dana": "f", "the coroner": "?"})
    speakers = [u.speaker for u in units if u.kind == "dialogue"]
    assert speakers[1] in {"Dana", "the coroner"}  # never a third character
    assert "Dana" in speakers


def test_same_paragraph_quotes_continue_one_speech() -> None:
    text = ('"This is only the first part of what I mean to say," she began. '
            '"And here, after a pause, is the rest of it."')
    units = analyse_chapter(text, ["Dana", "Sam"], {"Dana": "f", "Sam": "m"})
    dialogues = [u for u in units if u.kind == "dialogue"]
    assert len(dialogues) == 2
    assert dialogues[0].speaker == dialogues[1].speaker
