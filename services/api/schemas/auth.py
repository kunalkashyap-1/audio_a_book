from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class Credentials(BaseModel):
    email: str
    password: str


class RegisterRequest(Credentials):
    """Registration asks for one optional profile field, nothing more."""

    display_name: str | None = Field(default=None, max_length=120)


class ProfileUpdate(BaseModel):
    display_name: str | None = Field(default=None, max_length=120)


class UserOut(BaseModel):
    id: str
    email: str
    role: str
    display_name: str | None = None
    created_at: datetime
    onboarding_complete: bool = False


class TokenPair(BaseModel):
    """Access token in the body; the refresh token travels only in an HttpOnly cookie."""

    access_token: str
    token_type: str
    expires_in: int
    user: UserOut


class MobileTokenPair(TokenPair):
    """Native clients cannot rely on the browser cookie jar, so they receive the
    rotating refresh token in the body and keep it in secure device storage."""

    refresh_token: str


class AuthStatus(BaseModel):
    """What a client may safely assume before trying to restore a session.

    ``signed_in`` reflects the presence of the HttpOnly refresh cookie, which the
    browser itself cannot read. It lets the web client skip a doomed refresh call
    (and its 401 in the console) on an anonymous visit.
    """

    accounts_enabled: bool
    signed_in: bool


class RefreshToken(BaseModel):
    refresh_token: str


class PasswordChange(BaseModel):
    current_password: str
    new_password: str