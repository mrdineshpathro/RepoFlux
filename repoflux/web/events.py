"""FluxEvents — lightweight, bounded, secret-redacting real-time event & log broker.

Supports thread-safe emission from synchronous RepoFlux services and async SSE
consumption by authenticated browser sessions. Drops oldest events when a slow
subscriber fills its bounded queue and exposes ``subscriber_count`` so callers
stay idle when no dashboard client is connected.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import threading
from collections import deque
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

from repoflux.security import GLOBAL_REDACTOR, redact_mapping, redact_text
from repoflux.utils import utc_now_iso

EVENT_TYPES = frozenset(
    {
        "discovery.started",
        "discovery.progress",
        "discovery.completed",
        "repository.discovered",
        "repository.selected",
        "screenshot.started",
        "screenshot.progress",
        "screenshot.generated",
        "screenshot.validation_failed",
        "package.created",
        "telegram.upload_started",
        "telegram.delivery_completed",
        "queue.updated",
        "service.paused",
        "service.resumed",
        "health.incident",
        "update.available",
        "update.completed",
        "config.changed",
        "backup.created",
        "backup.restored",
        "capture.started",
        "capture.progress",
        "capture.completed",
        "capture.failed",
    }
)


@dataclass(frozen=True)
class EventRecord:
    id: int
    event: str
    timestamp: str
    data: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "event": self.event,
            "timestamp": self.timestamp,
            "data": self.data,
        }

    def to_sse(self) -> str:
        payload = json.dumps(self.to_dict(), ensure_ascii=False)
        return f"id: {self.id}\nevent: {self.event}\ndata: {payload}\n\n"


class _Subscriber:
    __slots__ = ("loop", "queue", "dropped")

    def __init__(self, loop: asyncio.AbstractEventLoop, maxsize: int) -> None:
        self.loop = loop
        self.queue: asyncio.Queue[EventRecord] = asyncio.Queue(maxsize=maxsize)
        self.dropped = 0


class FluxEvents:
    """Bounded pub/sub event bus with automatic secret redaction."""

    def __init__(self, *, history_size: int = 200, queue_size: int = 128) -> None:
        self._lock = threading.RLock()
        self._seq = 0
        self._history: deque[EventRecord] = deque(maxlen=max(10, history_size))
        self._queue_size = max(8, queue_size)
        self._subscribers: set[_Subscriber] = set()

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)

    def recent(self, *, limit: int = 50, since_id: int = 0) -> list[dict[str, Any]]:
        with self._lock:
            items = [r.to_dict() for r in self._history if r.id > since_id]
        return items[-max(1, min(200, limit)) :]

    def emit(self, event: str, data: dict[str, Any] | None = None) -> EventRecord:
        """Emit a redacted event from any thread."""
        clean_data = redact_mapping(data or {}, GLOBAL_REDACTOR)
        if not isinstance(clean_data, dict):
            clean_data = {"value": clean_data}
        with self._lock:
            self._seq += 1
            rec = EventRecord(
                id=self._seq,
                event=str(event)[:80],
                timestamp=utc_now_iso(),
                data=clean_data,
            )
            self._history.append(rec)
            subs = list(self._subscribers)
        for sub in subs:
            if sub.loop.is_closed():
                continue
            try:
                sub.loop.call_soon_threadsafe(self._push_nonblocking, sub, rec)
            except RuntimeError:
                continue
        return rec

    @staticmethod
    def _push_nonblocking(sub: _Subscriber, rec: EventRecord) -> None:
        if sub.queue.full():
            try:
                sub.queue.get_nowait()
                sub.dropped += 1
            except asyncio.QueueEmpty:
                pass
        try:
            sub.queue.put_nowait(rec)
        except asyncio.QueueFull:
            sub.dropped += 1

    async def subscribe(
        self, *, last_event_id: int = 0, heartbeat_seconds: float = 20.0
    ) -> AsyncIterator[str]:
        """Yield SSE-formatted frames for an authenticated client."""
        loop = asyncio.get_running_loop()
        sub = _Subscriber(loop, self._queue_size)
        with self._lock:
            backlog = (
                [r for r in self._history if r.id > last_event_id] if last_event_id > 0 else []
            )
            self._subscribers.add(sub)
        try:
            for rec in backlog[-50:]:
                yield rec.to_sse()
            yield f": connected subscriber_id={id(sub)}\n\n"
            while True:
                try:
                    rec = await asyncio.wait_for(sub.queue.get(), timeout=heartbeat_seconds)
                    yield rec.to_sse()
                except asyncio.TimeoutError:
                    yield f": heartbeat {utc_now_iso()}\n\n"
        finally:
            with self._lock:
                self._subscribers.discard(sub)


class WebLogHandler(logging.Handler):
    """Bounded, secret-redacting log handler feeding live SSE and filtered queries."""

    def __init__(self, *, maxlen: int = 1000) -> None:
        super().__init__(level=logging.DEBUG)
        self._lock = threading.RLock()
        self._seq = 0
        self._buffer: deque[dict[str, Any]] = deque(maxlen=max(50, maxlen))
        self._subs: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]] = set()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = redact_text(record.getMessage())
            if record.exc_info:
                exc_txt = redact_text(logging.Formatter().formatException(record.exc_info))
                msg = f"{msg}\n{exc_txt}"
            with self._lock:
                self._seq += 1
                entry = {
                    "id": self._seq,
                    "timestamp": utc_now_iso(),
                    "level": record.levelname,
                    "logger": record.name,
                    "message": msg[:4000],
                }
                self._buffer.append(entry)
                subs = list(self._subs)
            for loop, q in subs:
                if loop.is_closed():
                    continue
                try:
                    loop.call_soon_threadsafe(self._offer, q, entry)
                except RuntimeError:
                    continue
        except Exception:  # noqa: S110  # nosec B110
            pass

    @staticmethod
    def _offer(q: asyncio.Queue[dict[str, Any]], entry: dict[str, Any]) -> None:
        if q.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                q.get_nowait()
        with contextlib.suppress(asyncio.QueueFull):
            q.put_nowait(entry)

    def query(
        self,
        *,
        level: str | None = None,
        module: str | None = None,
        search: str | None = None,
        since: str | None = None,
        until: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        with self._lock:
            rows = list(self._buffer)
        return filter_log_entries(
            rows, level=level, module=module, search=search, since=since, until=until, limit=limit
        )

    async def subscribe(self, *, heartbeat_seconds: float = 20.0) -> AsyncIterator[str]:
        loop = asyncio.get_running_loop()
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=200)
        pair = (loop, q)
        with self._lock:
            self._subs.add(pair)
        try:
            yield ": log-stream-connected\n\n"
            while True:
                try:
                    entry = await asyncio.wait_for(q.get(), timeout=heartbeat_seconds)
                    yield f"id: {entry['id']}\nevent: log\ndata: {json.dumps(entry, ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    yield f": heartbeat {utc_now_iso()}\n\n"
        finally:
            with self._lock:
                self._subs.discard(pair)


def filter_log_entries(
    rows: list[dict[str, Any]],
    *,
    level: str | None = None,
    module: str | None = None,
    search: str | None = None,
    since: str | None = None,
    until: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    lvl = level.strip().upper() if level and level.strip() else None
    mod = module.strip().lower() if module and module.strip() else None
    q = search.strip().lower() if search and search.strip() else None
    out: list[dict[str, Any]] = []
    for row in rows:
        if lvl and lvl != "ALL" and str(row.get("level", "")).upper() != lvl:
            continue
        if mod and mod not in str(row.get("logger", "")).lower():
            continue
        ts = str(row.get("timestamp", ""))
        if since and ts and ts < since:
            continue
        if until and ts and ts > until:
            continue
        if (
            q
            and q not in str(row.get("message", "")).lower()
            and q not in str(row.get("logger", "")).lower()
        ):
            continue
        out.append(row)
    return out[-max(1, min(1000, int(limit))) :]
