"""Overview and service status endpoints: ``/api/v1/status/*``."""

from __future__ import annotations

import time
from datetime import timedelta

from fastapi import APIRouter, Depends, Query

from repoflux import (
    APP_NAME,
    BANNER_EDITION,
    DEVELOPER,
    EDITION,
    GITHUB_PROFILE,
    GITHUB_REPO_URL,
    INSTAGRAM_URL,
    SUPPORT_URL,
    TAGLINE,
    get_version,
)
from repoflux.service import ServiceManager
from repoflux.storage import StorageManager
from repoflux.utils import to_iso, utc_now
from repoflux.web.auth import AuthenticatedSession
from repoflux.web.dependencies import get_runtime, require_auth
from repoflux.web.state import WebRuntime

router = APIRouter(prefix="/api/v1/status", tags=["status"])


@router.get("/health")
def public_health(runtime: WebRuntime = Depends(get_runtime)) -> dict:  # noqa: B008
    """Minimal unauthenticated liveness endpoint (exposes no private data)."""
    return {"status": "ok", "app": APP_NAME, "version": get_version()}


@router.get("/overview")
def overview(
    days: int = Query(default=14, ge=1, le=90),
    refresh_quota: bool = Query(default=False),
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    cfg = runtime.config
    counts = runtime.db.get_overview_counts()
    svc = ServiceManager(cfg, runtime.config_manager, runtime.db).status()
    storage = StorageManager(cfg, db=runtime.db).get_usage()
    now = utc_now()
    since_iso = to_iso(now - timedelta(days=days)) or ""
    until_iso = to_iso(now) or ""
    charts = runtime.db.get_analytics_summary(since_iso, until_iso)
    quota = runtime.get_cached_github_quota(force=refresh_quota)
    last_update_check = runtime.db.get_state_json("last_update_check", None)
    return {
        "app": {
            "name": APP_NAME,
            "version": get_version(),
            "edition": EDITION,
            "banner_edition": BANNER_EDITION,
            "tagline": TAGLINE,
            "web_uptime_seconds": round(max(0.0, time.monotonic() - runtime.started_monotonic), 1),
        },
        "counts": counts,
        "service": svc,
        "mode": cfg.discovery.get("mode", "balanced"),
        "capture_mode": cfg.screenshot.get("capture_mode", "combined"),
        "delivery_mode": cfg.telegram.get("delivery_mode", "folder"),
        "last_scan_at": runtime.db.get_state("last_scan_at"),
        "next_scan_at": runtime.db.get_state("next_scan_at"),
        "paused": runtime.db.get_state("paused", "false") == "true",
        "scan_state": dict(runtime.scan_state),
        "capture_state": dict(runtime.capture_state),
        "github_quota": quota,
        "storage": storage,
        "update_info": last_update_check,
        "charts": {
            "daily_discoveries": charts["daily_discoveries"],
            "weekly_discoveries": charts["weekly_discoveries"],
            "categories": charts["categories"],
            "deliveries": charts["deliveries"],
            "screenshots": charts["screenshots"],
            "observed_growth": charts["observed_growth"],
            "storage_breakdown": [
                {"label": "Repositories", "value": int(storage.get("repositories_bytes", 0))},
                {"label": "Packages", "value": int(storage.get("packages_bytes", 0))},
                {"label": "Database", "value": int(storage.get("database_bytes", 0))},
                {"label": "Backups", "value": int(storage.get("backups_bytes", 0))},
                {"label": "Logs", "value": int(storage.get("logs_bytes", 0))},
            ],
        },
        "recent_events": runtime.events.recent(limit=20),
    }


@router.get("/about")
def about(_session: AuthenticatedSession = Depends(require_auth)) -> dict:  # noqa: B008
    return {
        "name": APP_NAME,
        "version": get_version(),
        "edition": EDITION,
        "banner_edition": BANNER_EDITION,
        "tagline": TAGLINE,
        "developer": DEVELOPER,
        "license": "MIT",
        "github_profile": GITHUB_PROFILE,
        "github_repository": GITHUB_REPO_URL,
        "instagram": INSTAGRAM_URL,
        "support": SUPPORT_URL,
    }
