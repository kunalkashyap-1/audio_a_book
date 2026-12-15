"""LLM cast extraction + web-search base set (aab_llm.characters)."""

from __future__ import annotations

from aab_llm.characters import (CastCandidate, LLMCharacter, _clean_aliases,
                                extract_characters, find_base_characters,
                                merge_characters, resolve_cast)
from aab_llm.provider import LLMTruncated
from aab_llm.websearch import SearchResult


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def chat_json(self, messages, **kwargs):
        self.calls.append(messages)
        response = self.responses.pop(0) if self.responses else []
        if isinstance(response, Exception):
            raise response
        return response


def test_extract_characters_parses_json():
    client = FakeClient([[
        {"name": "Adeline", "role": "protagonist", "aliases": ["Addie"],
         "evidence": ["She is sassy"]},
        {"name": "Zade"},
        {"name": ""},               # dropped
        "not a dict",               # dropped
        {"name": "Daya", "aliases": ["D", "Day"]},
    ]])
    chars = extract_characters("some text", client)
    assert [c.name for c in chars] == ["Adeline", "Zade", "Daya"]
    assert chars[0].aliases == ["Addie"]
    assert chars[0].evidence == ["She is sassy"]
    assert chars[2].aliases == ["D", "Day"]


def test_extract_characters_non_list_returns_empty():
    assert extract_characters("text", FakeClient([{"name": "Nope"}])) == []


def test_find_base_characters_uses_web(settings, monkeypatch):
    monkeypatch.setattr("aab_llm.websearch.search",
                        lambda query, s, limit=None: [SearchResult("Adeline", "u", "snip")])
    monkeypatch.setattr("aab_llm.websearch.results_text", lambda results, limit=5: "Adeline snip")
    client = FakeClient([[{"name": "Zade", "role": "hero"}]])
    chars = find_base_characters("Hunting Adeline", "Adeline snip", client)
    assert [c.name for c in chars] == ["Zade"]
    assert client.calls, "base cast prompt was sent"


def test_find_base_characters_empty_results():
    assert find_base_characters("t", "", FakeClient([[{"name": "Z"}]])) == []


def test_merge_characters_dedupes():
    llm = [LLMCharacter("Adeline", aliases=["Addie"]), LLMCharacter("Daya")]
    base = [LLMCharacter("Adeline", aliases=["Addie", "A"]), LLMCharacter("Jay"),
            LLMCharacter("Sibby")]
    merged = merge_characters(llm, base)
    assert [c.name for c in merged] == ["Adeline", "Daya", "Jay", "Sibby"]
    assert merged[0].aliases == ["Addie"]


def _candidates():
    return [
        CastCandidate("Darcy", aliases=("D",), evidence=('"I shall stay,"',),
                      context=("Darcy replied",), speech_hits=1),
        CastCandidate("God", context=("even God would say",), speech_hits=0),
    ]


def test_resolve_cast_rejects_idiom_and_accepts_speaker():
    client = FakeClient([{
        "decisions": [
            {"input_name": "Darcy", "accept": True, "canonical_name": "Mr. Darcy",
             "role": "protagonist", "aliases": ["Darcy"], "evidence": ["I shall stay"],
             "voice": {"gender_presentation": "m", "gender_confidence": 0.9,
                       "accent_hint": "gb", "notes": ["formal"]}},
            {"input_name": "God", "accept": False, "reason": "idiom"},
        ],
        "additional_characters": [],
    }])
    result = resolve_cast(_candidates(), client,
                          sample_text='Darcy replied. Even God would say it is fine.')
    assert [char.name for char in result.characters] == ["Mr. Darcy"]
    assert result.characters[0].candidate_name == "Darcy"
    assert result.characters[0].persona["gender_presentation"] == "m"
    assert result.characters[0].persona["verified_by"] == "llm"
    assert result.rejected == ["God"]
    assert not result.fallback


def test_resolve_cast_retries_missing_decisions_then_falls_back():
    client = FakeClient([{
        "decisions": [{"input_name": "God", "accept": False}],
        "additional_characters": [],
    }, {"decisions": [], "additional_characters": []}])
    result = resolve_cast(_candidates(), client, sample_text="Darcy replied. Even God would say.")
    assert [char.name for char in result.characters] == ["Darcy"]
    assert result.characters[0].verified_by == "fallback"
    assert result.rejected == ["God"]
    assert result.fallback


def test_resolve_cast_accept_flag_must_be_explicit():
    client = FakeClient([{
        "decisions": [
            {"input_name": "Darcy", "accept": "true"},
            {"input_name": "God", "accept": "false"},
            {"input_name": "Fuck", "accept": 0},
        ],
        "additional_characters": [],
    }])
    result = resolve_cast(
        _candidates() + [CastCandidate("Fuck", context=("Fuck, this is absurd.",))],
        client, sample_text="Darcy replied. Even God would say. Fuck, this is absurd.")
    assert [char.name for char in result.characters] == ["Darcy"]
    assert set(result.rejected) == {"God", "Fuck"}


def test_rejected_name_cannot_reappear_as_additional_character():
    client = FakeClient([{
        "decisions": [{"input_name": "God", "accept": False}],
        "additional_characters": [
            {"name": "God", "accept": True, "evidence": ["even God would say it is fine"]},
        ],
    }])
    result = resolve_cast(
        [CastCandidate("God", context=("even God would say it is fine",))],
        client, sample_text="Even God would say it is fine.")
    assert result.characters == []
    assert result.rejected == ["God"]


def test_canonicalised_input_name_still_matches_candidate():
    client = FakeClient([{
        "decisions": [{"input_name": "Mr. Darcy", "accept": True,
                       "canonical_name": "Mr. Darcy"}],
        "additional_characters": [],
    }])
    result = resolve_cast(_candidates(), client,
                          sample_text="Mr. Darcy replied. Even God would say.")
    assert [char.name for char in result.characters] == ["Mr. Darcy"]
    assert result.characters[0].candidate_name == "Darcy"


def test_resolve_cast_rejects_answers_that_copy_prompt_examples():
    client = FakeClient([{
        "decisions": [
            {"input_name": "Alice", "accept": True},
            {"input_name": "Bob", "accept": False},
        ],
        "additional_characters": [],
    }])
    result = resolve_cast(
        [CastCandidate("Jay", speech_hits=1), CastCandidate("God")], client,
        sample_text="Jay replied. Even God would say it is fine.")
    assert result.fallback
    assert [char.name for char in result.characters] == ["Jay"]
    assert "God" in result.rejected
    assert "CANDIDATE NAMES (copy input_name verbatim from these): Jay, God" in client.calls[0]


def test_resolve_cast_falls_back_on_malformed_response():
    client = FakeClient([{"decisions": "not a list"}])
    result = resolve_cast(_candidates(), client, sample_text="Darcy replied.")
    assert result.fallback
    assert [char.name for char in result.characters] == ["Darcy"]
    assert result.rejected == ["God"]
    assert all(char.verified_by == "fallback" for char in result.characters)


def test_resolve_cast_without_client_keeps_heuristic_candidates():
    result = resolve_cast(_candidates(), None)
    assert result.fallback
    assert [char.name for char in result.characters] == ["Darcy"]
    assert result.rejected == ["God"]


def test_additional_characters_must_be_grounded_in_the_sample():
    client = FakeClient([{
        "decisions": [],
        "additional_characters": [
            {"name": "Elizabeth", "accept": True, "evidence": ["Elizabeth said no"],
             "voice": {"gender_presentation": "f", "gender_confidence": 0.8}},
            {"name": "Phantom", "accept": True, "evidence": ["not in the text"]},
        ],
    }])
    result = resolve_cast([], client, sample_text="Elizabeth said no and left.")
    assert [char.name for char in result.characters] == ["Elizabeth"]


def _accepted(name: str, gender: str = "f", aliases: list[str] | None = None) -> dict:
    return {
        "input_name": name, "accept": True, "canonical_name": "",
        "aliases": aliases or [], "evidence": [f"{name} spoke."],
        "voice": {"gender_presentation": gender, "gender_confidence": 0.9},
    }


def _named_candidates(names: list[str]) -> list[CastCandidate]:
    return [CastCandidate(name, evidence=(f'"{name} spoke."',), speech_hits=1)
            for name in names]


def test_resolve_cast_batches_candidates() -> None:
    names = [f"Person{index}" for index in range(9)]
    client = FakeClient([
        {"decisions": [_accepted(name) for name in names[:8]]},
        {"decisions": [_accepted(name) for name in names[8:]]},
    ])
    result = resolve_cast(_named_candidates(names), client,
                          sample_text=" ".join(f"{name} spoke." for name in names))
    assert [char.name for char in result.characters] == names
    assert not result.fallback
    assert len(client.calls) == 2
    first_names = client.calls[0].split("\n---\n", 1)[0]
    second_names = client.calls[1].split("\n---\n", 1)[0]
    assert "Person7" in first_names and "Person8" not in first_names
    assert "Person8" in second_names


def test_resolve_cast_dedupes_canonical_names_across_batches() -> None:
    names = [f"Person{index}" for index in range(9)]
    last = _accepted("Person8")
    last["canonical_name"] = "Person0"     # same person, renamed by a later batch
    client = FakeClient([
        {"decisions": [_accepted(name) for name in names[:8]]},
        {"decisions": [last]},
    ])
    result = resolve_cast(_named_candidates(names), client,
                          sample_text=" ".join(f"{name} spoke." for name in names))
    assert [char.name for char in result.characters] == names[:8]
    assert len(client.calls) == 2


def test_resolve_cast_splits_a_truncated_batch() -> None:
    names = ["River", "Sage", "Wren", "Rowan"]
    client = FakeClient([
        LLMTruncated("budget"),
        {"decisions": [_accepted(name) for name in names[:2]]},
        {"decisions": [_accepted(name) for name in names[2:]]},
    ])
    result = resolve_cast(_named_candidates(names), client,
                          sample_text=" ".join(f"{name} spoke." for name in names))
    assert [char.name for char in result.characters] == names
    assert not result.fallback
    assert len(client.calls) == 3
    left_names = client.calls[1].split("\n---\n", 1)[0]
    right_names = client.calls[2].split("\n---\n", 1)[0]
    assert "River" in left_names and "Rowan" not in left_names
    assert "Wren" in right_names


def test_resolve_cast_single_truncated_name_falls_back_only_for_that_name() -> None:
    client = FakeClient([LLMTruncated("budget")])
    result = resolve_cast(_named_candidates(["Zade"]), client, sample_text="Zade spoke.")
    assert result.fallback
    assert [char.name for char in result.characters] == ["Zade"]
    assert result.characters[0].persona["gender_source"] == "unknown"
    assert result.characters[0].verified_by == "fallback"








def test_resolve_cast_leaves_unknown_gender_without_a_second_call() -> None:
    client = FakeClient([{"decisions": [_accepted("Addie", "unknown")]}])
    result = resolve_cast(_named_candidates(["Addie"]), client, sample_text="Addie spoke.")
    assert [char.name for char in result.characters] == ["Addie"]
    assert result.characters[0].persona["gender_presentation"] == "unknown"
    assert len(client.calls) == 1


def test_resolve_cast_retries_a_missing_decision_and_accepts_it() -> None:
    candidates = _named_candidates(["Darcy", "Zade"])
    client = FakeClient([
        {"decisions": [_accepted("Zade")]},
        {"decisions": [_accepted("Darcy")]},
    ])
    result = resolve_cast(candidates, client, sample_text="Darcy and Zade spoke.")
    assert {char.name for char in result.characters} == {"Darcy", "Zade"}
    assert not result.fallback
    assert len(client.calls) == 2


def test_resolve_cast_merges_alias_duplicates() -> None:
    candidates = _named_candidates(["Addie", "Adeline"])
    client = FakeClient([{
        "decisions": [
            _accepted("Addie", "unknown"),
            {**_accepted("Adeline", "f"), "aliases": ["Addie"],
             "evidence": ["Adeline, who goes by Addie, spoke."]},
        ],
    }])
    result = resolve_cast(candidates, client,
                          sample_text="Adeline, who goes by Addie, spoke.")
    assert [char.name for char in result.characters] == ["Adeline"]
    char = result.characters[0]
    assert "Addie" in char.aliases
    assert char.persona["gender_presentation"] == "f"
    assert char.persona["gender_confidence"] == 0.9
    assert len(client.calls) == 1  # the alias merge supplied the known gender


def test_aliases_must_be_names_printed_in_the_book() -> None:
    sample = "Nastenka met Mme. M. and smiled with joy, naively."
    assert _clean_aliases("Nastenka", ["and", "with", "naively", "Mme. M."], sample) == ["Mme. M."]


