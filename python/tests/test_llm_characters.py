"""LLM cast extraction + web-search base set (aab_llm.characters)."""

from __future__ import annotations

from aab_llm.characters import (CastCandidate, LLMCharacter, extract_characters,
                                find_base_characters, merge_characters, resolve_cast)
import pytest

from aab_llm.provider import LLMAuthError, LLMTruncated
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


def test_gender_pass_fills_unknown_gender_and_aliases() -> None:
    candidates = _named_candidates(["Addie", "Zade"])
    client = FakeClient([
        {"decisions": [_accepted("Addie", "unknown"), _accepted("Zade", "unknown")]},
        {"characters": [
            {"name": "Addie", "gender": "female", "gender_confidence": 0.82,
             "aliases": ["Adeline"]},
            {"name": "Zade", "gender": "m", "gender_confidence": 0.75},
        ]},
    ])
    result = resolve_cast(candidates, client, sample_text="Addie and Zade spoke.")
    by_name = {char.name: char for char in result.characters}
    assert by_name["Addie"].persona["gender_presentation"] == "f"
    assert by_name["Addie"].persona["gender_source"] == "llm"
    assert by_name["Addie"].persona["gender_confidence"] == 0.82
    assert "Adeline" in by_name["Addie"].aliases
    assert by_name["Zade"].persona["gender_presentation"] == "m"
    assert by_name["Zade"].persona["gender_source"] == "llm"
    assert all(char.verified_by == "llm" for char in result.characters)
    assert len(client.calls) == 2


def test_gender_pass_splits_a_truncated_batch() -> None:
    candidates = _named_candidates(["Addie", "Zade"])
    client = FakeClient([
        {"decisions": [_accepted("Addie", "unknown"), _accepted("Zade", "unknown")]},
        LLMTruncated("budget"),
        {"characters": [{"name": "Addie", "gender": "f", "gender_confidence": 0.8}]},
        {"characters": [{"name": "Zade", "gender": "m", "gender_confidence": 0.8}]},
    ])
    result = resolve_cast(candidates, client, sample_text="Addie and Zade spoke.")
    assert [char.name for char in result.characters] == ["Addie", "Zade"]
    by_name = {char.name: char for char in result.characters}
    assert by_name["Addie"].persona["gender_presentation"] == "f"
    assert by_name["Zade"].persona["gender_presentation"] == "m"


def test_gender_pass_auth_failure_is_not_a_fallback() -> None:
    client = FakeClient([
        {"decisions": [_accepted("Addie", "unknown")]},
        LLMAuthError("HTTP 401 from router"),
    ])
    with pytest.raises(LLMAuthError):
        resolve_cast(_named_candidates(["Addie"]), client, sample_text="Addie spoke.")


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
            {**_accepted("Adeline", "f"), "aliases": ["Addie"]},
        ],
    }])
    result = resolve_cast(candidates, client, sample_text="Addie and Adeline spoke.")
    assert [char.name for char in result.characters] == ["Adeline"]
    char = result.characters[0]
    assert "Addie" in char.aliases
    assert char.persona["gender_presentation"] == "f"
    assert char.persona["gender_confidence"] == 0.9
    assert len(client.calls) == 1  # the alias merge supplied the known gender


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


def test_gender_pass_retries_an_omitted_name() -> None:
    candidates = _named_candidates(["Addie", "Zade"])
    client = FakeClient([
        {"decisions": [_accepted("Addie", "unknown"), _accepted("Zade", "unknown")]},
        {"characters": [{"name": "Addie", "gender": "f", "gender_confidence": 0.8}]},
        {"characters": [{"name": "Zade", "gender": "m", "gender_confidence": 0.8}]},
    ])
    result = resolve_cast(candidates, client, sample_text="Addie and Zade spoke.")
    by_name = {char.name: char for char in result.characters}
    assert by_name["Addie"].persona["gender_presentation"] == "f"
    assert by_name["Zade"].persona["gender_presentation"] == "m"
    assert len(client.calls) == 3
