"""Account-scoped books and narration: onboarding, ``/me``, per-user LLM routing.

These tests exercise the boundary between a normal account and the administrator:
every account sees only its own books and its own provider, while the admin console may
inspect metadata for oversight without ever exposing a key.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import aab_db as db
import sqlalchemy as sa
from aab_llm import registry as llm_registry
from services.api.app import create_app
from services.worker.worker import main as worker_main

SAMPLE = Path(__file__).parent / "fixtures" / "sample.txt"
SECRET = "test-jwt-secret-at-least-32-bytes-long!!"
OP_TOKEN = "opsecret"
# A public literal address: getaddrinfo resolves it without touching DNS.
PUBLIC_BASE = "https://93.184.216.34/v1"
USER_KEY = "sk-account-secret-9876"
ADMIN_KEY = "sk-admin-secret-4321"


@pytest.fixture()
def auth_settings(settings):
    return dataclasses.replace(settings, jwt_secret=SECRET, admin_token=OP_TOKEN)


def make_client(settings) -> TestClient:
    return TestClient(create_app(settings))


def register(client: TestClient, email: str, *, admin: bool = False) -> dict:
    response = client.post("/api/v1/auth/register",
                           json={"email": email, "password": "password1234"})
    assert response.status_code == 201, response.text
    body = response.json()
    if admin:
        # No HTTP route grants admin: promote out of band, then sign in again.
        with client.app.state.engine.begin() as conn:
            user = db.get_user_by_email(conn, email)
            conn.execute(sa.text("UPDATE users SET role='admin' WHERE id=:id"), {"id": user["id"]})
        login = client.post("/api/v1/auth/login",
                            json={"email": email, "password": "password1234"})
        assert login.status_code == 200, login.text
        body = login.json()
    return body


def auth_header(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def op_header() -> dict:
    return {"x-admin-token": OP_TOKEN}


def upload(client: TestClient, token: str, *, rights: str = "user_owned") -> dict:
    response = client.post(
        "/api/v1/books",
        files={"file": ("sample.txt", SAMPLE.read_bytes(), "text/plain")},
        data={"rights_basis": rights}, headers=auth_header(token))
    assert response.status_code == 201, response.text
    return response.json()


def save_provider(client: TestClient, token: str, *, base_url: str = PUBLIC_BASE,
                  model: str = "account-model", api_key: str = USER_KEY) -> dict:
    response = client.put("/api/v1/me/llm/config", headers=auth_header(token), json={
        "kind": "openai_compatible", "base_url": base_url, "model": model,
        "api_key": api_key, "timeout_s": 30, "max_tokens": 800,
        "context_window": 8192,
    })
    assert response.status_code == 200, response.text
    return response.json()


# ---------------------------------------------------------------- onboarding

def test_onboarding_is_recorded_once_per_account(auth_settings) -> None:
    client = make_client(auth_settings)
    user = register(client, "new@example.com")
    assert user["user"]["onboarding_complete"] is False
    headers = auth_header(user["access_token"])

    first = client.post("/api/v1/auth/onboarding/complete", headers=headers)
    assert first.status_code == 200, first.text
    assert first.json()["onboarding_complete"] is True

    second = client.post("/api/v1/auth/onboarding/complete", headers=headers)
    assert second.status_code == 200, second.text
    assert second.json()["onboarding_complete"] is True

    me = client.get("/api/v1/auth/me", headers=headers).json()
    assert me["onboarding_complete"] is True
    with client.app.state.engine.connect() as conn:
        stored = db.get_user(conn, user["user"]["id"])
    assert stored["onboarded_at"] is not None

    # Another account is unaffected by the first one's guide.
    other = register(client, "other@example.com")
    assert other["user"]["onboarding_complete"] is False
    assert client.post("/api/v1/auth/onboarding/complete").status_code == 401


# ---------------------------------------------------------------- own books

def test_my_books_lists_only_owned_works_including_deleted(auth_settings) -> None:
    client = make_client(auth_settings)
    register(client, "admin@example.com")
    alice = register(client, "alice@example.com")
    bob = register(client, "bob@example.com")
    alice_h = auth_header(alice["access_token"])
    bob_h = auth_header(bob["access_token"])

    alice_book = upload(client, alice["access_token"])["book_id"]
    bob_book = upload(client, bob["access_token"])["book_id"]

    mine = client.get("/api/v1/me/books", headers=alice_h)
    assert mine.status_code == 200
    items = mine.json()["items"]
    assert [item["id"] for item in items] == [alice_book]
    assert items[0]["deleted_at"] is None

    bob_items = client.get("/api/v1/me/books", headers=bob_h).json()["items"]
    assert [item["id"] for item in bob_items] == [bob_book]

    # "Delete" is a per-account hide; the owner's page still shows it as deleted.
    hidden = client.post(f"/api/v1/library/works/{alice_book}/hide", headers=alice_h)
    assert hidden.status_code == 204, hidden.text
    deleted = client.get("/api/v1/me/books", headers=alice_h).json()["items"]
    assert deleted[0]["id"] == alice_book
    assert deleted[0]["deleted_at"] is not None
    # Another account's page and the public catalogue do not change.
    assert client.get("/api/v1/me/books", headers=bob_h).json()["items"][0]["deleted_at"] is None
    assert alice_book not in {book["id"] for book in
                              client.get("/api/v1/me/books", headers=bob_h).json()["items"]}

    restored = client.delete(f"/api/v1/library/works/{alice_book}/hide", headers=alice_h)
    assert restored.status_code == 204, restored.text
    after = client.get("/api/v1/me/books", headers=alice_h).json()["items"]
    assert after[0]["deleted_at"] is None

    # An operator token is not an account and cannot read someone else's page.
    assert client.get("/api/v1/me/books", headers=op_header()).status_code == 401
    assert client.get("/api/v1/me/books").status_code == 401


def test_admin_works_show_owner_email_but_not_credentials(auth_settings) -> None:
    client = make_client(auth_settings)
    register(client, "admin@example.com")
    alice = register(client, "alice@example.com")
    save_provider(client, alice["access_token"])
    alice_book = upload(client, alice["access_token"])["book_id"]

    response = client.get("/api/v1/admin/works", headers=op_header())
    assert response.status_code == 200, response.text
    item = next(work for work in response.json()["items"] if work["id"] == alice_book)
    assert item["owner_id"] == alice["user"]["id"]
    assert item["owner_email"] == "alice@example.com"
    assert USER_KEY not in response.text
    assert "api_key_enc" not in response.text


# ---------------------------------------------------------------- events + attribution

def test_jobs_record_the_requesting_account(auth_settings) -> None:
    client = make_client(auth_settings)
    register(client, "admin@example.com")
    alice = register(client, "alice@example.com")
    upload(client, alice["access_token"])

    with client.app.state.engine.connect() as conn:
        jobs = db.list_jobs(conn)["items"]
    ingest = next(job for job in jobs if job["kind"] == "ingest.revision")
    assert ingest["requested_by"] == alice["user"]["id"]

    # The worker binds that attribution around every handler so route resolution knows
    # whose private provider to use.
    seen: dict[str, str | None] = {}

    def handler(_engine, _job, _settings) -> None:
        seen["user"] = llm_registry._REQUEST_USER.get()

    wrapped = worker_main._with_request_user(handler)
    wrapped(None, {"requested_by": alice["user"]["id"]}, None)
    assert seen["user"] == alice["user"]["id"]
    assert llm_registry._REQUEST_USER.get() is None


# ---------------------------------------------------------------- per-user provider

def test_private_provider_routes_only_that_accounts_work(auth_settings) -> None:
    client = make_client(auth_settings)
    admin = register(client, "admin@example.com", admin=True)
    alice = register(client, "alice@example.com")
    bob = register(client, "bob@example.com")
    engine = client.app.state.engine

    status = save_provider(client, alice["access_token"], model="alice-model")
    assert status["configured"] is True
    assert status["config"]["model"] == "alice-model"
    assert status["config"]["has_key"] is True
    assert status["config"]["key_hint"].endswith("9876")

    # Administrators keep using the shared configuration even when they save one.
    save_provider(client, admin["access_token"], model="admin-model")

    alice_cfg = llm_registry.load(engine, auth_settings, user_id=alice["user"]["id"])
    private_id = f"user:{alice['user']['id']}"
    assert private_id in alice_cfg.providers
    for task in db.LLM_TASKS:
        assert alice_cfg.route(task)["provider_id"] == private_id
        assert [(row["id"], model) for row, model in alice_cfg.chain(task)] == [
            (private_id, "alice-model")]

    bob_cfg = llm_registry.load(engine, auth_settings, user_id=bob["user"]["id"])
    assert private_id not in bob_cfg.providers
    assert bob_cfg.chain("chapters")
    assert all(row["id"] != private_id for row, _model in bob_cfg.chain("chapters"))

    admin_cfg = llm_registry.load(engine, auth_settings, user_id=admin["user"]["id"])
    assert f"user:{admin['user']['id']}" not in admin_cfg.providers
    assert all(row["id"] != f"user:{admin['user']['id']}"
               for row, _model in admin_cfg.chain("chapters"))

    # The worker resolves the requester from the context var when no explicit id is given.
    with llm_registry.request_user(alice["user"]["id"]):
        request_cfg = llm_registry.load(engine, auth_settings)
    assert request_cfg.route("cast")["provider_id"] == private_id


def test_shared_access_off_leaves_accounts_without_a_provider_unrouted(auth_settings) -> None:
    client = make_client(auth_settings)
    admin = register(client, "admin@example.com", admin=True)
    alice = register(client, "alice@example.com")
    bob = register(client, "bob@example.com")
    engine = client.app.state.engine
    save_provider(client, alice["access_token"])

    # Seed the shared routes so the checks below distinguish "off" from "not configured".
    admin_cfg = llm_registry.load(engine, auth_settings, user_id=admin["user"]["id"])
    assert admin_cfg.chain("chapters")

    saved = client.put("/api/v1/admin/llm/shared-access", headers=op_header(),
                       json={"enabled": False, "reason": "test policy"})
    assert saved.status_code == 200, saved.text
    assert saved.json()["enabled"] is False
    with engine.connect() as conn:
        assert db.llm_shared_access(conn) is False

    bob_status = client.get("/api/v1/me/llm/config",
                            headers=auth_header(bob["access_token"])).json()
    assert bob_status["shared_access"] is False
    assert bob_status["shared_model"] is None
    assert bob_status["can_prepare"] is False
    bob_cfg = llm_registry.load(engine, auth_settings, user_id=bob["user"]["id"])
    assert bob_cfg.routes == {}

    alice_cfg = llm_registry.load(engine, auth_settings, user_id=alice["user"]["id"])
    assert alice_cfg.route("chapters")["provider_id"] == f"user:{alice['user']['id']}"
    admin_cfg = llm_registry.load(engine, auth_settings, user_id=admin["user"]["id"])
    assert admin_cfg.chain("chapters")

    with engine.connect() as conn:
        actions = db.list_admin_actions(conn, limit=20)
    assert any(action["action"] == "llm.shared_access" for action in actions)

    reopened = client.put("/api/v1/admin/llm/shared-access", headers=op_header(),
                          json={"enabled": True})
    assert reopened.status_code == 200, reopened.text
    bob_status = client.get("/api/v1/me/llm/config",
                            headers=auth_header(bob["access_token"])).json()
    assert bob_status["shared_access"] is True
    assert bob_status["can_prepare"] is True


def test_user_provider_rejects_private_networks_unless_enabled(auth_settings) -> None:
    client = make_client(auth_settings)
    user = register(client, "ssrf@example.com")
    headers = auth_header(user["access_token"])

    for base_url in ("http://127.0.0.1:11434", "http://localhost:11434",
                     "http://192.168.1.14:11011/v1"):
        response = client.put("/api/v1/me/llm/config", headers=headers, json={
            "kind": "openai_compatible", "base_url": base_url, "model": "local",
        })
        assert response.status_code == 422, (base_url, response.text)
        assert response.json()["code"] == "invalid_input"

    # A self-hoster can opt in to LAN endpoints explicitly.
    permissive = dataclasses.replace(auth_settings, llm_allow_private_urls=True)
    local_client = make_client(permissive)
    local_user = register(local_client, "lan@example.com")
    saved = local_client.put("/api/v1/me/llm/config",
                             headers=auth_header(local_user["access_token"]), json={
                                 "kind": "ollama", "base_url": "http://192.168.1.14:11011",
                                 "model": "local-model",
                             })
    assert saved.status_code == 200, saved.text
    assert saved.json()["configured"] is True


# ---------------------------------------------------------------- secret hygiene

def test_saving_without_a_new_key_keeps_the_stored_one(auth_settings) -> None:
    client = make_client(auth_settings)
    user = register(client, "keys@example.com")
    headers = auth_header(user["access_token"])
    save_provider(client, user["access_token"])

    updated = client.put("/api/v1/me/llm/config", headers=headers, json={
        "kind": "openai_compatible", "base_url": PUBLIC_BASE,
        "model": "renamed-model", "timeout_s": 30, "max_tokens": 800,
    })
    assert updated.status_code == 200, updated.text
    assert updated.json()["config"]["model"] == "renamed-model"
    assert updated.json()["config"]["has_key"] is True
    assert updated.json()["config"]["key_hint"].endswith("9876")

    cleared = client.put("/api/v1/me/llm/config", headers=headers, json={
        "kind": "openai_compatible", "base_url": PUBLIC_BASE,
        "model": "renamed-model", "api_key": "",
    })
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["config"]["has_key"] is False


def test_account_provider_and_shared_route_never_expose_secrets(auth_settings) -> None:
    client = make_client(auth_settings)
    admin = register(client, "admin@example.com")
    alice = register(client, "alice@example.com")
    alice_h = auth_header(alice["access_token"])

    # The administrator's shared route has its own address and key.
    provider = client.post("/api/v1/admin/llm/providers", headers=op_header(), json={
        "name": "shared-router", "kind": "openai_compatible",
        "base_url": "http://198.51.100.7:11011/v1", "default_model": "shared-model",
        "api_key": ADMIN_KEY, "timeout_s": 30, "max_tokens": 800, "enabled": True,
    })
    assert provider.status_code == 201, provider.text
    provider_id = provider.json()["id"]
    route = client.put("/api/v1/admin/llm/routes/chapters", headers=op_header(),
                       json={"provider_id": provider_id, "model": "shared-model"})
    assert route.status_code == 200, route.text

    status = client.get("/api/v1/me/llm/config", headers=alice_h)
    assert status.status_code == 200, status.text
    body = status.json()
    assert body["shared_access"] is True
    assert body["shared_model"] == "shared-router · shared-model"
    # The shared address and credential stay server-side.
    assert "198.51.100.7" not in status.text
    assert ADMIN_KEY not in status.text

    saved = save_provider(client, alice["access_token"])
    assert USER_KEY not in str(saved)
    assert "api_key_enc" not in str(saved)

    config = client.get("/api/v1/me/llm/config", headers=alice_h)
    assert USER_KEY not in config.text
    assert "api_key_enc" not in config.text
    assert config.json()["config"]["key_hint"].endswith("9876")

    oversight = client.get("/api/v1/admin/llm/config", headers=op_header())
    assert oversight.status_code == 200, oversight.text
    assert USER_KEY not in oversight.text
    assert ADMIN_KEY not in oversight.text
    assert "api_key_enc" not in oversight.text
    entry = next(item for item in oversight.json()["user_configs"]
                 if item["user_id"] == alice["user"]["id"])
    assert entry["email"] == "alice@example.com"
    assert entry["has_key"] is True
    assert entry["key_hint"].endswith("9876")
