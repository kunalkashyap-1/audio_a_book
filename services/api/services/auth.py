"""Account use cases: register, login, refresh, logout, profile.

Cookie handling stays in the router; this layer owns validation, role assignment,
sessions and token issuance. Access tokens are short-lived JWTs; refresh tokens are
opaque and stored only as SHA-256 digests, rotated on every refresh.

Accounts start as regular users. The admin role is assigned out of band by the
operator with a SQL UPDATE on the users table.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections import defaultdict, deque

from sqlalchemy import Engine

import aab_auth
import aab_db as db
from aab_core import InvalidInput, Settings, TooManyRequests, utcnow
from aab_auth import (
    ACCESS_TTL_MINUTES, AuthDisabled, InvalidCredentials, REFRESH_TTL_DAYS,
    create_access_token, create_refresh_token, expiry_from_now, hash_password,
    token_sha256, verify_password,
)

log = logging.getLogger("aab.auth")

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _guard(settings: Settings) -> None:
    if not settings.jwt_secret:
        raise AuthDisabled("Accounts are not available on this server.")


class LoginGuard:
    """Sliding-window lockout for repeated failed logins, in memory per key.

    Login routes check ``retry_after`` before verifying the password and call
    ``record`` on the invalid path.
    """

    def __init__(self, max_attempts: int, window_s: float, lockout_s: float) -> None:
        self.max_attempts = max_attempts
        self.window_s = window_s
        self.lockout_s = lockout_s
        self._failures: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def _prune(self, key: str) -> deque[float]:
        cutoff = time.monotonic() - self.window_s
        failures = self._failures[key]
        while failures and failures[0] <= cutoff:
            failures.popleft()
        return failures

    def retry_after(self, key: str) -> float:
        if self.max_attempts <= 0:
            return 0.0
        with self._lock:
            failures = self._prune(key)
            if not failures or len(failures) < self.max_attempts:
                return 0.0
            return max(0.0, self.lockout_s - (time.monotonic() - failures[-1]))

    def record(self, key: str) -> None:
        if self.max_attempts <= 0:
            return
        with self._lock:
            self._prune(key)
            self._failures[key].append(time.monotonic())

    def clear(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)


_login_guard = LoginGuard(
    max_attempts=5, window_s=600.0, lockout_s=900.0,
)


def _validate_email(email: str) -> str:
    email = email.strip().lower()
    if len(email) > 320 or not EMAIL_RE.fullmatch(email):
        raise InvalidInput("Enter a valid email address.")
    return email


def _public(user: dict) -> dict:
    return {"id": user["id"], "email": user["email"], "role": user["role"],
            "display_name": user.get("display_name"),
            "created_at": user["created_at"],
            "onboarding_complete": bool(user.get("onboarded_at"))}


def _access(settings: Settings, user: dict) -> str:
    return create_access_token(secret=settings.jwt_secret,
                               user_id=user["id"], role=user["role"])


def _tokens(settings: Settings, conn, user: dict) -> dict:
    refresh, digest = create_refresh_token()
    db.create_session(conn, user_id=user["id"], token_hash=digest,
                      expires_at=expiry_from_now())
    return {
        "access_token": _access(settings, user),
        "token_type": "bearer",
        "expires_in": ACCESS_TTL_MINUTES * 60,
        "refresh_token": refresh,
        "user": _public(user),
    }


def register(settings: Settings, engine: Engine, *, email: str, password: str,
             display_name: str | None = None) -> dict:
    _guard(settings)
    email = _validate_email(email)
    display_name = _clean_display_name(display_name)
    if len(password) < settings.min_password_length:
        raise InvalidInput(
            f"Use a password with at least {settings.min_password_length} characters.")
    with engine.begin() as conn:
        # New accounts start unprivileged; admin is assigned out of band.
        user = db.create_user(conn, email=email, password_hash=hash_password(password),
                              role="user", display_name=display_name)
        tokens = _tokens(settings, conn, user)
        db.record_audit(conn, actor=email, action="user.register",
                        target_type="user", target_id=user["id"])
    return tokens


def _clean_display_name(value: str | None) -> str | None:
    text = (value or "").strip()
    if not text:
        return None
    if len(text) > 120:
        raise InvalidInput("Use a display name of at most 120 characters.")
    return text


def update_profile(engine: Engine, user_id: str, *, display_name: str | None) -> dict:
    """Set the only profile field there is; an empty value clears it."""
    with engine.begin() as conn:
        user = db.update_user_display_name(
            conn, user_id, _clean_display_name(display_name))
    return _public(user)


def login(settings: Settings, engine: Engine, *, email: str, password: str,
          client_ip: str | None = None) -> dict:
    _guard(settings)
    email = _validate_email(email)
    key = f"login:{email}"
    retry_after = _login_guard.retry_after(key)
    if retry_after > 0:
        log.warning("auth.login.locked", extra={"email": email, "ip": client_ip,
                                                "retry_after": round(retry_after, 1)})
        raise TooManyRequests("Too many attempts. Wait a moment and try again.")
    with engine.connect() as conn:
        user = db.get_user_by_email(conn, email)
    if not user or not verify_password(user["password_hash"], password):
        _login_guard.record(key)
        log.warning("auth.login.failed", extra={"email": email, "ip": client_ip})
        raise InvalidCredentials("That email or password doesn't match.")
    _login_guard.clear(key)
    with engine.begin() as conn:
        tokens = _tokens(settings, conn, user)
        db.record_audit(conn, actor=email, action="user.login",
                        target_type="user", target_id=user["id"])
    return tokens


def refresh(settings: Settings, engine: Engine, *, refresh_token: str | None) -> dict:
    _guard(settings)
    if not refresh_token:
        raise InvalidCredentials("missing refresh token")
    with engine.begin() as conn:
        session = db.get_session_by_hash(conn, token_sha256(refresh_token))
        if (not session or session["revoked_at"] is not None
                or session["expires_at"] < utcnow()):
            raise InvalidCredentials("refresh token is invalid or expired")
        user = db.get_user(conn, session["user_id"])
        # Rotation: this token dies with the transaction; the response carries its successor.
        # The session keeps its original absolute expiry, so refresh cannot extend a login
        # beyond REFRESH_TTL_DAYS.
        new_refresh, new_digest = create_refresh_token()
        db.rotate_session(conn, session["id"], token_hash=new_digest,
                          expires_at=session["expires_at"])
        db.record_audit(conn, actor=user["email"], action="user.refresh",
                        target_type="user", target_id=user["id"])
    return {
        "access_token": _access(settings, user),
        "token_type": "bearer",
        "expires_in": ACCESS_TTL_MINUTES * 60,
        "refresh_token": new_refresh,
        "user": _public(user),
    }


def logout(settings: Settings, engine: Engine, *, refresh_token: str | None) -> None:
    _guard(settings)
    if not refresh_token:
        return
    with engine.begin() as conn:
        session = db.get_session_by_hash(conn, token_sha256(refresh_token))
        if session:
            db.revoke_session(conn, session["id"])
            db.record_audit(conn, actor=f"user:{session['user_id']}",
                            action="user.logout", target_type="user",
                            target_id=session["user_id"])


def me(engine: Engine, user_id: str) -> dict:
    with engine.connect() as conn:
        return _public(db.get_user(conn, user_id))


def complete_onboarding(engine: Engine, user_id: str) -> dict:
    """Record the introductory guide once per account; safe to call repeatedly."""
    with engine.begin() as conn:
        return _public(db.mark_user_onboarded(conn, user_id))


def change_password(settings: Settings, engine: Engine, *, user_id: str,
                    current_password: str, new_password: str) -> None:
    """Change a password and revoke every refresh session owned by the account."""
    _guard(settings)
    if len(new_password) < settings.min_password_length:
        raise InvalidInput(
            f"Use a password with at least {settings.min_password_length} characters.")
    if current_password == new_password:
        raise InvalidInput("Choose a new password that is different from the current one.")
    with engine.begin() as conn:
        user = db.get_user(conn, user_id)
        if not verify_password(user["password_hash"], current_password):
            raise InvalidCredentials("That password is incorrect.")
        db.update_user_password(conn, user_id, password_hash=hash_password(new_password))
        revoked = db.revoke_user_sessions(conn, user_id)
        db.record_audit(conn, actor=user["email"], action="user.password_change",
                        target_type="user", target_id=user_id)
    log.info("auth.password.changed", extra={"user_id": user_id, "sessions": revoked})


def export_account(engine: Engine, user_id: str) -> dict:
    """A portable JSON snapshot of the account's own data (no password or session data)."""
    with engine.connect() as conn:
        user = _public(db.get_user(conn, user_id))
        return {
            "exported_at": utcnow().isoformat() + "Z",
            "user": user,
            "library": db.list_library(conn, user_id),
            "progress": db.list_user_progress(conn, user_id),
            "bookmarks": db.list_bookmarks(conn, user_id),
        }
