"""HTML page routes, PWA root assets, and offline documentation viewer."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from repoflux import (
    APP_NAME,
    BANNER_EDITION,
    DEVELOPER,
    EDITION,
    GITHUB_PROFILE,
    GITHUB_REPO_URL,
    INSTAGRAM_URL,
    SUPPORT_URL,
    TAGLINE,
    get_version,
)
from repoflux.web.auth import AuthenticatedSession
from repoflux.web.dependencies import get_optional_session, get_runtime, require_auth
from repoflux.web.state import WebRuntime

WEB_DIR = Path(__file__).resolve().parent.parent
TEMPLATES = Jinja2Templates(directory=str(WEB_DIR / "templates"))
STATIC_DIR = WEB_DIR / "static"
REPO_ROOT = WEB_DIR.parent.parent

router = APIRouter(include_in_schema=False)

_SECTION_TEMPLATES: dict[str, str] = {
    "overview": "dashboard.html",
    "discover": "dashboard.html",
    "repositories": "repositories.html",
    "trending": "repositories.html",
    "hidden-gems": "repositories.html",
    "watchlists": "repositories.html",
    "favorites": "repositories.html",
    "screenshots": "gallery.html",
    "capture": "gallery.html",
    "packages": "packages.html",
    "telegram": "telegram.html",
    "queue": "telegram.html",
    "analytics": "analytics.html",
    "scheduler": "settings.html",
    "system": "dashboard.html",
    "logs": "dashboard.html",
    "settings": "settings.html",
    "backups": "settings.html",
    "updates": "updates.html",
    "docs": "updates.html",
    "about": "updates.html",
}

_ALLOWED_DOCS = {
    "README": "README.md",
    "WEB_DASHBOARD": "docs/WEB_DASHBOARD.md",
    "WEB_API": "docs/WEB_API.md",
    "WEB_SECURITY": "docs/WEB_SECURITY.md",
    "INSTALLATION": "docs/INSTALLATION.md",
    "CONFIGURATION": "docs/CONFIGURATION.md",
    "CLI": "docs/CLI.md",
    "SCREENSHOTS": "docs/SCREENSHOTS.md",
    "TELEGRAM": "docs/TELEGRAM.md",
    "ARCHITECTURE": "docs/ARCHITECTURE.md",
    "UPDATING": "docs/UPDATING.md",
    "TROUBLESHOOTING": "docs/TROUBLESHOOTING.md",
    "CHANGELOG": "CHANGELOG.md",
}


def _base_ctx(
    request: Request, runtime: WebRuntime, section: str, session: AuthenticatedSession | None
) -> dict:
    return {
        "request": request,
        "app_name": APP_NAME,
        "version": get_version(),
        "edition": EDITION,
        "banner_edition": BANNER_EDITION,
        "tagline": TAGLINE,
        "developer": DEVELOPER,
        "github_profile": GITHUB_PROFILE,
        "github_repo_url": GITHUB_REPO_URL,
        "instagram_url": INSTAGRAM_URL,
        "support_url": SUPPORT_URL,
        "section": section,
        "theme": runtime.config.web.get("theme", "dark"),
        "pwa_enabled": bool(runtime.config.web.get("pwa_enabled", True)),
        "live_updates": bool(runtime.config.web.get("live_updates", True)),
        "username": session.username if session else "",
    }


@router.get("/manifest.json")
def manifest() -> FileResponse:
    return FileResponse(STATIC_DIR / "manifest.json", media_type="application/manifest+json")


@router.get("/service-worker.js")
def service_worker() -> FileResponse:
    return FileResponse(STATIC_DIR / "service-worker.js", media_type="application/javascript")


@router.get("/favicon.ico")
@router.get("/favicon.svg")
def favicon() -> FileResponse:
    return FileResponse(STATIC_DIR / "icons" / "favicon.svg", media_type="image/svg+xml")


@router.get("/offline", response_class=HTMLResponse)
def offline_page(
    request: Request,
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> HTMLResponse:
    return TEMPLATES.TemplateResponse(
        request, "offline.html", _base_ctx(request, runtime, "offline", None)
    )


@router.get("/login", response_class=HTMLResponse, response_model=None)
def login_page(
    request: Request,
    session: AuthenticatedSession | None = Depends(get_optional_session),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
):
    if session is not None and not runtime.auth.needs_setup():
        return RedirectResponse(url="/", status_code=302)
    ctx = _base_ctx(request, runtime, "login", None)
    ctx["needs_setup"] = runtime.auth.needs_setup()
    return TEMPLATES.TemplateResponse(request, "login.html", ctx)


@router.get("/api/v1/docs", include_in_schema=True)
def list_docs(_session: AuthenticatedSession = Depends(require_auth)) -> dict:  # noqa: B008
    available = []
    for doc_id, rel in _ALLOWED_DOCS.items():
        p = REPO_ROOT / rel
        if p.is_file():
            available.append({"id": doc_id, "title": doc_id.replace("_", " ").title(), "file": rel})
    return {"items": available}


@router.get("/api/v1/docs/{doc_id}", include_in_schema=True)
def get_doc(doc_id: str, _session: AuthenticatedSession = Depends(require_auth)) -> dict:  # noqa: B008
    rel = _ALLOWED_DOCS.get(doc_id.upper())
    if not rel:
        raise HTTPException(status_code=404, detail="Document not found.")
    p = REPO_ROOT / rel
    if not p.is_file():
        raise HTTPException(status_code=404, detail="Document file not bundled in this install.")
    return {
        "id": doc_id.upper(),
        "title": doc_id.replace("_", " ").title(),
        "content": p.read_text(encoding="utf-8", errors="replace"),
    }


def _render_app(
    request: Request, section: str, session: AuthenticatedSession | None, runtime: WebRuntime
):
    if runtime.auth.needs_setup() or session is None:
        return RedirectResponse(url="/login", status_code=302)
    tpl = _SECTION_TEMPLATES.get(section, "dashboard.html")
    return TEMPLATES.TemplateResponse(
        request,
        tpl,
        _base_ctx(request, runtime, section, session),
        headers={"Cache-Control": "no-store"},
    )


@router.get("/", response_class=HTMLResponse, response_model=None)
def root_page(
    request: Request,
    session: AuthenticatedSession | None = Depends(get_optional_session),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
):
    return _render_app(request, "overview", session, runtime)


@router.get("/{section}", response_class=HTMLResponse, response_model=None)
def section_page(
    section: str,
    request: Request,
    session: AuthenticatedSession | None = Depends(get_optional_session),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
):
    if section not in _SECTION_TEMPLATES:
        raise HTTPException(status_code=404, detail="Page not found.")
    return _render_app(request, section, session, runtime)
