"""FluxMonitor system resource & health endpoints: ``/api/v1/system/*``."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from repoflux.monitoring.health import get_health_report
from repoflux.web.auth import AuthenticatedSession
from repoflux.web.dependencies import get_runtime, require_auth
from repoflux.web.server import WebServiceManager
from repoflux.web.state import WebRuntime

router = APIRouter(prefix="/api/v1/system", tags=["system"])


@router.get("/metrics")
def system_metrics(
    force: bool = Query(default=False),
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    return runtime.monitor.collect(
        runtime.config,
        runtime.db,
        config_manager=runtime.config_manager,
        force=force,
    )


@router.get("/health")
def system_health(
    deep: bool = Query(default=False),
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    report = get_health_report(
        runtime.config, runtime.db, config_manager=runtime.config_manager, deep=deep
    )
    report["web_checks"] = WebServiceManager(
        runtime.config, runtime.config_manager, runtime.db
    ).doctor()
    return report


@router.get("/audit")
def system_audit(
    limit: int = Query(default=100, ge=1, le=500),
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    return {"items": runtime.db.list_web_audit(limit=limit)}
