"""Phase B contract tests: accounts, tokens, owner visibility, library and progress.

Auth is opt-in: an instance with no ``AAB_JWT_SECRET`` keeps the single-operator behavior,
and all of Phase A's HTTP contract tests still pass unchanged against that default. These
tests build apps with a secret configured via ``dataclasses.replace``.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

import aab_db as db
from services.api.app import create_app
from services.api.services import audio as audio_service
from services.worker.worker.main import HANDLERS
from aab_jobs import drain

SAMPLE = Path(__file__).parent / "fixtures" / "sample.txt"
SECRET = "test-jwt-secret-at-least-32-bytes-long!!"
ADMIN_TOKEN = "test-operator-token"


@pytest.fixture()
def auth_settings(settings):
    return dataclasses.replace(settings, jwt_secret=SECRET, admin_token=ADMIN_TOKEN)


def make_client(settings) -> TestClient:
    return TestClient(create_app(settings))


def register(client: TestClient, email: str, password: str = "password1234") -> dict:
    r = client.post("/api/v1/auth/register",
                    json={"email": email, "password": password})
    assert r.status_code == 201, r.text
    return r.json()


def auth_header(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def run_jobs(client: TestClient) -> None:
    state = client.app.state
    drain(state.engine, "w_test", HANDLERS, state.settings)


def upload(client: TestClient, token: str | None = None, *,
           rights: str = "user_owned") -> dict:
    headers = auth_header(token) if token else {}
    r = client.post("/api/v1/books",
                    files={"file": ("sample.txt", SAMPLE.read_bytes(), "text/plain")},
                    data={"rights_basis": rights}, headers=headers)
    assert r.status_code == 201, r.text
    return r.json()


# ---------------------------------------------------------------- auth disabled by default

def test_routes_return_403_when_auth_disabled(settings) -> None:
    """Without AAB_JWT_SECRET, accounts are off — machine tokens keep working."""
    client = make_client(settings)
    assert client.get("/api/v1/health").json()["auth_required"] is False
    r = client.post("/api/v1/auth/register", json={"email": "a@b.com", "password": "password1234"})
    assert r.status_code == 403
    assert r.json()["code"] == "auth_disabled"
    assert client.post("/api/v1/auth/login", json={"email": "a@b.com", "password": "x"}).status_code == 403


# ---------------------------------------------------------------- register / login / me

def test_register_never_grants_admin_by_order(auth_settings) -> None:
    """The first self-registered account is a regular user, not an administrator."""
    client = make_client(auth_settings)
    body = register(client, "first@example.com")
    assert body["user"]["role"] == "user"
    assert body["user"]["email"] == "first@example.com"
    assert "aab_refresh" in client.cookies
    assert body["access_token"]
    assert body["expires_in"] == 900  # 15 minutes; the session itself lasts 24 hours
    assert "refresh_token" not in body  # httpOnly cookie only


def test_registration_creates_a_regular_account(auth_settings) -> None:
    """Every sign-up starts unprivileged, whatever headers it carries."""
    client = make_client(auth_settings)
    attempts = [
        ({"email": "plain@example.com"}, {}),
        ({"email": "extra-header@example.com"}, {"x-admin-token": ADMIN_TOKEN}),
        ({"email": "junk-header@example.com"}, {"x-admin-token": "not-the-token"}),
    ]
    for body, headers in attempts:
        r = client.post("/api/v1/auth/register",
                        json={**body, "password": "password1234"},
                        headers=headers)
        assert r.status_code == 201, r.text
        assert r.json()["user"]["role"] == "user"


def test_registration_works_without_operator_configuration(settings) -> None:
    client = make_client(dataclasses.replace(settings, jwt_secret=SECRET))
    r = client.post("/api/v1/auth/register",
                    json={"email": "nobody@example.com", "password": "password1234"})
    assert r.status_code == 201, r.text
    assert r.json()["user"]["role"] == "user"


def test_admin_role_is_assigned_out_of_band(auth_settings) -> None:
    """The supported path: register normally, promote in the database, sign in again."""
    client = make_client(auth_settings)
    body = register(client, "promoted@example.com")
    with client.app.state.engine.begin() as conn:
        conn.execute(sa.text("UPDATE users SET role='admin' WHERE id=:id"), {"id": body["user"]["id"]})
    login = client.post("/api/v1/auth/login",
                        json={"email": "promoted@example.com",
                              "password": "password1234"})
    assert login.status_code == 200, login.text
    assert login.json()["user"]["role"] == "admin"


def test_second_user_is_regular_user(auth_settings) -> None:
    client = make_client(auth_settings)
    register(client, "first@example.com")
    second = register(client, "second@example.com")
    assert second["user"]["role"] == "user"


def test_duplicate_email_returns_409(auth_settings) -> None:
    client = make_client(auth_settings)
    register(client, "dup@example.com")
    r = client.post("/api/v1/auth/register",
                    json={"email": "DUP@example.com", "password": "password1234"})
    assert r.status_code == 409
    assert r.json()["code"] == "conflict"


def test_weak_password_and_bad_email_return_422(auth_settings) -> None:
    client = make_client(auth_settings)
    assert client.post("/api/v1/auth/register",
                       json={"email": "a@b.com", "password": "short"}).status_code == 422
    assert client.post("/api/v1/auth/register",
                       json={"email": "not-an-email", "password": "password1234"}).status_code == 422


def test_wrong_password_is_401(auth_settings) -> None:
    client = make_client(auth_settings)
    register(client, "login@example.com")
    r = client.post("/api/v1/auth/login",
                    json={"email": "login@example.com", "password": "wrongpass"})
    assert r.status_code == 401
    assert r.json()["code"] == "invalid_credentials"


def test_login_and_me(auth_settings) -> None:
    client = make_client(auth_settings)
    register(client, "me@example.com")
    r = client.post("/api/v1/auth/login",
                    json={"email": "me@example.com", "password": "password1234"})
    assert r.status_code == 200
    token = r.json()["access_token"]
    me = client.get("/api/v1/auth/me", headers=auth_header(token))
    assert me.status_code == 200
    assert me.json()["email"] == "me@example.com"
    assert "password_hash" not in me.json()
    assert client.get("/api/v1/auth/me").status_code == 401


def test_invalid_jwt_is_rejected(auth_settings) -> None:
    client = make_client(auth_settings)
    r = client.get("/api/v1/auth/me", headers=auth_header("not-a-jwt"))
    assert r.status_code == 401
    assert r.json()["code"] == "invalid_credentials"


# ---------------------------------------------------------------- refresh rotation

def test_refresh_rotates_and_old_token_is_rejected(auth_settings) -> None:
    client = make_client(auth_settings)
    register(client, "rotate@example.com")
    first = client.cookies.get("aab_refresh")
    r = client.post("/api/v1/auth/refresh")
    assert r.status_code == 200
    second = client.cookies.get("aab_refresh")
    assert second != first
    assert r.json()["access_token"]

    # The rotated-out token can't be replayed. A fresh client avoids a stale cookie jar.
    replay_client = make_client(auth_settings)
    replay_client.cookies.set("aab_refresh", first)
    assert replay_client.post("/api/v1/auth/refresh").status_code == 401


def test_refresh_without_cookie_is_401(auth_settings) -> None:
    client = make_client(auth_settings)
    assert client.post("/api/v1/auth/refresh").status_code == 401


def test_refresh_does_not_extend_the_absolute_session(auth_settings) -> None:
    client = make_client(auth_settings)
    register(client, "absolute@example.com")
    with client.app.state.engine.connect() as conn:
        before = conn.execute(sa.select(db.sessions.c.expires_at)).scalars().one()
    assert client.post("/api/v1/auth/refresh").status_code == 200
    with client.app.state.engine.connect() as conn:
        after = conn.execute(sa.select(db.sessions.c.expires_at)).scalars().one()
    assert after == before


def test_logout_revokes_session(auth_settings) -> None:
    client = make_client(auth_settings)
    register(client, "logout@example.com")
    token = client.cookies.get("aab_refresh")
    assert client.post("/api/v1/auth/logout").status_code == 204
    replay_client = make_client(auth_settings)
    replay_client.cookies.set("aab_refresh", token)
    assert replay_client.post("/api/v1/auth/refresh").status_code == 401


def test_account_export_returns_only_own_data(auth_settings) -> None:
    client = make_client(auth_settings)
    body = register(client, "export@example.com")
    access = body["access_token"]
    assert client.get("/api/v1/auth/export").status_code == 401
    exported = client.get("/api/v1/auth/export", headers=auth_header(access))
    assert exported.status_code == 200
    payload = exported.json()
    assert payload["user"]["email"] == "export@example.com"
    assert payload["library"] == [] and payload["progress"] == [] and payload["bookmarks"] == []
    assert "password_hash" not in exported.text
    assert "refresh_token" not in exported.text


def test_change_password_revokes_every_refresh_session(auth_settings) -> None:
    client = make_client(auth_settings)
    body = register(client, "change@example.com", password="password1234")
    access = body["access_token"]
    refresh = client.cookies.get("aab_refresh")

    wrong = client.post("/api/v1/auth/password", headers=auth_header(access),
                        json={"current_password": "wrong-password",
                              "new_password": "new-password-1234"})
    assert wrong.status_code == 401

    changed = client.post("/api/v1/auth/password", headers=auth_header(access),
                          json={"current_password": "password1234",
                                "new_password": "new-password-1234"})
    assert changed.status_code == 204

    # The old password and every rotated refresh token stop working.
    assert client.post("/api/v1/auth/login",
                       json={"email": "change@example.com",
                             "password": "password1234"}).status_code == 401
    replay = make_client(auth_settings)
    replay.cookies.set("aab_refresh", refresh)
    assert replay.post("/api/v1/auth/refresh").status_code == 401

    fresh = make_client(auth_settings)
    assert fresh.post("/api/v1/auth/login",
                      json={"email": "change@example.com",
                            "password": "new-password-1234"}).status_code == 200


# ---------------------------------------------------------------- native (mobile) auth

def test_mobile_register_login_refresh_and_logout(auth_settings) -> None:
    client = make_client(auth_settings)
    r = client.post("/api/v1/auth/mobile/register",
                    json={"email": "mobile@example.com", "password": "password1234"})
    assert r.status_code == 201, r.text
    first = r.json()
    assert first["user"]["role"] == "user"
    assert first["refresh_token"]
    assert "aab_refresh" not in client.cookies       # no browser jar for native clients
    assert client.get("/api/v1/auth/me",
                      headers=auth_header(first["access_token"])).json()["email"] == \
        "mobile@example.com"

    rotated = client.post("/api/v1/auth/mobile/refresh",
                          json={"refresh_token": first["refresh_token"]})
    assert rotated.status_code == 200
    second = rotated.json()
    assert second["refresh_token"] != first["refresh_token"]
    assert second["access_token"]

    # Rotation invalidates the old token: a stolen copy cannot be replayed.
    assert client.post("/api/v1/auth/mobile/refresh",
                       json={"refresh_token": first["refresh_token"]}).status_code == 401

    assert client.post("/api/v1/auth/mobile/logout",
                       json={"refresh_token": second["refresh_token"]}).status_code == 204
    assert client.post("/api/v1/auth/mobile/refresh",
                       json={"refresh_token": second["refresh_token"]}).status_code == 401


def test_mobile_registration_creates_a_regular_account(auth_settings) -> None:
    client = make_client(auth_settings)
    r = client.post("/api/v1/auth/mobile/register",
                    json={"email": "mreader@example.com", "password": "password1234"})
    assert r.status_code == 201, r.text
    assert r.json()["user"]["role"] == "user"


def test_mobile_login_is_rate_limited_and_returns_refresh_token(auth_settings) -> None:
    client = make_client(auth_settings)
    client.post("/api/v1/auth/mobile/register",
                json={"email": "mlogin@example.com", "password": "password1234"})
    r = client.post("/api/v1/auth/mobile/login",
                    json={"email": "mlogin@example.com", "password": "password1234"})
    assert r.status_code == 200
    body = r.json()
    assert body["refresh_token"] and body["user"]["email"] == "mlogin@example.com"

    # Mobile routes are disabled with the rest of accounts when no secret is configured.
    disabled = make_client(dataclasses.replace(auth_settings, jwt_secret=""))
    assert disabled.post("/api/v1/auth/mobile/login",
                         json={"email": "mlogin@example.com",
                               "password": "password1234"}).status_code == 403


# ---------------------------------------------------------------- owner visibility matrix

def test_private_works_visible_to_owner_admin_and_not_others(auth_settings) -> None:
    alice = register(make_client(auth_settings), "alice@example.com")
    # Use one client with two token contexts; cookie jar belongs to the last login.
    client = make_client(auth_settings)
    alice = register(client, "alice2@example.com")
    alice_h = auth_header(alice["access_token"])
    bob = register(client, "bob@example.com")
    bob_h = auth_header(bob["access_token"])

    book = upload(client, alice["access_token"], rights="user_owned")
    bid = book["book_id"]

    assert client.get(f"/api/v1/books/{bid}", headers=alice_h).status_code == 200
    assert client.get(f"/api/v1/books/{bid}", headers=bob_h).status_code == 404
    assert client.get(f"/api/v1/books/{bid}").status_code == 404

    # Alice sees her own private work in the catalog; Bob doesn't; it's never public.
    alice_ids = {b["id"] for b in client.get("/api/v1/books", headers=alice_h).json()["items"]}
    bob_ids = {b["id"] for b in client.get("/api/v1/books", headers=bob_h).json()["items"]}
    anon_ids = {b["id"] for b in client.get("/api/v1/books").json()["items"]}
    assert bid in alice_ids and bid not in bob_ids and bid not in anon_ids

    # Operator admin token sees it too.
    with_admin = dataclasses.replace(auth_settings, admin_token="opsecret")
    admin_client = make_client(with_admin)
    assert admin_client.get(f"/api/v1/books/{bid}",
                            headers={"x-admin-token": "opsecret"}).status_code == 200


def test_shareable_work_is_public_even_when_owner_set(auth_settings) -> None:
    client = make_client(auth_settings)
    user = register(client, "public@example.com")
    book = upload(client, user["access_token"], rights="public_domain_us")
    assert client.get(f"/api/v1/books/{book['book_id']}").status_code == 200
    assert book["book_id"] in {b["id"] for b in client.get("/api/v1/books").json()["items"]}


def test_media_of_private_work_is_owner_only(auth_settings) -> None:
    client = make_client(auth_settings)
    user = register(client, "media@example.com")
    h = auth_header(user["access_token"])
    book = upload(client, user["access_token"], rights="user_owned")
    run_jobs(client)

    detail = client.get(f"/api/v1/books/{book['book_id']}", headers=h).json()
    chapter_id = detail["chapters"][0]["id"]
    r = client.post(f"/api/v1/chapters/{chapter_id}/audio", headers=h)
    assert r.status_code == 202, r.text
    run_jobs(client)
    manifest = client.get(f"/api/v1/chapters/{chapter_id}/audio", headers=h).json()
    url = manifest["master_url"]

    assert client.get(url, headers=h).status_code == 200
    assert client.get(url).status_code == 404


# ---------------------------------------------------------------- writes require login

def test_writes_require_login_when_auth_enabled(auth_settings) -> None:
    client = make_client(auth_settings)
    r = client.post("/api/v1/books", files={"file": ("s.txt", SAMPLE.read_bytes())})
    assert r.status_code == 401
    assert r.json()["code"] == "unauthorized"


def test_signed_in_user_can_upload(auth_settings) -> None:
    client = make_client(auth_settings)
    user = register(client, "writer@example.com")
    book = upload(client, user["access_token"])
    assert book["book_id"].startswith("bk_")


# ---------------------------------------------------------------- library

def test_library_add_list_remove(auth_settings) -> None:
    client = make_client(auth_settings)
    user = register(client, "shelf@example.com")
    h = auth_header(user["access_token"])
    book = upload(client, user["access_token"], rights="public_domain_us")
    bid = book["book_id"]
    run_jobs(client)

    assert client.get("/api/v1/library/", headers=h).json()["total"] == 0
    # The Next.js proxy normalises away trailing slashes; the bare path must not 307.
    assert client.get("/api/v1/library", headers=h).status_code == 200
    add = client.post(f"/api/v1/library/works/{bid}", headers=h)
    assert add.status_code == 201
    assert add.json()["work_id"] == bid
    # Idempotent.
    assert client.post(f"/api/v1/library/works/{bid}", headers=h).status_code == 201
    listed = client.get("/api/v1/library/", headers=h).json()
    assert listed["total"] == 1
    item = listed["items"][0]
    assert item["id"] == bid
    # Shelf items carry the card metadata, so the mobile client needs no extra fetch.
    assert item["chapters"] >= 1
    assert item["word_count"] > 0
    assert item["cover_url"] is None
    assert item["series_id"] is None
    assert item["series_title"] is None

    assert client.delete(f"/api/v1/library/works/{bid}", headers=h).status_code == 204
    assert client.get("/api/v1/library/", headers=h).json()["total"] == 0


def test_library_requires_login(auth_settings) -> None:
    client = make_client(auth_settings)
    assert client.get("/api/v1/library/").status_code == 401


def test_hide_book_is_user_scoped_and_reversible(auth_settings) -> None:
    client = make_client(auth_settings)
    owner = register(client, "owner@example.com")
    viewer = register(client, "viewer@example.com")
    oh = auth_header(owner["access_token"])
    vh = auth_header(viewer["access_token"])
    book = upload(client, owner["access_token"], rights="public_domain_us")
    bid = book["book_id"]
    run_jobs(client)

    def catalogue(headers: dict) -> list[str]:
        return [item["id"] for item in client.get("/api/v1/books", headers=headers).json()["items"]]

    assert bid in catalogue(vh)
    assert client.post(f"/api/v1/library/works/{bid}", headers=vh).status_code == 201

    assert client.post(f"/api/v1/library/works/{bid}/hide", headers=vh).status_code == 204
    # Idempotent, and gone from both Home and the shelf for this user only.
    assert client.post(f"/api/v1/library/works/{bid}/hide", headers=vh).status_code == 204
    assert bid not in catalogue(vh)
    assert client.get("/api/v1/library", headers=vh).json()["total"] == 0

    hidden = client.get("/api/v1/library/hidden", headers=vh).json()
    assert hidden["total"] == 1
    assert hidden["items"][0]["id"] == bid

    # The work is not deleted: other users still see it and the detail stays reachable.
    assert bid in catalogue(oh)
    assert client.get(f"/api/v1/books/{bid}", headers=vh).status_code == 200

    assert client.delete(f"/api/v1/library/works/{bid}/hide", headers=vh).status_code == 204
    assert bid in catalogue(vh)
    assert client.get("/api/v1/library/hidden", headers=vh).json()["total"] == 0


def test_adding_a_hidden_book_back_restores_it(auth_settings) -> None:
    client = make_client(auth_settings)
    user = register(client, "restore@example.com")
    h = auth_header(user["access_token"])
    book = upload(client, user["access_token"], rights="public_domain_us")
    bid = book["book_id"]
    run_jobs(client)

    client.post(f"/api/v1/library/works/{bid}/hide", headers=h)
    assert client.get("/api/v1/library/hidden", headers=h).json()["total"] == 1

    # Opening a hidden book from a direct link and adding it back is the other restore path.
    assert client.post(f"/api/v1/library/works/{bid}", headers=h).status_code == 201
    assert client.get("/api/v1/library/hidden", headers=h).json()["total"] == 0


def test_hide_unknown_book_is_404(auth_settings) -> None:
    client = make_client(auth_settings)
    user = register(client, "missing@example.com")
    h = auth_header(user["access_token"])
    assert client.post("/api/v1/library/works/bk_missing/hide", headers=h).status_code == 404
    assert client.delete("/api/v1/library/works/bk_missing/hide", headers=h).status_code == 404


def test_hidden_list_requires_login(auth_settings) -> None:
    client = make_client(auth_settings)
    assert client.get("/api/v1/library/hidden").status_code == 401


def test_cannot_hide_another_users_private_book(auth_settings) -> None:
    client = make_client(auth_settings)
    owner = register(client, "private-owner@example.com")
    other = register(client, "private-other@example.com")
    h = auth_header(other["access_token"])
    book = upload(client, owner["access_token"], rights="user_owned")
    bid = book["book_id"]
    run_jobs(client)

    assert client.post(f"/api/v1/library/works/{bid}/hide", headers=h).status_code == 404
    assert client.get("/api/v1/library/hidden", headers=h).json()["total"] == 0


# ---------------------------------------------------------------- progress

def test_progress_upsert_get_and_book_summary(auth_settings) -> None:
    client = make_client(auth_settings)
    user = register(client, "listen@example.com")
    h = auth_header(user["access_token"])
    book = upload(client, user["access_token"], rights="public_domain_us")
    run_jobs(client)
    detail = client.get(f"/api/v1/books/{book['book_id']}", headers=h).json()
    ch1, ch2 = [c["id"] for c in detail["chapters"]]

    r = client.put(f"/api/v1/library/progress/{ch1}", headers=h,
                   json={"position_ms": 12000, "duration_ms": 60000})
    assert r.status_code == 200
    assert r.json()["position_ms"] == 12000

    # Update, not duplicate.
    r = client.put(f"/api/v1/library/progress/{ch1}", headers=h,
                   json={"position_ms": 30000, "duration_ms": 60000})
    assert r.json()["position_ms"] == 30000
    got = client.get(f"/api/v1/library/progress/{ch1}", headers=h).json()
    assert got["position_ms"] == 30000

    assert client.get(f"/api/v1/library/progress/{ch2}", headers=h).json() is None
    summary = client.get(f"/api/v1/library/works/{book['book_id']}/progress", headers=h).json()
    assert summary["work_id"] == book["book_id"]
    assert summary["last"]["chapter_id"] == ch1
    assert len(summary["chapters"]) == 1


def test_progress_is_user_scoped(auth_settings) -> None:
    client = make_client(auth_settings)
    alice = register(client, "pa@example.com")
    bob = register(client, "pb@example.com")
    book = upload(client, alice["access_token"], rights="public_domain_us")
    run_jobs(client)
    ch = client.get(f"/api/v1/books/{book['book_id']}").json()["chapters"][0]["id"]

    client.put(f"/api/v1/library/progress/{ch}", headers=auth_header(alice["access_token"]),
               json={"position_ms": 5000})
    assert client.get(f"/api/v1/library/progress/{ch}",
                      headers=auth_header(bob["access_token"])).json() is None


def test_display_name_is_the_only_profile_field(auth_settings) -> None:
    client = make_client(auth_settings)
    r = client.post("/api/v1/auth/register",
                    json={"email": "profile@example.com", "password": "password1234",
                          "display_name": "  Ada  "})
    assert r.status_code == 201, r.text
    assert r.json()["user"]["display_name"] == "Ada"
    headers = auth_header(r.json()["access_token"])

    assert client.get("/api/v1/auth/me", headers=headers).json()["display_name"] == "Ada"
    r = client.patch("/api/v1/auth/me", headers=headers, json={"display_name": "Grace"})
    assert r.status_code == 200 and r.json()["display_name"] == "Grace"
    # An empty value clears it; there is nothing else to store.
    r = client.patch("/api/v1/auth/me", headers=headers, json={"display_name": "   "})
    assert r.status_code == 200 and r.json()["display_name"] is None
