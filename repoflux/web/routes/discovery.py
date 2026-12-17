"""Live Discovery Control Center endpoints: ``/api/v1/discovery/*``."""

from __future__ import annotations

from copy import deepcopy

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from repoflux.config import ConfigError, validate_config
from repoflux.web.auth import AuthenticatedSession
from repoflux.web.dependencies import client_ip, get_runtime, require_auth, require_csrf
from repoflux.web.schemas import CategoryToggleRequest, DiscoveryConfigUpdate, ScanRequest
from repoflux.web.state import WebRuntime

router = APIRouter(prefix="/api/v1/discovery", tags=["discovery"])


@router.get("/state")
def discovery_state(
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    cfg = runtime.config
    cats = [c.to_dict() for c in cfg.categories_registry.load()]
    return {
        "paused": runtime.db.get_state("paused", "false") == "true",
        "scan_state": dict(runtime.scan_state),
        "config": {
            "enabled": cfg.discovery.get("enabled", True),
            "mode": cfg.discovery.get("mode", "balanced"),
            "modes": cfg.discovery.get("modes", []),
            "max_repositories_per_scan": cfg.discovery.get("max_repositories_per_scan", 10),
            "minimum_stars": cfg.discovery.get("minimum_stars", 10),
            "windows": cfg.discovery.get("windows", []),
            "languages": cfg.discovery.get("languages", []),
            "keywords": cfg.discovery.get("keywords", []),
            "minimum_viral_score": cfg.ranking.get("minimum_viral_score", 50),
        },
        "categories": cats,
        "recent_runs": runtime.db.list_discovery_runs(limit=20),
        "github_quota": runtime.get_cached_github_quota(force=False),
    }


@router.post("/scan")
def start_scan(
    payload: ScanRequest,
    request: Request,
    session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    if runtime.db.get_state("paused", "false") == "true":
        raise HTTPException(status_code=409, detail="Discovery is paused. Resume before scanning.")
    started = runtime.submit_scan(
        dry_run=payload.dry_run,
        capture=payload.capture,
        deliver=payload.deliver,
        max_repositories=payload.max_repositories,
        trigger="web_manual",
    )
    if not started:
        raise HTTPException(status_code=409, detail="A discovery scan is already running.")
    runtime.db.record_web_audit(
        action="discovery.scan_started",
        username=session.username,
        ip_address=client_ip(request),
        detail=f"dry_run={payload.dry_run} capture={payload.capture} deliver={payload.deliver}",
    )
    return {"started": True, "scan_state": dict(runtime.scan_state)}


@router.post("/pause")
def pause_discovery(
    request: Request,
    session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    runtime.db.set_state("paused", "true")
    runtime.events.emit("service.paused", {"by": session.username})
    runtime.db.record_web_audit(
        action="discovery.paused", username=session.username, ip_address=client_ip(request)
    )
    return {"paused": True}


@router.post("/resume")
def resume_discovery(
    request: Request,
    session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    runtime.db.set_state("paused", "false")
    runtime.events.emit("service.resumed", {"by": session.username})
    runtime.db.record_web_audit(
        action="discovery.resumed", username=session.username, ip_address=client_ip(request)
    )
    return {"paused": False}


@router.put("/config")
def update_discovery_config(
    payload: DiscoveryConfigUpdate,
    request: Request,
    session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    data = deepcopy(runtime.config.data)
    if payload.mode is not None:
        data["discovery"]["mode"] = payload.mode.strip().lower()
    if payload.modes is not None:
        data["discovery"]["modes"] = [m.strip() for m in payload.modes if m.strip()]
    if payload.max_repositories_per_scan is not None:
        data["discovery"]["max_repositories_per_scan"] = payload.max_repositories_per_scan
    if payload.minimum_stars is not None:
        data["discovery"]["minimum_stars"] = payload.minimum_stars
    if payload.windows is not None:
        data["discovery"]["windows"] = [w.strip() for w in payload.windows if w.strip()]
    if payload.languages is not None:
        data["discovery"]["languages"] = [
            lang.strip() for lang in payload.languages if lang.strip()
        ]
    if payload.keywords is not None:
        data["discovery"]["keywords"] = [kw.strip()[:64] for kw in payload.keywords if kw.strip()]
    if payload.minimum_viral_score is not None:
        data["ranking"]["minimum_viral_score"] = payload.minimum_viral_score
    try:
        validate_config(data)
    except ConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    runtime.config_manager.save_config_dict(data)
    runtime.reload_config()
    runtime.events.emit("config.changed", {"section": "discovery", "by": session.username})
    runtime.db.record_web_audit(
        action="discovery.config_updated", username=session.username, ip_address=client_ip(request)
    )
    return {"saved": True, "discovery": runtime.config.discovery}


@router.get("/categories")
def list_categories(
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    return {"categories": [c.to_dict() for c in runtime.config.categories_registry.load()]}


@router.patch("/categories/{category_id}")
def toggle_category(
    category_id: str,
    payload: CategoryToggleRequest,
    request: Request,
    session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    try:
        updated = runtime.config.categories_registry.set_enabled(category_id, payload.enabled)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    runtime.events.emit(
        "config.changed",
        {"section": "categories", "category_id": category_id, "enabled": payload.enabled},
    )
    runtime.db.record_web_audit(
        action="discovery.category_toggled",
        username=session.username,
        target=category_id,
        ip_address=client_ip(request),
        detail=f"enabled={payload.enabled}",
    )
    return {
        "category": updated.to_dict()
        if hasattr(updated, "to_dict")
        else {"id": category_id, "enabled": payload.enabled}
    }


@router.get("/rejections")
def list_rejections(
    limit: int = Query(default=100, ge=1, le=500),
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    return {"items": runtime.db.list_rejections(limit=limit)}
