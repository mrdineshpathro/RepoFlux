"""Authentication endpoints: ``/api/v1/auth/*``."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from repoflux.web.auth import SESSION_COOKIE_NAME, AuthenticatedSession, AuthError
from repoflux.web.dependencies import (
    clear_session_cookie,
    client_ip,
    get_optional_session,
    get_runtime,
    require_csrf,
    set_session_cookie,
)
from repoflux.web.schemas import ChangePasswordRequest, LoginRequest, SetupRequest
from repoflux.web.state import WebRuntime

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


@router.get("/me")
def get_me(
    session: AuthenticatedSession | None = Depends(get_optional_session),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    if runtime.auth.needs_setup():
        return {"authenticated": False, "needs_setup": True}
    if session is None:
        return {"authenticated": False, "needs_setup": False}
    return {
        "authenticated": True,
        "needs_setup": False,
        "username": session.username,
        "role": session.role,
        "csrf_token": session.csrf_token,
        "expires_at": session.expires_at,
    }


@router.post("/setup")
def setup_admin(
    payload: SetupRequest,
    request: Request,
    response: Response,
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    try:
        session, raw_token = runtime.auth.setup_admin(
            payload.username,
            payload.password,
            ip_address=client_ip(request),
            user_agent=request.headers.get("user-agent", ""),
        )
    except AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    max_age = int(runtime.config.web.get("session_timeout_minutes", 60)) * 60
    set_session_cookie(response, request, raw_token, max_age_seconds=max_age)
    return {
        "authenticated": True,
        "username": session.username,
        "role": session.role,
        "csrf_token": session.csrf_token,
        "expires_at": session.expires_at,
    }


@router.post("/login")
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    prev_token = request.cookies.get(SESSION_COOKIE_NAME)
    try:
        session, raw_token = runtime.auth.login(
            payload.username,
            payload.password,
            ip_address=client_ip(request),
            user_agent=request.headers.get("user-agent", ""),
            previous_token=prev_token,
        )
    except AuthError as exc:
        headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after else None
        raise HTTPException(status_code=exc.status_code, detail=str(exc), headers=headers) from exc
    max_age = int(runtime.config.web.get("session_timeout_minutes", 60)) * 60
    set_session_cookie(response, request, raw_token, max_age_seconds=max_age)
    return {
        "authenticated": True,
        "username": session.username,
        "role": session.role,
        "csrf_token": session.csrf_token,
        "expires_at": session.expires_at,
    }


@router.post("/logout")
def logout(
    request: Request,
    response: Response,
    session: AuthenticatedSession | None = Depends(get_optional_session),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    raw_token = request.cookies.get(SESSION_COOKIE_NAME)
    if session is not None:
        header = request.headers.get("x-csrf-token")
        if not runtime.auth.verify_csrf(session, header):
            raise HTTPException(status_code=403, detail="Invalid or missing CSRF token.")
    runtime.auth.logout(
        raw_token,
        username=session.username if session else None,
        ip_address=client_ip(request),
    )
    clear_session_cookie(response, request)
    return {"authenticated": False, "logged_out": True}


@router.post("/password")
def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    response: Response,
    session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    try:
        new_session, raw_token = runtime.auth.change_password(
            session.user_id,
            payload.current_password,
            payload.new_password,
            ip_address=client_ip(request),
            user_agent=request.headers.get("user-agent", ""),
        )
    except AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    max_age = int(runtime.config.web.get("session_timeout_minutes", 60)) * 60
    set_session_cookie(response, request, raw_token, max_age_seconds=max_age)
    return {
        "changed": True,
        "csrf_token": new_session.csrf_token,
        "expires_at": new_session.expires_at,
    }