def test_an_alias_not_in_the_text_is_dropped() -> None:
    client = FakeClient([{"decisions": [_accepted("Darcy", aliases=["Bingley"])]}])
    result = resolve_cast(_named_candidates(["Darcy"]), client, sample_text="Darcy spoke.")
    assert result.characters[0].aliases == []


def test_evidence_far_apart_blocks_an_alias_merge() -> None:
    text = ("filler words near the start. " * 500
            + "Arkady spoke here. "
            + "middle of the book. " * 2000
            + "Prohartchin spoke there. " + "more filler. " * 200)
    client = FakeClient([{"decisions": [
        _accepted("Arkady", aliases=["Prohartchin"]),
        _accepted("Prohartchin"),
    ]}])
    result = resolve_cast(_named_candidates(["Arkady", "Prohartchin"]), client,
                          sample_text=text)
    assert {char.name for char in result.characters} == {"Arkady", "Prohartchin"}


def test_resolve_cast_filters_obvious_noncharacter_even_when_llm_accepts() -> None:
    client = FakeClient([{"decisions": [_accepted("God", "m")]}])
    result = resolve_cast([CastCandidate("God", context=("God spoke.",))], client,
                          sample_text="God spoke.")
    assert result.characters == []
    assert result.rejected == ["God"]
    assert len(client.calls) == 1


def test_second_chance_recovers_a_high_score_rejection() -> None:
    candidates = [CastCandidate("Francesca", score=300,
                                context=("Francesca was mentioned.",),
                                evidence=('"Francesca!"',))]
    client = FakeClient([
        {"decisions": [{"input_name": "Francesca", "accept": False}]},
        {"decisions": [_accepted("Francesca", "f")]},
    ])
    result = resolve_cast(candidates, client, sample_text="Francesca was mentioned.")
    assert [char.name for char in result.characters] == ["Francesca"]
    assert result.rejected == []
    assert not result.fallback
    assert len(client.calls) == 2


def test_hyphenated_wrap_fragments_are_not_aliases() -> None:
    sample = ("Ustinya Fyo- dorovna howled. Zinovy Proko- fyevitch sighed. "
              "Arkady Ivano- vitch laughed. ") * 3
    client = FakeClient([{"decisions": [
        _accepted("Ustinya Fyodorovna", aliases=["Fyo"]),
        _accepted("Zinovy Prokofyevitch", aliases=["Proko"]),
        _accepted("Arkady Ivanovitch", aliases=["Ivano"]),
    ]}])
    result = resolve_cast(
        _named_candidates(["Ustinya Fyodorovna", "Zinovy Prokofyevitch", "Arkady Ivanovitch"]),
        client, sample_text=sample)
    for character in result.characters:
        assert not {"Fyo", "Proko", "Ivano"} & set(character.aliases)


def test_common_words_and_headings_are_not_cast_members() -> None:
    sample = ("Mind the step. Mind your head. mind the gap, mind it, mind you, "
              "mind yourself.\nLetter 1\nLetter 2\nLetter 3\nMr. Kurtz spoke.")
    client = FakeClient([{"decisions": [
        _accepted("Mind", "m"), _accepted("Letter", "m"), _accepted("Kurtz", "m"),
    ]}])
    result = resolve_cast(_named_candidates(["Mind", "Letter", "Kurtz"]), client,
                          sample_text=sample)
    assert [char.name for char in result.characters] == ["Kurtz"]


def test_unproven_strong_alias_is_promoted_to_a_row() -> None:
    text = ("Hang Kurtz, I thought. Hang Kurtz again, I thought. "
            + "Mr. Kurtz was a remarkable person. " * 3)
    client = FakeClient([{"decisions": [_accepted("Hang", "m", aliases=["Kurtz"])]}])
    result = resolve_cast(_named_candidates(["Hang"]), client, sample_text=text)
    names = {char.name for char in result.characters}
    assert "Kurtz" in names
    assert "Hang" not in names
def test_strong_identity_link_merges_a_cover_name() -> None:
    text = ('"Fine. At least tell me what is happening, Zade. Or Zack. '
            'Which is your real name?" Zade shrugged. Zack said nothing. ') * 2
    client = FakeClient([{"decisions": [_accepted("Zade", "m"),
                                        _accepted("Zack", "m")]}])
    result = resolve_cast(_named_candidates(["Zade", "Zack"]), client, sample_text=text)
    assert [char.name for char in result.characters] == ["Zade"]
    assert "Zack" in result.characters[0].aliases
