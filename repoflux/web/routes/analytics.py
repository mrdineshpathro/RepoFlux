"""Repository Analytics & export endpoints: ``/api/v1/analytics/*``."""

from __future__ import annotations

import csv
import io
import json
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response

from repoflux.utils import to_iso, utc_now
from repoflux.web.auth import AuthenticatedSession
from repoflux.web.dependencies import get_runtime, require_auth
from repoflux.web.state import WebRuntime

router = APIRouter(prefix="/api/v1/analytics", tags=["analytics"])


def _resolve_range(
    days: int | None, since: str | None, until: str | None, default_days: int
) -> tuple[str, str]:
    now = utc_now()
    until_iso = until.strip() if until and until.strip() else (to_iso(now) or "")
    if since and since.strip():
        since_iso = since.strip()
    else:
        d = max(1, min(365, int(days if days is not None else default_days)))
        since_iso = to_iso(now - timedelta(days=d)) or ""
    return since_iso, until_iso


@router.get("/summary")
def analytics_summary(
    days: int | None = Query(default=None, ge=1, le=365),
    since: str | None = None,
    until: str | None = None,
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    if not bool(runtime.config.analytics.get("enabled", True)):
        raise HTTPException(
            status_code=403, detail="Analytics module is disabled in configuration."
        )
    default_days = int(runtime.config.analytics.get("default_date_range", 7))
    since_iso, until_iso = _resolve_range(days, since, until, default_days)
    return runtime.db.get_analytics_summary(since_iso, until_iso)


@router.get("/export")
def export_analytics(
    fmt: str = Query(default="json", pattern="^(json|csv)$"),
    days: int | None = Query(default=None, ge=1, le=365),
    since: str | None = None,
    until: str | None = None,
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> Response:
    if not bool(runtime.config.analytics.get("export_enabled", True)):
        raise HTTPException(
            status_code=403, detail="Analytics export is disabled in configuration."
        )
    default_days = int(runtime.config.analytics.get("default_date_range", 7))
    since_iso, until_iso = _resolve_range(days, since, until, default_days)
    rows: list[dict] = []
    page = 1
    max_export_rows = 5000
    while len(rows) < max_export_rows:
        batch, total = runtime.db.query_repositories(
            since_iso=since_iso,
            until_iso=until_iso,
            order_by="discovered_at",
            page=page,
            page_size=200,
        )
        if not batch:
            break
        rows.extend(batch)
        if len(rows) >= total or len(batch) < 200:
            break
        page += 1
    rows = rows[:max_export_rows]
    if fmt == "json":
        summary = runtime.db.get_analytics_summary(since_iso, until_iso)
        payload = json.dumps({"summary": summary, "repositories": rows}, indent=2, default=str)
        return Response(
            content=payload,
            media_type="application/json",
            headers={"Content-Disposition": 'attachment; filename="repoflux-analytics.json"'},
        )
    buf = io.StringIO()
    cols = [
        "github_id",
        "full_name",
        "url",
        "stars",
        "forks",
        "language",
        "discovery_category",
        "viral_score",
        "stars_per_day_measured",
        "discovered_at",
        "screenshot_status",
        "delivery_status",
    ]
    writer = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
    writer.writeheader()
    for r in rows:
        writer.writerow(r)
    return Response(
        content=buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="repoflux-analytics.csv"'},
    )
