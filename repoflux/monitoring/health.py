"""FluxMonitor health aggregation wrapping ``repoflux.health``."""

from __future__ import annotations

from typing import Any

from repoflux.config import ConfigManager, RepoFluxConfig
from repoflux.database import Database
from repoflux.health import run_doctor
from repoflux.service import ServiceManager


def get_health_report(
    config: RepoFluxConfig,
    db: Database,
    *,
    config_manager: ConfigManager | None = None,
    deep: bool = False,
) -> dict[str, Any]:
    """Return structured doctor checks and recent FluxGuard health events."""
    svc = ServiceManager(config, config_manager, db).status() if config_manager else None
    doc = run_doctor(config, db, deep=deep, service_status=svc)
    checks = list(doc.get("checks") or [])
    events = db.list_health_events(limit=50)
    overall = "ok"
    if any(c.get("status") in {"error", "fail", "critical"} for c in checks):
        overall = "error"
    elif any(c.get("status") in {"warn", "warning"} for c in checks):
        overall = "warning"
    return {
        "overall": overall,
        "checks": checks,
        "events": events,
    }
