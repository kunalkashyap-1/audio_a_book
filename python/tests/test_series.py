"""Series voice continuity: a character keeps one voice across every book in a series.

The registry links book-local cast rows to a series identity; the first book binds the
preset, later books inherit it (spec 01 G3 / spec 03 series_character_id).
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

import aab_db as db
from services.api.app import create_app

SAMPLE = Path(__file__).parent / "fixtures" / "sample.txt"

TRAITS = {
    "f_voice": {"gender": "f", "accent": "us", "age": "adult"},
    "f_voice_2": {"gender": "f", "accent": "gb", "age": "adult"},
    "m_voice": {"gender": "m", "accent": "gb", "age": "adult"},
    "n_voice": {"gender": "unknown", "accent": "us", "age": "adult"},
}
PRESETS = ["base", "f_voice", "f_voice_2", "m_voice", "n_voice"]


def _work(conn, series_id: str, title: str) -> dict:
    return db.create_work(conn, title=title, author="Test Author", language="en",
                          rights_basis="public_domain_us", series_id=series_id)


def _preset(conn, work_id: str, name: str) -> str | None:
    character = next(c for c in db.list_characters(conn, work_id)
                     if c["canonical_name"] == name)
    profile = next(p for p in db.list_voice_profiles(conn, work_id)
                   if p["character_id"] == character["id"])
    return profile["preset_id"]


def test_character_voice_carries_to_the_next_book(engine) -> None:
    with engine.begin() as conn:
        series = db.get_or_create_series(conn, title="The Orchard Saga",
                                         author="Test Author")
        first = _work(conn, series["id"], "The Orchard")
        db.insert_characters(conn, first["id"], [
            {"name": "Alice", "persona": {"gender_presentation": "f",
                                          "gender_confidence": 0.9,
                                          "accent_hint": "us"}},
            {"name": "Bob", "persona": {"gender_presentation": "m",
                                        "gender_confidence": 0.9,
                                        "accent_hint": "gb"}},
        ])
        db.ensure_voices(conn, first["id"], "test-model", PRESETS,
                         voice_traits=TRAITS)
        alice_first = _preset(conn, first["id"], "Alice")
        bob_first = _preset(conn, first["id"], "Bob")

        second = _work(conn, series["id"], "The Orchard at Dusk")
        db.insert_characters(conn, second["id"], [
            {"name": "Alice", "persona": {"gender_presentation": "f",
                                          "gender_confidence": 0.9,
                                          "accent_hint": "us"}},
            {"name": "Carol", "persona": {"gender_presentation": "f",
                                          "gender_confidence": 0.9}},
        ])
        db.ensure_voices(conn, second["id"], "test-model", PRESETS,
                         voice_traits=TRAITS)
        alice_second = _preset(conn, second["id"], "Alice")
        carol_second = _preset(conn, second["id"], "Carol")

        alice_links = [
            c["series_character_id"]
            for work in (first, second)
            for c in db.list_characters(conn, work["id"])
            if c["canonical_name"] == "Alice"
        ]
        identities = db.list_series_characters(conn, series["id"])

    # Within-book variety is preserved (Alice and Bob differ), but Alice is identical
    # in book two because the series identity owns the preset.
    assert alice_first != bob_first
    assert alice_second == alice_first
    assert carol_second != alice_second
    assert len(set(alice_links)) == 1
    assert len(identities) == 3


def test_aliases_match_the_same_series_character(engine) -> None:
    with engine.begin() as conn:
        series = db.get_or_create_series(conn, title="Pemberley", author=None)
        first = _work(conn, series["id"], "Pride")
        db.insert_characters(conn, first["id"], [{
            "name": "Mr. Darcy", "aliases": ["Darcy", "Fitzwilliam"],
            "persona": {"gender_presentation": "m", "gender_confidence": 0.9},
        }])
        db.ensure_voices(conn, first["id"], "test-model", PRESETS,
                         voice_traits=TRAITS)
        first_link = next(c["series_character_id"]
                          for c in db.list_characters(conn, first["id"]))

        second = _work(conn, series["id"], "Prejudice")
        db.insert_characters(conn, second["id"], [{
            "name": "Darcy", "persona": {"gender_presentation": "m",
                                         "gender_confidence": 0.9},
        }])
        db.ensure_voices(conn, second["id"], "test-model", PRESETS,
                         voice_traits=TRAITS)
        second_link = next(c["series_character_id"]
                           for c in db.list_characters(conn, second["id"]))
        identities = db.list_series_characters(conn, series["id"])

    assert first_link == second_link
    assert len(identities) == 1


def test_merge_folds_identities_and_adopts_the_voice(engine) -> None:
    with engine.begin() as conn:
        series = db.get_or_create_series(conn, title="Merge", author=None)
        first = _work(conn, series["id"], "One")
        db.insert_characters(conn, first["id"], [{"name": "Lizzy"}])
        db.ensure_voices(conn, first["id"], "test-model", PRESETS, voice_traits=TRAITS)
        source = next(c for c in db.list_characters(conn, first["id"]))
        source_binding = next(
            row for row in db.list_series_characters(conn, series["id"])
            if row["id"] == source["series_character_id"])

        second = _work(conn, series["id"], "Two")
        db.insert_characters(conn, second["id"], [{"name": "Elizabeth"}])
        target = next(c for c in db.list_characters(conn, second["id"]))
        db.merge_series_characters(
            conn, source["series_character_id"], target["series_character_id"])
        merged = db.list_series_characters(conn, series["id"])
        links = {c["series_character_id"]
                 for work in (first, second)
                 for c in db.list_characters(conn, work["id"])}

    assert len(merged) == 1
    assert merged[0]["id"] == target["series_character_id"]
    assert "Lizzy" in merged[0]["aliases"]
    assert merged[0]["preset_id"] == source_binding["preset_id"]
    assert links == {target["series_character_id"]}


def test_upload_and_admin_link_expose_the_series(settings) -> None:
    client = TestClient(create_app(settings))
    response = client.post(
        "/api/v1/books",
        files={"file": ("series.txt", SAMPLE.read_bytes(), "text/plain")},
        data={"title": "The Orchard", "author": "Test Author",
              "rights_basis": "public_domain_us",
              "series_title": "The Orchard Saga", "series_position": "1"},
    )
    assert response.status_code == 201, response.text
    book_id = response.json()["book_id"]

    detail = client.get(f"/api/v1/books/{book_id}").json()
    assert detail["work"]["series_title"] == "The Orchard Saga"
    assert detail["work"]["series_position"] == 1

    listing = client.get("/api/v1/admin/series").json()["items"]
    series = next(item for item in listing if item["title"] == "The Orchard Saga")
    assert series["works"] >= 1

    detail = client.get(f"/api/v1/admin/series/{series['id']}").json()
    assert detail["series"]["title"] == "The Orchard Saga"
    assert detail["works"][0]["id"] == book_id

    # Linking an existing book without a series creates it and audits the change.
    second = client.post(
        "/api/v1/books",
        files={"file": ("second.txt", SAMPLE.read_bytes(), "text/plain")},
        data={"title": "A Second Book", "author": "Test Author",
              "rights_basis": "public_domain_us"},
    ).json()
    linked = client.put(
        f"/api/v1/admin/works/{second['book_id']}/series",
        json={"title": "Another Shelf", "position": 2, "reason": "curator"},
    )
    assert linked.status_code == 200, linked.text
    assert linked.json()["series_title"] == "Another Shelf"
    assert linked.json()["series_position"] == 2

    trail = client.get("/api/v1/admin/audit",
                       params={"action": "work.series.set"}).json()["items"]
    assert trail[0]["target_id"] == second["book_id"]
    assert trail[0]["reason"] == "curator"

    # Unlinking with no title restores a standalone book.
    unlinked = client.put(
        f"/api/v1/admin/works/{second['book_id']}/series", json={})
    assert unlinked.status_code == 200, unlinked.text
    assert unlinked.json()["series_id"] is None
