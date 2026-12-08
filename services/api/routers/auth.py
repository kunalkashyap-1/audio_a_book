"""Auth routes: register, login, refresh (rotating), logout, me.

Mounted under ``/api/v1/auth``. Browser clients keep the refresh token in an
``aab_refresh`` HttpOnly cookie; native clients use the ``/mobile/*`` routes and keep the
rotating refresh token in secure device storage. Access tokens are bearer JWTs sent in
``Authorization: Bearer <token>``. Routes return 403 ``auth_disabled`` when
``AAB_JWT_SECRET`` is unset.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response

from aab_core import Settings
from services.api.dependencies import get_caller, get_engine, get_settings, require_user
from services.api.schemas.auth import (AuthStatus, Credentials, MobileTokenPair,
                                       PasswordChange, ProfileUpdate, RefreshToken,
                                       RegisterRequest, TokenPair, UserOut)
from services.api.services import auth as auth_service

router = APIRouter(tags=["auth"])


def _set_refresh_cookie(response: Response, settings: Settings, token: str) -> None:
    secure = settings.public_base_url.startswith("https")
    response.set_cookie(
        key="aab_refresh", value=token, httponly=True, samesite="lax",
        path="/api/v1/auth", secure=secure,
    )


def _clear_refresh_cookie(response: Response) -> None:
    response.set_cookie(
        key="aab_refresh", value="", httponly=True, samesite="lax",
        path="/api/v1/auth", max_age=0, expires=0,
    )


def _client_ip(request: Request) -> str | None:
    client = request.client
    return client.host if client else None


@router.get("/status", response_model=AuthStatus)
def status(request: Request, settings: Settings = Depends(get_settings)) -> dict:
    """Cheap 200 for clients deciding whether to attempt a session restore."""
    return {"accounts_enabled": bool(settings.jwt_secret),
            "signed_in": bool(request.cookies.get("aab_refresh"))}


@router.post("/register", status_code=201, response_model=TokenPair)
def register(response: Response, credentials: RegisterRequest,
             settings: Settings = Depends(get_settings),
             engine=Depends(get_engine)) -> dict:
    pair = auth_service.register(settings, engine, email=credentials.email,
                                 password=credentials.password,
                                 display_name=credentials.display_name)
    _set_refresh_cookie(response, settings, pair["refresh_token"])
    return pair


@router.post("/login", response_model=TokenPair)
def login(response: Response, credentials: Credentials, request: Request,
          settings: Settings = Depends(get_settings),
          engine=Depends(get_engine)) -> dict:
    pair = auth_service.login(settings, engine, email=credentials.email,
                              password=credentials.password,
                              client_ip=_client_ip(request))
    _set_refresh_cookie(response, settings, pair["refresh_token"])
    return pair


@router.post("/refresh", response_model=TokenPair)
def refresh(response: Response, request: Request,
            settings: Settings = Depends(get_settings),
            engine=Depends(get_engine)) -> dict:
    token = request.cookies.get("aab_refresh")
    pair = auth_service.refresh(settings, engine, refresh_token=token)
    _set_refresh_cookie(response, settings, pair["refresh_token"])
    return pair


@router.post("/logout", status_code=204)
def logout(response: Response, request: Request,
           settings: Settings = Depends(get_settings),
           engine=Depends(get_engine)) -> None:
    token = request.cookies.get("aab_refresh")
    auth_service.logout(settings, engine, refresh_token=token)
    _clear_refresh_cookie(response)


# ---------------------------------------------------------------- native clients
#
# The browser flow above relies on an HttpOnly cookie, which is not portable to native
# HTTP stacks (and background media downloads). These routes return the same rotating
# refresh token in the body instead; the client is responsible for storing it in the
# platform keystore. They never set a cookie, so a mobile session cannot leak into a
# shared browser jar.

@router.post("/mobile/register", status_code=201, response_model=MobileTokenPair)
def mobile_register(credentials: RegisterRequest,
                    settings: Settings = Depends(get_settings),
                    engine=Depends(get_engine)) -> dict:
    return auth_service.register(settings, engine, email=credentials.email,
                                 password=credentials.password,
                                 display_name=credentials.display_name)


@router.post("/mobile/login", response_model=MobileTokenPair)
def mobile_login(credentials: Credentials, request: Request,
                 settings: Settings = Depends(get_settings),
                 engine=Depends(get_engine)) -> dict:
    return auth_service.login(settings, engine, email=credentials.email,
                              password=credentials.password,
                              client_ip=_client_ip(request))


@router.post("/mobile/refresh", response_model=MobileTokenPair)
def mobile_refresh(payload: RefreshToken,
                   settings: Settings = Depends(get_settings),
                   engine=Depends(get_engine)) -> dict:
    return auth_service.refresh(settings, engine,
                                refresh_token=payload.refresh_token)


@router.post("/mobile/logout", status_code=204)
def mobile_logout(payload: RefreshToken,
                  settings: Settings = Depends(get_settings),
                  engine=Depends(get_engine)) -> None:
    auth_service.logout(settings, engine, refresh_token=payload.refresh_token)


@router.get("/me", response_model=UserOut)
def me(request: Request, caller=Depends(require_user),
       engine=Depends(get_engine)) -> dict:
    return auth_service.me(engine, caller.user_id)


@router.patch("/me", response_model=UserOut)
def update_me(payload: ProfileUpdate, caller=Depends(require_user),
              engine=Depends(get_engine)) -> dict:
    """Update the account's own profile (only the display name exists)."""
    return auth_service.update_profile(engine, caller.user_id,
                                       display_name=payload.display_name)


@router.post("/onboarding/complete", response_model=UserOut)
def complete_onboarding(caller=Depends(require_user),
                        engine=Depends(get_engine)) -> dict:
    """The account has seen the introductory guide. Idempotent."""
    return auth_service.complete_onboarding(engine, caller.user_id)


@router.get("/export")
def export_account(caller=Depends(require_user),
                   engine=Depends(get_engine)) -> dict:
    """Download the signed-in account's library, progress and bookmarks as JSON."""
    return auth_service.export_account(engine, caller.user_id)


@router.post("/password", status_code=204)
def change_password(payload: PasswordChange, response: Response,
                    caller=Depends(require_user),
                    settings: Settings = Depends(get_settings),
                    engine=Depends(get_engine)) -> None:
    """Change the signed-in account's password and revoke all refresh sessions.

    The current access token remains valid until its short 15-minute expiry; every device
    must sign in again once it tries to refresh.
    """
    auth_service.change_password(
        settings, engine, user_id=caller.user_id,
        current_password=payload.current_password, new_password=payload.new_password)
    _clear_refresh_cookie(response)
