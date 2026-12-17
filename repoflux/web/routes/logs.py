"""Live, filtered, redacted log viewer endpoints: ``/api/v1/logs/*``."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response, StreamingResponse

from repoflux.security import redact_text
from repoflux.web.auth import AuthenticatedSession
from repoflux.web.dependencies import get_runtime, require_auth
from repoflux.web.events import filter_log_entries
from repoflux.web.state import WebRuntime

router = APIRouter(prefix="/api/v1/logs", tags=["logs"])

_TEXT_LOG_RE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2})\s*\|\s*(?P<lvl>[A-Z]+)\s*\|\s*(?P<mod>[^|]+?)\s*\|\s*(?P<msg>.*)$"
)


def _read_tail_lines(path: Path, max_lines: int = 800) -> list[str]:
    if not path.is_file() or path.is_symlink():
        return []
    try:
        # Bound read to last 512 KiB for low-RAM Termux safety.
        size = path.stat().st_size
        with path.open("rb") as fh:
            if size > 512 * 1024:
                fh.seek(size - 512 * 1024)
            chunk = fh.read().decode("utf-8", errors="replace")
        return chunk.splitlines()[-max_lines:]
    except OSError:
        return []


def _parse_log_lines(lines: list[str]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for idx, raw in enumerate(lines, start=1):
        clean = redact_text(raw)
        if clean.startswith("{"):
            try:
                obj = json.loads(clean)
                entries.append(
                    {
                        "id": idx,
                        "timestamp": str(obj.get("timestamp", "")),
                        "level": str(obj.get("level", "INFO")).upper(),
                        "logger": str(obj.get("logger", "repoflux")),
                        "message": redact_text(str(obj.get("message", ""))),
                    }
                )
                continue
            except ValueError:
                pass
        m = _TEXT_LOG_RE.match(clean)
        if m:
            entries.append(
                {
                    "id": idx,
                    "timestamp": m.group("ts").replace(" ", "T") + "Z",
                    "level": m.group("lvl"),
                    "logger": m.group("mod").strip(),
                    "message": m.group("msg"),
                }
            )
        elif clean.strip():
            entries.append(
                {
                    "id": idx,
                    "timestamp": "",
                    "level": "INFO",
                    "logger": "repoflux",
                    "message": clean,
                }
            )
    return entries


@router.get("")
def get_logs(
    level: str | None = None,
    module: str | None = None,
    search: str | None = None,
    since: str | None = None,
    until: str | None = None,
    source: str = Query(default="all", pattern="^(all|memory|file|web|service)$"),
    limit: int = Query(default=200, ge=1, le=1000),
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    rows: list[dict[str, Any]] = []
    logs_dir = runtime.config.paths.logs_dir
    if source in {"all", "file"}:
        rows.extend(_parse_log_lines(_read_tail_lines(logs_dir / "repoflux.log")))
    if source == "web":
        rows.extend(_parse_log_lines(_read_tail_lines(logs_dir / "web.log")))
    if source == "service":
        rows.extend(_parse_log_lines(_read_tail_lines(logs_dir / "service.log")))
    if source in {"all", "memory"}:
        rows.extend(runtime.log_handler.query(limit=limit))
    filtered = filter_log_entries(
        rows, level=level, module=module, search=search, since=since, until=until, limit=limit
    )
    return {"items": filtered, "total": len(filtered)}


@router.get("/download")
def download_logs(
    source: str = Query(default="repoflux", pattern="^(repoflux|web|service)$"),
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> Response:
    log_path = runtime.config.paths.logs_dir / f"{source}.log"
    lines = [redact_text(line) for line in _read_tail_lines(log_path, max_lines=4000)]
    if source == "repoflux" and not lines:
        lines = [
            f"{e['timestamp']} | {e['level']} | {e['logger']} | {e['message']}"
            for e in runtime.log_handler.query(limit=1000)
        ]
    content = "\n".join(lines) + ("\n" if lines else "")
    return Response(
        content=content,
        media_type="text/plain; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="repoflux-{source}-sanitized.log"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/stream")
async def stream_logs(
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> StreamingResponse:
    return StreamingResponse(
        runtime.log_handler.subscribe(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-store",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )
