"""Watchlist management endpoints: ``/api/v1/watchlists/*``."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from repoflux.watchlist import WatchlistError, WatchlistManager
from repoflux.web.auth import AuthenticatedSession
from repoflux.web.dependencies import client_ip, get_runtime, require_auth, require_csrf
from repoflux.web.schemas import WatchlistCreateRequest
from repoflux.web.state import WebRuntime

router = APIRouter(prefix="/api/v1/watchlists", tags=["watchlists"])

_TYPE_ALIASES = {
    "developer": "user",
    "organization": "org",
}


@router.get("")
def list_watchlists(
    enabled_only: bool = Query(default=False),
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    entries = runtime.db.list_watchlist(enabled_only=enabled_only)
    events = runtime.db.list_watchlist_events(limit=100)
    return {"entries": entries, "events": events}


@router.post("")
def add_watchlist(
    payload: WatchlistCreateRequest,
    request: Request,
    session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    etype = _TYPE_ALIASES.get(payload.entry_type, payload.entry_type)
    wm = WatchlistManager(runtime.config, runtime.db, github=None)
    try:
        entry = wm.add(
            etype,
            payload.target,
            notify_new_repos=payload.notify_new_repos,
            notify_releases=payload.notify_releases,
            notify_star_growth=payload.notify_star_growth,
            notify_updates=payload.notify_updates,
            star_growth_threshold=payload.star_growth_threshold,
            notes=payload.notes,
        )
    except (WatchlistError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    runtime.db.record_web_audit(
        action="watchlist.added",
        username=session.username,
        target=f"{etype}:{payload.target}",
        ip_address=client_ip(request),
    )
    return {"entry": entry}


@router.delete("/{watchlist_id}")
def delete_watchlist(
    watchlist_id: int,
    request: Request,
    session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    removed = runtime.db.remove_watchlist_by_id(watchlist_id)
    if not removed:
        raise HTTPException(status_code=404, detail="Watchlist entry not found.")
    runtime.db.record_web_audit(
        action="watchlist.removed",
        username=session.username,
        target=str(watchlist_id),
        ip_address=client_ip(request),
    )
    return {"removed": True, "id": watchlist_id}
