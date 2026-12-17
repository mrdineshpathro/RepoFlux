"""HTTP security middleware: Host/Origin checks, CSP headers, body limits & rate limit."""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from urllib.parse import urlparse

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp

from repoflux.security import is_loopback_host

_STATE_CHANGING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

_CSP_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "font-src 'self'; "
    "connect-src 'self'; "
    "manifest-src 'self'; "
    "worker-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)


def _strip_port(host_header: str) -> str:
    raw = str(host_header or "").strip().lower()
    if raw.startswith("["):
        end = raw.find("]")
        return raw[1:end] if end != -1 else raw
    if ":" in raw:
        return raw.rsplit(":", 1)[0]
    return raw


class SlidingWindowRateLimiter:
    """Lightweight per-IP sliding-window API rate limiter."""

    def __init__(self, *, max_requests: int = 240, window_seconds: float = 60.0) -> None:
        self.max_requests = max(10, int(max_requests))
        self.window_seconds = max(1.0, float(window_seconds))
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = {}

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            q = self._buckets.get(key)
            if q is None:
                # Cap tracked keys to prevent unbounded memory growth.
                if len(self._buckets) > 4096:
                    self._buckets.clear()
                q = deque()
                self._buckets[key] = q
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= self.max_requests:
                return False
            q.append(now)
            return True


class SecurityMiddleware(BaseHTTPMiddleware):
    """Enforce Host validation, Origin checks, request size cap, rate limit & headers."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        config_getter: Callable[[], dict],
        rate_limiter: SlidingWindowRateLimiter | None = None,
    ) -> None:
        super().__init__(app)
        self._config_getter = config_getter
        self._limiter = rate_limiter or SlidingWindowRateLimiter()

    def _is_host_allowed(self, host_header: str, web_cfg: dict) -> bool:
        if not host_header:
            return False
        hostname = _strip_port(host_header)
        if not hostname:
            return False
        # Starlette TestClient uses 'testserver' by default when host is omitted.
        allowed = {"localhost", "127.0.0.1", "::1"}
        for item in web_cfg.get("allowed_hosts") or []:
            cleaned = _strip_port(str(item))
            if cleaned == "*":
                return bool(web_cfg.get("allow_remote_access", False))
            if cleaned:
                allowed.add(cleaned)
        cfg_host = _strip_port(str(web_cfg.get("host", "127.0.0.1")))
        if cfg_host and cfg_host not in {"0.0.0.0", "::"}:  # noqa: S104  # nosec B104
            allowed.add(cfg_host)
        if hostname in allowed or is_loopback_host(hostname):
            return True
        if bool(web_cfg.get("allow_remote_access", False)) and not (
            web_cfg.get("allowed_hosts") or []
        ):
            # Remote LAN access enabled with no explicit allowlist: reject malformed hosts only.
            return all(ch.isalnum() or ch in ".-:" for ch in hostname) and ".." not in hostname
        return False

    async def dispatch(self, request: Request, call_next) -> Response:
        web_cfg = self._config_getter()
        host_header = request.headers.get("host", "")
        if not self._is_host_allowed(host_header, web_cfg):
            return JSONResponse({"detail": "Invalid Host header."}, status_code=400)

        # Request body size guard (Content-Length check before reading).
        max_bytes = int(web_cfg.get("max_request_body_bytes", 2 * 1024 * 1024))
        cl_raw = request.headers.get("content-length")
        if cl_raw is not None:
            try:
                if int(cl_raw) > max_bytes:
                    return JSONResponse(
                        {"detail": f"Request body exceeds maximum of {max_bytes} bytes."},
                        status_code=413,
                    )
            except ValueError:
                return JSONResponse({"detail": "Invalid Content-Length header."}, status_code=400)

        # Strict same-origin check for state-changing requests when Origin is supplied.
        if request.method in _STATE_CHANGING_METHODS:
            origin = request.headers.get("origin")
            if origin is not None:
                if origin == "null":
                    return JSONResponse(
                        {"detail": "Cross-origin request rejected."}, status_code=403
                    )
                parsed = urlparse(origin)
                origin_host = (parsed.netloc or "").lower()
                if (
                    parsed.scheme not in {"http", "https"}
                    or origin_host != host_header.strip().lower()
                ):
                    return JSONResponse(
                        {"detail": "Cross-origin request rejected."}, status_code=403
                    )

        # Rate limit API endpoints per client IP (skip static assets).
        path = request.url.path
        if path.startswith("/api/"):
            client_ip = request.client.host if request.client else "unknown"
            if not self._limiter.allow(client_ip):
                return JSONResponse(
                    {"detail": "Rate limit exceeded. Slow down requests."},
                    status_code=429,
                    headers={"Retry-After": "60"},
                )

        # Enforce actual body size for chunked requests without Content-Length.
        if request.method in _STATE_CHANGING_METHODS and cl_raw is None:
            body = await request.body()
            if len(body) > max_bytes:
                return JSONResponse(
                    {"detail": f"Request body exceeds maximum of {max_bytes} bytes."},
                    status_code=413,
                )

        response = await call_next(request)
        response.headers.setdefault("Content-Security-Policy", _CSP_POLICY)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault(
            "Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()"
        )
        if path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store, max-age=0")
        elif path == "/service-worker.js":
            response.headers["Cache-Control"] = "no-cache"
            response.headers["Service-Worker-Allowed"] = "/"
        return response
