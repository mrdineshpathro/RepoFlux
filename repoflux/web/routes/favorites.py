"""Favorites endpoints: ``/api/v1/favorites/*``."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from repoflux.web.auth import AuthenticatedSession
from repoflux.web.dependencies import client_ip, get_runtime, require_auth, require_csrf
from repoflux.web.schemas import FavoriteCreateRequest
from repoflux.web.state import WebRuntime

router = APIRouter(prefix="/api/v1/favorites", tags=["favorites"])


@router.get("")
def list_favorites(
    limit: int = Query(default=200, ge=1, le=500),
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    return {"items": runtime.db.list_favorites(limit=limit)}


@router.post("")
def add_favorite(
    payload: FavoriteCreateRequest,
    request: Request,
    session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    repo = runtime.db.get_repository(payload.github_id)
    if not repo:
        raise HTTPException(status_code=404, detail="Repository not found.")
    runtime.db.add_favorite(
        payload.github_id,
        str(repo["full_name"]),
        str(repo["url"]),
        note=payload.note,
    )
    runtime.db.record_web_audit(
        action="favorite.added",
        username=session.username,
        target=str(repo["full_name"]),
        ip_address=client_ip(request),
    )
    return {"favorited": True, "github_id": payload.github_id}


@router.delete("/{github_id}")
def remove_favorite(
    github_id: int,
    request: Request,
    session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    removed = runtime.db.remove_favorite(github_id)
    if not removed:
        raise HTTPException(status_code=404, detail="Favorite not found.")
    runtime.db.record_web_audit(
        action="favorite.removed",
        username=session.username,
        target=str(github_id),
        ip_address=client_ip(request),
    )
    return {"favorited": False, "github_id": github_id}
