"""Browser-based Scheduler endpoints: ``/api/v1/scheduler/*``."""

from __future__ import annotations

from copy import deepcopy

from fastapi import APIRouter, Depends, HTTPException, Request

from repoflux.config import SCHEDULER_MODE_INTERVALS, ConfigError, validate_config
from repoflux.service import ServiceManager
from repoflux.web.auth import AuthenticatedSession
from repoflux.web.dependencies import client_ip, get_runtime, require_auth, require_csrf
from repoflux.web.schemas import SchedulerUpdateRequest
from repoflux.web.state import WebRuntime

router = APIRouter(prefix="/api/v1/scheduler", tags=["scheduler"])


@router.get("")
def get_scheduler(
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    cfg = runtime.config
    svc = ServiceManager(cfg, runtime.config_manager, runtime.db).status()
    return {
        "mode": cfg.discovery.get("mode", "balanced"),
        "modes": SCHEDULER_MODE_INTERVALS,
        "scan_interval_seconds": cfg.discovery.get("scan_interval_seconds", 21600),
        "max_daily_deliveries": cfg.discovery.get("max_daily_deliveries", 40),
        "timezone": cfg.application.get("timezone", "Asia/Kolkata"),
        "preferred_delivery_hours": cfg.scheduler.get("preferred_delivery_hours", []),
        "active_days": cfg.scheduler.get(
            "active_days", ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
        ),
        "maintenance_windows": cfg.scheduler.get("maintenance_windows", []),
        "wifi_only_upload": bool(cfg.performance.get("wifi_only_upload", False)),
        "charging_only_capture": bool(cfg.performance.get("charging_only_capture", False)),
        "battery_aware": bool(cfg.performance.get("battery_aware", True)),
        "last_scan_at": runtime.db.get_state("last_scan_at"),
        "next_scan_at": runtime.db.get_state("next_scan_at"),
        "next_due_task_at": runtime.db.next_due_task_time(),
        "missed_scans": int(runtime.db.get_state("missed_scans", "0") or 0),
        "paused": runtime.db.get_state("paused", "false") == "true",
        "service": svc,
        "recent_scans": runtime.db.list_scan_runs(limit=15),
    }


@router.put("")
def update_scheduler(
    payload: SchedulerUpdateRequest,
    request: Request,
    session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    data = deepcopy(runtime.config.data)
    if payload.mode is not None:
        data["discovery"]["mode"] = payload.mode
        if payload.mode in SCHEDULER_MODE_INTERVALS and payload.scan_interval_seconds is None:
            data["discovery"]["scan_interval_seconds"] = SCHEDULER_MODE_INTERVALS[payload.mode]
    if payload.scan_interval_seconds is not None:
        data["discovery"]["scan_interval_seconds"] = payload.scan_interval_seconds
    if payload.max_daily_deliveries is not None:
        data["discovery"]["max_daily_deliveries"] = payload.max_daily_deliveries
    if payload.timezone is not None:
        data["application"]["timezone"] = payload.timezone.strip()
    if payload.preferred_delivery_hours is not None:
        data["scheduler"]["preferred_delivery_hours"] = sorted(
            set(payload.preferred_delivery_hours)
        )
    if payload.active_days is not None:
        data["scheduler"]["active_days"] = [d.strip().lower() for d in payload.active_days]
    if payload.maintenance_windows is not None:
        data["scheduler"]["maintenance_windows"] = [
            w.strip()[:40] for w in payload.maintenance_windows if w.strip()
        ]
    if payload.wifi_only_upload is not None:
        data["performance"]["wifi_only_upload"] = payload.wifi_only_upload
    if payload.charging_only_capture is not None:
        data["performance"]["charging_only_capture"] = payload.charging_only_capture
    if payload.battery_aware is not None:
        data["performance"]["battery_aware"] = payload.battery_aware
    try:
        validate_config(data)
    except ConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    runtime.config_manager.save_config_dict(data)
    runtime.reload_config()
    runtime.events.emit("config.changed", {"section": "scheduler", "by": session.username})
    runtime.db.record_web_audit(
        action="scheduler.updated", username=session.username, ip_address=client_ip(request)
    )
    return {"saved": True, "mode": runtime.config.discovery["mode"]}
