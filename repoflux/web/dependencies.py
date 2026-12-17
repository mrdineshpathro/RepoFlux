"""FastAPI dependencies for runtime injection, authentication, and CSRF enforcement."""

from __future__ import annotations

from fastapi import Depends, HTTPException, Request, Response

from repoflux.web.auth import (
    CSRF_HEADER_NAME,
    SESSION_COOKIE_NAME,
    AuthenticatedSession,
)
from repoflux.web.state import WebRuntime


def get_runtime(request: Request) -> WebRuntime:
    return request.app.state.runtime  # type: ignore[no-any-return]


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def is_https_request(request: Request) -> bool:
    proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return request.url.scheme == "https" or proto == "https"


def set_session_cookie(
    response: Response,
    request: Request,
    raw_token: str,
    *,
    max_age_seconds: int,
) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=raw_token,
        httponly=True,
        samesite="lax",
        secure=is_https_request(request),
        path="/",
        max_age=max(300, int(max_age_seconds)),
    )


def clear_session_cookie(response: Response, request: Request) -> None:
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=is_https_request(request),
    )


def get_optional_session(
    request: Request,
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> AuthenticatedSession | None:
    raw = request.cookies.get(SESSION_COOKIE_NAME)
    if not raw:
        return None
    return runtime.auth.validate_session(raw)


def require_auth(
    request: Request,
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> AuthenticatedSession:
    if runtime.auth.needs_setup():
        raise HTTPException(status_code=401, detail="Administrator setup required.")
    raw = request.cookies.get(SESSION_COOKIE_NAME)
    session = runtime.auth.validate_session(raw)
    if session is None:
        raise HTTPException(status_code=401, detail="Authentication required.")
    return session


def require_csrf(
    request: Request,
    session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> AuthenticatedSession:
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        token = request.headers.get(CSRF_HEADER_NAME)
        if not runtime.auth.verify_csrf(session, token):
            raise HTTPException(status_code=403, detail="Invalid or missing CSRF token.")
    return session
