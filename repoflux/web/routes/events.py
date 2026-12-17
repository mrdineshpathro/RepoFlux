"""FluxEvents SSE streaming endpoints: ``/api/v1/events/*``."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, Query
from fastapi.responses import StreamingResponse

from repoflux.web.auth import AuthenticatedSession
from repoflux.web.dependencies import get_runtime, require_auth
from repoflux.web.state import WebRuntime

router = APIRouter(prefix="/api/v1/events", tags=["events"])


@router.get("/recent")
def recent_events(
    limit: int = Query(default=50, ge=1, le=200),
    since_id: int = Query(default=0, ge=0),
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    return {
        "items": runtime.events.recent(limit=limit, since_id=since_id),
        "subscribers": runtime.events.subscriber_count,
    }


@router.get("/stream")
async def stream_events(
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    since_id: int = Query(default=0, ge=0),
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> StreamingResponse:
    parsed_id = since_id
    if last_event_id and last_event_id.strip().isdigit():
        parsed_id = max(parsed_id, int(last_event_id.strip()))
    return StreamingResponse(
        runtime.events.subscribe(last_event_id=parsed_id),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-store",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )
