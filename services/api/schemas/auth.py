from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel


class Credentials(BaseModel):
    email: str
    password: str


class UserOut(BaseModel):
    id: str
    email: str
    role: str
    created_at: datetime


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


class RefreshToken(BaseModel):
    refresh_token: str


class PasswordChange(BaseModel):
    current_password: str
    new_password: str