"""Delivery Queue management endpoints: ``/api/v1/queue/*``."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from repoflux.delivery.delivery_queue import DeliveryQueueManager
from repoflux.web.auth import AuthenticatedSession
from repoflux.web.dependencies import client_ip, get_runtime, require_auth, require_csrf
from repoflux.web.schemas import QueuePriorityRequest, QueueRetryRequest, ResolveUncertainRequest
from repoflux.web.state import WebRuntime

router = APIRouter(prefix="/api/v1/queue", tags=["queue"])


@router.get("")
def list_queue(
    task_type: str | None = None,
    status: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    items = runtime.db.list_queue_enriched(task_type=task_type, status=status, limit=limit)
    # Count pipeline stage breakdown directly from repositories + blocklists.
    with runtime.db.readonly() as conn:
        stage_rows = conn.execute(
            "SELECT COALESCE(pipeline_stage, 'discovered') AS st, COUNT(*) FROM repositories GROUP BY st"
        ).fetchall()
        stages = {str(r[0]): int(r[1]) for r in stage_rows}
        blocked = conn.execute(
            "SELECT COUNT(*) FROM blocklists WHERE list_kind = 'block'"
        ).fetchone()
        stages["blocked"] = int(blocked[0]) if blocked else 0
    return {
        "paused": runtime.db.get_state("paused", "false") == "true",
        "delivery_paused": runtime.db.get_state("delivery_paused", "false") == "true",
        "items": items,
        "stages": stages,
        "uncertain": runtime.db.query_repositories(
            delivery_status="uncertain", page=1, page_size=50
        )[0],
    }


@router.post("/pause")
def pause_queue(
    request: Request,
    session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    runtime.db.set_state("paused", "true")
    runtime.db.set_state("delivery_paused", "true")
    runtime.events.emit("service.paused", {"scope": "queue", "by": session.username})
    runtime.db.record_web_audit(
        action="queue.paused", username=session.username, ip_address=client_ip(request)
    )
    return {"paused": True}


@router.post("/resume")
def resume_queue(
    request: Request,
    session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    runtime.db.set_state("paused", "false")
    runtime.db.set_state("delivery_paused", "false")
    runtime.events.emit("service.resumed", {"scope": "queue", "by": session.username})
    runtime.db.record_web_audit(
        action="queue.resumed", username=session.username, ip_address=client_ip(request)
    )
    return {"paused": False}


@router.post("/retry")
def retry_failed(
    payload: QueueRetryRequest,
    request: Request,
    session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    count = runtime.db.retry_failed_tasks(payload.github_id)
    if payload.confirm_uncertain:
        dqm = DeliveryQueueManager(runtime.config, runtime.db)
        count += dqm.requeue_failed(github_id=payload.github_id, include_uncertain=True)
    runtime.events.emit("queue.updated", {"action": "retry", "count": count})
    runtime.db.record_web_audit(
        action="queue.retried",
        username=session.username,
        target=str(payload.github_id or "all"),
        ip_address=client_ip(request),
        detail=f"count={count} confirm_uncertain={payload.confirm_uncertain}",
    )
    return {"requeued": count}


@router.post("/tasks/{task_id}/cancel")
def cancel_task(
    task_id: int,
    request: Request,
    session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    ok = runtime.db.cancel_task(task_id)
    if not ok:
        raise HTTPException(
            status_code=404,
            detail="Task not found or cannot be cancelled (only pending/retry_scheduled tasks can be cancelled).",
        )
    runtime.events.emit("queue.updated", {"action": "cancelled", "task_id": task_id})
    runtime.db.record_web_audit(
        action="queue.task_cancelled",
        username=session.username,
        target=str(task_id),
        ip_address=client_ip(request),
    )
    return {"cancelled": True, "task_id": task_id}


@router.patch("/tasks/{task_id}/priority")
def set_task_priority(
    task_id: int,
    payload: QueuePriorityRequest,
    request: Request,
    session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    ok = runtime.db.update_task_priority(task_id, payload.priority)
    if not ok:
        raise HTTPException(status_code=404, detail="Task not found.")
    runtime.events.emit(
        "queue.updated", {"action": "priority", "task_id": task_id, "priority": payload.priority}
    )
    runtime.db.record_web_audit(
        action="queue.priority_updated",
        username=session.username,
        target=str(task_id),
        ip_address=client_ip(request),
        detail=f"priority={payload.priority}",
    )
    return {"updated": True, "task_id": task_id, "priority": payload.priority}


@router.post("/uncertain/{github_id}/resolve")
def resolve_uncertain(
    github_id: int,
    payload: ResolveUncertainRequest,
    request: Request,
    session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    """Explicitly reconcile an uncertain Telegram delivery as delivered or retry."""
    repo = runtime.db.get_repository(github_id)
    if not repo:
        raise HTTPException(status_code=404, detail="Repository not found.")
    if repo.get("delivery_status") != "uncertain":
        raise HTTPException(status_code=409, detail="Repository delivery is not marked uncertain.")
    res = runtime.db.resolve_uncertain_delivery(github_id, payload.resolution)
    if not res:
        from repoflux.utils import utc_now_iso

        now = utc_now_iso()
        if payload.resolution == "delivered":
            with runtime.db.transaction() as conn:
                conn.execute(
                    """
                    UPDATE repositories
                    SET delivery_status = 'delivered', queue_state = 'delivered',
                        pipeline_stage = 'fully_delivered',
                        delivered_at = COALESCE(delivered_at, ?), last_error = NULL
                    WHERE github_id = ?
                    """,
                    (now, github_id),
                )
            res = True
        elif payload.resolution == "retry":
            runtime.db.reset_delivery_components_for_resend(github_id)
            with runtime.db.transaction() as conn:
                conn.execute(
                    """
                    UPDATE repositories
                    SET delivery_status = 'pending', queue_state = 'retry_scheduled',
                        last_error = NULL
                    WHERE github_id = ?
                    """,
                    (github_id,),
                )
            runtime.db.enqueue_task(github_id, "delivery", reset_if_exists=True)
            res = True
    runtime.events.emit(
        "queue.updated",
        {"action": "uncertain_resolved", "github_id": github_id, "resolution": payload.resolution},
    )
    runtime.db.record_web_audit(
        action="queue.uncertain_resolved",
        username=session.username,
        target=str(github_id),
        ip_address=client_ip(request),
        detail=f"resolution={payload.resolution}",
    )
    return {"resolved": bool(res), "github_id": github_id, "resolution": payload.resolution}
