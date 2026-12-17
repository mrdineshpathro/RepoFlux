"""GitHub Software Update Center endpoints: ``/api/v1/updates/*``."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from repoflux import GITHUB_REPO_URL, get_version
from repoflux.security import SecurityError
from repoflux.updater import UpdateError
from repoflux.web.auth import AuthenticatedSession
from repoflux.web.dependencies import client_ip, get_runtime, require_auth, require_csrf
from repoflux.web.schemas import UpdateApplyRequest, UpdateRollbackRequest
from repoflux.web.state import WebRuntime

router = APIRouter(prefix="/api/v1/updates", tags=["updates"])


@router.get("/status")
def update_status(
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    return {
        "installed_version": get_version(),
        "channel": runtime.config.updates.get("channel", "stable"),
        "automatic_check": bool(runtime.config.updates.get("automatic_check", True)),
        "automatic_install": bool(runtime.config.updates.get("automatic_install", False)),
        "require_signature": bool(runtime.config.updates.get("require_signature", True)),
        "releases_url": f"{GITHUB_REPO_URL}/releases",
        "last_check": runtime.db.get_state_json("last_update_check", None),
        "history": runtime.db.list_update_history(limit=30),
    }


@router.post("/check")
def check_updates(
    channel: str | None = Query(default=None, pattern="^(stable|beta)$"),
    _session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    mgr = runtime.make_updater()
    try:
        res = mgr.check_for_update(channel=channel, persist=True)
    except (UpdateError, SecurityError, Exception) as exc:
        raise HTTPException(status_code=502, detail=f"Update check failed: {exc}") from exc
    data = res.to_dict() if hasattr(res, "to_dict") else dict(res)
    if data.get("update_available"):
        runtime.events.emit("update.available", {"latest": data.get("latest_version")})
    return data


@router.post("/apply")
def apply_update(
    payload: UpdateApplyRequest,
    request: Request,
    session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    if not payload.confirm:
        raise HTTPException(
            status_code=400,
            detail="Explicit confirmation (confirm=true) is required to install updates.",
        )
    with runtime._job_lock:
        if runtime.scan_state["running"] or runtime.capture_state["running"]:
            raise HTTPException(
                status_code=409,
                detail="Wait for active discovery or capture jobs to finish before updating.",
            )
    mgr = runtime.make_updater()
    try:
        res = mgr.apply_update(
            channel=payload.channel,
            allow_unsigned=payload.allow_unsigned,
            force=payload.force,
        )
    except (UpdateError, SecurityError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if hasattr(res, "to_dict"):
        out = res.to_dict()
    elif isinstance(res, dict):
        out = {k: (str(v) if hasattr(v, "__fspath__") else v) for k, v in res.items()}
    else:
        out = {k: (str(v) if hasattr(v, "__fspath__") else v) for k, v in vars(res).items()}
    runtime.events.emit(
        "update.completed", {"status": out.get("status"), "version": out.get("to_version")}
    )
    runtime.db.record_web_audit(
        action="update.applied",
        username=session.username,
        ip_address=client_ip(request),
        detail=f"status={out.get('status')} to={out.get('to_version')}",
    )
    return out


@router.post("/rollback")
def rollback_update(
    payload: UpdateRollbackRequest,
    request: Request,
    session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    if not payload.confirm:
        raise HTTPException(
            status_code=400, detail="Explicit confirmation (confirm=true) is required to roll back."
        )
    mgr = runtime.make_updater()
    try:
        res = mgr.rollback(restore_data_backup=payload.restore_data_backup)
    except (UpdateError, SecurityError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    runtime.db.record_web_audit(
        action="update.rollback",
        username=session.username,
        ip_address=client_ip(request),
        detail=f"restore_data={payload.restore_data_backup}",
    )
    return res if isinstance(res, dict) else {"rolled_back": True, "detail": str(res)}
