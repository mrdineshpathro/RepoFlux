"""FastAPI application factory for RepoFlux v1.3.0."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

from repoflux import APP_NAME, EDITION, get_version
from repoflux.config import ConfigManager
from repoflux.database import Database
from repoflux.web.auth import AuthenticatedSession
from repoflux.web.dependencies import require_auth
from repoflux.web.middleware import SecurityMiddleware, SlidingWindowRateLimiter
from repoflux.web.routes import API_ROUTERS, pages
from repoflux.web.state import WebRuntime

STATIC_DIR = Path(__file__).resolve().parent / "static"


class _SSEAwareGZipMiddleware:
    """Apply GZip compression only to non-streaming HTTP responses."""

    def __init__(self, app: ASGIApp, minimum_size: int = 1024) -> None:
        self.app = app
        self.gzip = GZipMiddleware(app, minimum_size=minimum_size)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and str(scope.get("path", "")).endswith("/stream"):
            await self.app(scope, receive, send)
            return
        await self.gzip(scope, receive, send)


def create_app(
    home: str | Path | None = None,
    *,
    config_manager: ConfigManager | None = None,
    db: Database | None = None,
    runtime: WebRuntime | None = None,
    rate_limit_per_minute: int = 240,
) -> FastAPI:
    """Create and configure the RepoFlux FastAPI application."""
    rt = runtime or WebRuntime(home=home, config_manager=config_manager, db=db)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            if runtime is None:
                rt.shutdown()

    # Interactive API docs are disabled by default (§23); exposed only behind auth when configured.
    app = FastAPI(
        title=f"{APP_NAME} API",
        description=EDITION,
        version=get_version(),
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.runtime = rt

    if bool(rt.config.web.get("expose_docs", False)):

        @app.get("/api/openapi.json", include_in_schema=False)
        def protected_openapi(
            _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
        ) -> JSONResponse:
            return JSONResponse(app.openapi())

        @app.get("/api/docs", include_in_schema=False)
        def protected_docs(
            _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
        ) -> HTMLResponse:
            import html as _html
            import json as _json

            schema = app.openapi()
            rows = []
            for path, methods in sorted((schema.get("paths") or {}).items()):
                for method, spec in sorted(methods.items()):
                    if method.lower() in {"get", "post", "put", "patch", "delete"}:
                        summary = (
                            (spec or {}).get("summary") or (spec or {}).get("operationId") or ""
                        )
                        rows.append(
                            f"<tr><td><code>{_html.escape(method.upper())}</code></td>"
                            f"<td><code>{_html.escape(path)}</code></td>"
                            f"<td>{_html.escape(str(summary))}</td></tr>"
                        )
            body = (
                "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
                f"<title>{_html.escape(APP_NAME)} API Reference</title>"
                "<link rel='stylesheet' href='/static/css/theme.css'>"
                "<link rel='stylesheet' href='/static/css/app.css'></head>"
                "<body style='padding:24px;max-width:1080px;margin:auto;'>"
                f"<h1>{_html.escape(APP_NAME)} v{_html.escape(get_version())} OpenAPI Reference</h1>"
                "<p>Offline summary (no external CDN). Raw schema: "
                "<a href='/api/openapi.json'><code>/api/openapi.json</code></a></p>"
                "<table><thead><tr><th>Method</th><th>Path</th><th>Summary</th></tr></thead>"
                f"<tbody>{''.join(rows)}</tbody></table>"
                f"<details style='margin-top:16px;'><summary>OpenAPI JSON ({len(rows)} operations)</summary>"
                f"<pre class='doc-pre'>{_html.escape(_json.dumps(schema, indent=2))}</pre>"
                "</details></body></html>"
            )
            return HTMLResponse(body, headers={"Cache-Control": "no-store"})

    app.add_middleware(_SSEAwareGZipMiddleware, minimum_size=1024)
    app.add_middleware(
        SecurityMiddleware,
        config_getter=lambda: rt.config.web,
        rate_limiter=SlidingWindowRateLimiter(
            max_requests=rate_limit_per_minute, window_seconds=60.0
        ),
    )

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    for router in API_ROUTERS:
        app.include_router(router)
    app.include_router(pages.router)

    return app
