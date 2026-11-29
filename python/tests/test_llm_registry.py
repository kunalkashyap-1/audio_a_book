"""Provider registry, encrypted keys, structure hints and cast hygiene."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import aab_db as db
from aab_core import secretbox
from aab_ingest import split_chapters
from aab_llm.llama_server import LlamaServerProvider
from aab_story import extract_cast
from services.api.app import create_app

PROVIDER = {
    "name": "router",
    "kind": "openai_compatible",
    "base_url": "http://192.168.1.14:11011/v1",
    "default_model": "auto",
    "api_key": "sk-secret-abcd1234",
    "timeout_s": 90,
    "max_tokens": 1200,
    "enabled": True,
}


def test_secretbox_roundtrip_and_wrong_key(tmp_path):
    token = secretbox.encrypt("sk-live-value", home=tmp_path)
    assert token.startswith("enc:v1:")
    assert "sk-live-value" not in token
    assert secretbox.decrypt(token, home=tmp_path) == "sk-live-value"

    other = tmp_path / "other"
    with pytest.raises(secretbox.SecretError):
        secretbox.decrypt(token, home=other)


def test_admin_llm_provider_key_is_write_only(settings, engine):
    client = TestClient(create_app(settings))
    response = client.post("/api/v1/admin/llm/providers", json=PROVIDER)
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["has_key"] is True
    assert body["key_hint"].endswith("1234")
    assert "sk-secret" not in response.text

    with engine.connect() as conn:
        row = db.get_llm_provider(conn, body["id"])
    assert row["api_key_enc"].startswith("enc:v1:")
    assert "sk-secret" not in row["api_key_enc"]

    listed = client.get("/api/v1/admin/llm/config").json()
    assert listed["providers"][0]["id"] == body["id"]
    assert "sk-secret" not in str(listed)
    audit = client.get("/api/v1/admin/audit").json()["items"]
    assert any(item["action"] == "llm.provider.create" for item in audit)


def test_provider_probe_persists_reasoning_capability(settings, engine, monkeypatch):
    monkeypatch.setattr(LlamaServerProvider, "probe", lambda self: (True, ""))
    monkeypatch.setattr(LlamaServerProvider, "probe_reasoning", lambda self: {
        "reasoning_off": "chat_template_no_thinking",
        "knobs": {"chat_template_no_thinking": {"ok": True, "reasoning_chars": 0}},
    })
    client = TestClient(create_app(settings))
    provider = client.post("/api/v1/admin/llm/providers", json=PROVIDER).json()
    response = client.post(f"/api/v1/admin/llm/providers/{provider['id']}/probe")
    assert response.status_code == 200, response.text
    assert response.json()["reasoning"]["reasoning_off"] == "chat_template_no_thinking"
    with engine.connect() as conn:
        row = db.get_llm_provider(conn, provider["id"])
    assert row["capabilities"]["reasoning_off"] == "chat_template_no_thinking"
    actions = client.get("/api/v1/admin/audit").json()["items"]
    assert any(item["action"] == "llm.provider.reasoning_probe"
               and item["target_id"] == provider["id"] for item in actions)


def test_provider_probe_clears_a_stale_reasoning_capability(settings, engine, monkeypatch):
    monkeypatch.setattr(LlamaServerProvider, "probe", lambda self: (True, ""))
    monkeypatch.setattr(LlamaServerProvider, "probe_reasoning", lambda self: {
        "reasoning_off": None,
        "baseline": {"ok": True, "completion_tokens": 48, "reasoning_chars": 190},
        "knobs": {"reasoning_disabled": {"ok": True, "completion_tokens": 48,
                                          "reasoning_chars": 190}},
    })
    client = TestClient(create_app(settings))
    provider = client.post("/api/v1/admin/llm/providers", json={
        **PROVIDER, "capabilities": {"reasoning_off": "reasoning_disabled"},
    }).json()
    assert provider["capabilities"]["reasoning_off"] == "reasoning_disabled"

    response = client.post(f"/api/v1/admin/llm/providers/{provider['id']}/probe")
    assert response.status_code == 200, response.text
    assert response.json()["reasoning"]["reasoning_off"] is None
    with engine.connect() as conn:
        row = db.get_llm_provider(conn, provider["id"])
    assert "reasoning_off" not in (row["capabilities"] or {})
    actions = client.get("/api/v1/admin/audit").json()["items"]
    assert any(item["action"] == "llm.provider.reasoning_probe"
               and item["target_id"] == provider["id"] for item in actions)


def test_inconclusive_reasoning_probe_keeps_the_stored_knob(settings, engine, monkeypatch):
    monkeypatch.setattr(LlamaServerProvider, "probe", lambda self: (True, ""))
    monkeypatch.setattr(LlamaServerProvider, "probe_reasoning", lambda self: {
        "reasoning_off": None,
        "baseline": {"ok": False, "error": "TimeoutError"},
        "knobs": {"reasoning_disabled": {"ok": False, "error": "TimeoutError"}},
    })
    client = TestClient(create_app(settings))
    provider = client.post("/api/v1/admin/llm/providers", json={
        **PROVIDER, "capabilities": {"reasoning_off": "reasoning_disabled"},
    }).json()
    response = client.post(f"/api/v1/admin/llm/providers/{provider['id']}/probe")
    assert response.status_code == 200, response.text
    with engine.connect() as conn:
        row = db.get_llm_provider(conn, provider["id"])
    assert row["capabilities"]["reasoning_off"] == "reasoning_disabled"


def test_route_blocks_delete_and_is_audited(settings):
    client = TestClient(create_app(settings))
    provider = client.post("/api/v1/admin/llm/providers", json=PROVIDER).json()

    saved = client.put("/api/v1/admin/llm/routes/cast", json={
        "provider_id": provider["id"], "model": "auto",
    })
    assert saved.status_code == 200, saved.text
    assert saved.json()["provider_name"] == "router"

    blocked = client.delete(f"/api/v1/admin/llm/providers/{provider['id']}")
    assert blocked.status_code == 409

    actions = client.get("/api/v1/admin/audit").json()["items"]
    assert any(item["action"] == "llm.route.set" for item in actions)


def test_structure_hints_strip_merged_pov_labels():
    body = (" Smell, the first of my senses, told me she was near and I turned toward the "
            "sound of her steps in the hallway.")
    text = "\n\n".join(
        f"Chapter {index}\n\nThe {label}{body}"
        for index, label in [(1, "Diamond"), (2, "Hunter"), (3, "Diamond"),
                             (4, "Hunter"), (5, "Diamond")])
    chapters = split_chapters(text)
    assert [chapter.pov_label for chapter in chapters] == [
        "The Diamond", "The Hunter", "The Diamond", "The Hunter", "The Diamond"]
    assert all(chapter.structure_source == "prefix" for chapter in chapters)
    assert all(not chapter.text.startswith("The Diamond") for chapter in chapters)
    assert all(not chapter.text.startswith("The Hunter") for chapter in chapters)


def test_structure_hints_strip_standalone_labels_before_lowercase_prose():
    # PDF drop caps often remove the first letter of the line after a POV label.
    body = ("can save you. Something shakes me and the room goes quiet again while "
            "the rain keeps falling against the glass.")
    text = "\n\n".join(
        f"Chapter {index}\n\n{label}\n\n{body}"
        for index, label in [(1, "The Diamond"), (2, "The Hunter"), (3, "The Diamond"),
                             (4, "The Hunter"), (5, "The Diamond")])
    chapters = split_chapters(text)
    assert [chapter.pov_label for chapter in chapters] == [
        "The Diamond", "The Hunter", "The Diamond", "The Hunter", "The Diamond"]
    assert all(chapter.structure_source == "prefix" for chapter in chapters)
    assert all(chapter.text.startswith("can save you.") for chapter in chapters)
    assert all("The Diamond" not in chapter.text and "The Hunter" not in chapter.text
               for chapter in chapters)


def test_cast_hygiene_drops_sentence_initial_noise():
    text = ('Society is cruel. Society is cold. Society is loud. '
            '"Wait," Addie said. Addie looked at Jay. Jay smiled at Addie. '
            'Addie nodded at Jay.')
    cast = extract_cast(text)
    assert "Addie" in cast.names
    assert "Jay" in cast.names
    assert "Society" not in cast.names
