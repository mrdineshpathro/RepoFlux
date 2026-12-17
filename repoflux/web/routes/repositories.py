"""Repository Library, Trending, and Hidden Gems endpoints: ``/api/v1/repositories/*``."""

from __future__ import annotations

import json
import math
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from repoflux.web.auth import AuthenticatedSession
from repoflux.web.dependencies import client_ip, get_runtime, require_auth, require_csrf
from repoflux.web.schemas import BlockRepoRequest, DeliverRepoRequest, RecaptureRepoRequest
from repoflux.web.state import WebRuntime

router = APIRouter(prefix="/api/v1/repositories", tags=["repositories"])


def _normalize_repo(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    topics_raw = out.pop("topics_json", None)
    if topics_raw:
        try:
            out["topics"] = json.loads(topics_raw)
        except ValueError:
            out["topics"] = []
    else:
        out.setdefault("topics", [])
    out["is_favorite"] = bool(out.get("is_favorite", False))
    out["is_hidden_gem"] = bool(out.get("is_hidden_gem", False))
    out["package_verified"] = bool(out.get("package_verified", False))
    return out


@router.get("")
def list_repositories(
    q: str | None = None,
    owner: str | None = None,
    category: str | None = None,
    language: str | None = None,
    min_stars: int | None = Query(default=None, ge=0),
    max_stars: int | None = Query(default=None, ge=0),
    min_viral_score: float | None = Query(default=None, ge=0, le=100),
    max_viral_score: float | None = Query(default=None, ge=0, le=100),
    delivery_status: str | None = None,
    screenshot_status: str | None = None,
    package_status: str | None = None,
    since: str | None = None,
    until: str | None = None,
    hidden_gems_only: bool = False,
    favorites_only: bool = False,
    watchlist_only: bool = False,
    sort: str = Query(default="discovered_at"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=24, ge=1, le=200),
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    items, total = runtime.db.query_repositories(
        query=q,
        owner=owner,
        category=category,
        language=language,
        min_stars=min_stars,
        max_stars=max_stars,
        min_viral_score=min_viral_score,
        max_viral_score=max_viral_score,
        delivery_status=delivery_status,
        screenshot_status=screenshot_status,
        package_status=package_status,
        since_iso=since,
        until_iso=until,
        hidden_gems_only=hidden_gems_only,
        favorites_only=favorites_only,
        watchlist_only=watchlist_only,
        order_by=sort,
        page=page,
        page_size=page_size,
    )
    pages = max(1, math.ceil(total / page_size)) if total > 0 else 1
    return {
        "items": [_normalize_repo(r) for r in items],
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": pages,
        "filters": {
            "languages": runtime.db.list_distinct_languages(),
            "categories": [
                {"id": c.id, "name": c.name} for c in runtime.config.categories_registry.load()
            ],
        },
    }


@router.get("/trending")
def list_trending(
    limit: int = Query(default=30, ge=1, le=100),
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    top_viral = [_normalize_repo(r) for r in runtime.db.get_top_ranked(limit=limit)]
    fastest = [_normalize_repo(r) for r in runtime.db.get_fastest_growing(limit=limit)]
    return {"top_viral": top_viral, "fastest_growing": fastest}


@router.get("/hidden-gems")
def list_hidden_gems(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=24, ge=1, le=100),
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    items, total = runtime.db.query_repositories(
        hidden_gems_only=True, order_by="viral_score", page=page, page_size=page_size
    )
    return {
        "items": [_normalize_repo(r) for r in items],
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": max(1, math.ceil(total / page_size)) if total > 0 else 1,
    }


@router.get("/{github_id}")
def get_repository(
    github_id: int,
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    repo = runtime.db.get_repository(github_id)
    if not repo:
        raise HTTPException(status_code=404, detail="Repository not found.")
    norm = _normalize_repo(repo)
    norm["is_favorite"] = runtime.db.is_favorite(github_id)
    return {
        "repository": norm,
        "observations": runtime.db.get_observations(github_id, limit=60),
        "aliases": runtime.db.get_aliases(github_id),
        "latest_job": runtime.db.get_latest_capture_job(github_id),
        "latest_package": runtime.db.get_latest_package(github_id),
        "delivery_components": runtime.db.list_delivery_components(github_id),
    }


@router.post("/{github_id}/block")
def block_repository(
    github_id: int,
    payload: BlockRepoRequest,
    request: Request,
    session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    repo = runtime.db.get_repository(github_id)
    if not repo:
        raise HTTPException(status_code=404, detail="Repository not found.")
    runtime.db.add_blocklist_entry(
        "repository",
        str(repo["full_name"]),
        list_kind=payload.list_kind,
        reason=payload.reason,
    )
    runtime.db.record_web_audit(
        action=f"repository.{payload.list_kind}",
        username=session.username,
        target=str(repo["full_name"]),
        ip_address=client_ip(request),
        detail=payload.reason,
    )
    return {"blocked": payload.list_kind == "block", "full_name": repo["full_name"]}


@router.post("/{github_id}/recapture")
def recapture_repository(
    github_id: int,
    payload: RecaptureRepoRequest,
    request: Request,
    session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    repo = runtime.db.get_repository(github_id)
    if not repo:
        raise HTTPException(status_code=404, detail="Repository not found.")
    runtime.db.enqueue_task(
        github_id,
        "screenshot",
        max_attempts=int(runtime.config.database.get("max_queue_attempts", 5)),
        reset_if_exists=True,
    )
    if payload.capture_mode:
        runtime.db.set_pipeline_stage(
            github_id, "awaiting_browser", capture_mode=payload.capture_mode
        )
    runtime.events.emit(
        "queue.updated",
        {"action": "recapture", "github_id": github_id, "full_name": repo["full_name"]},
    )
    runtime.db.record_web_audit(
        action="repository.recapture_queued",
        username=session.username,
        target=str(repo["full_name"]),
        ip_address=client_ip(request),
    )
    return {"queued": True, "github_id": github_id, "task_type": "screenshot"}


@router.post("/{github_id}/deliver")
def deliver_repository(
    github_id: int,
    payload: DeliverRepoRequest,
    request: Request,
    session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    repo = runtime.db.get_repository(github_id)
    if not repo:
        raise HTTPException(status_code=404, detail="Repository not found.")
    if repo.get("delivery_status") == "uncertain" and not payload.confirm_resend:
        raise HTTPException(
            status_code=409,
            detail="Previous Telegram delivery outcome is uncertain. Inspect Telegram history and confirm resend explicitly.",
        )
    if runtime.db.is_duplicate_handled(github_id) and not payload.confirm_resend:
        raise HTTPException(
            status_code=409,
            detail="Repository was already delivered (or is locked against duplicate delivery). Pass confirm_resend=true to resend explicitly.",
        )
    if payload.confirm_resend:
        runtime.db.reset_delivery_components_for_resend(github_id)
        if repo.get("delivery_status") == "uncertain":
            runtime.db.resolve_uncertain_delivery(github_id, "retry")
    # Enqueue delivery task via the existing persistent queue; never duplicate delivery engines.
    runtime.db.enqueue_task(
        github_id,
        "delivery",
        max_attempts=int(runtime.config.database.get("max_queue_attempts", 5)),
        reset_if_exists=True,
    )
    runtime.events.emit(
        "queue.updated",
        {
            "action": "deliver_queued",
            "github_id": github_id,
            "confirm_resend": payload.confirm_resend,
        },
    )
    runtime.db.record_web_audit(
        action="repository.delivery_queued",
        username=session.username,
        target=str(repo["full_name"]),
        ip_address=client_ip(request),
        detail=f"confirm_resend={payload.confirm_resend}",
    )
    return {
        "queued": True,
        "github_id": github_id,
        "confirm_resend": payload.confirm_resend,
        "delivery_mode": payload.delivery_mode
        or runtime.config.telegram.get("delivery_mode", "folder"),
    }
