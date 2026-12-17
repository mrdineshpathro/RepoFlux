"""Screenshot Gallery and Manual Capture Manager: ``/api/v1/screenshots/*``."""

from __future__ import annotations

import contextlib
import logging
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse

from repoflux.capture._png import read_png_dimensions
from repoflux.config import ConfigError, validate_config
from repoflux.packaging.folder_manager import FolderManager
from repoflux.packaging.zip_builder import ZipBuilder
from repoflux.security import SecurityError, validate_github_repo_url
from repoflux.utils import utc_now_iso
from repoflux.web.auth import AuthenticatedSession
from repoflux.web.dependencies import client_ip, get_runtime, require_auth, require_csrf
from repoflux.web.schemas import CaptureSettingsUpdate, ManualCaptureRequest
from repoflux.web.state import ALLOWED_IMAGE_SUFFIXES, WebRuntime, is_safe_contained_file

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/screenshots", tags=["screenshots"])


def _image_meta(
    path: Path, base: Path, *, kind: str, sequence: int | None = None
) -> dict[str, Any]:
    rel = path.resolve().relative_to(base.resolve()).as_posix()
    st = path.stat()
    w, h = 0, 0
    with contextlib.suppress(Exception):
        w, h = read_png_dimensions(path)
    encoded = quote(rel, safe="")
    return {
        "name": path.name,
        "kind": kind,
        "sequence": sequence,
        "relative_path": rel,
        "width": w,
        "height": h,
        "size_bytes": st.st_size,
        "modified_at": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc)
        .isoformat()
        .replace("+00:00", "Z"),
        "preview_url": f"/api/v1/screenshots/image?path={encoded}&preview=1",
        "full_url": f"/api/v1/screenshots/image?path={encoded}&preview=0",
        "download_url": f"/api/v1/screenshots/image?path={encoded}&download=1",
    }


def _folder_manager(runtime: WebRuntime) -> FolderManager:
    return FolderManager(
        runtime.config.paths.repositories_dir,
        date_wise=bool(runtime.config.storage.get("date_wise_folders", True)),
    )


@router.get("/gallery")
def list_gallery(
    q: str | None = None,
    limit: int = Query(default=40, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    base = runtime.config.paths.repositories_dir
    if not base.is_dir():
        return {"items": [], "total": 0}
    fm = _folder_manager(runtime)
    folders = fm.list_folders()
    needle = q.strip().lower() if q and q.strip() else None
    matched = []
    for rf in folders:
        if needle and needle not in rf.folder_name.lower():
            continue
        shots = rf.list_vertical_screenshots()
        has_full = rf.full_screenshot_file.is_file()
        legacy = rf.root / "screenshot.png"
        has_legacy = legacy.is_file()
        if not shots and not has_full and not has_legacy:
            continue
        matched.append((rf, shots, has_full, legacy if has_legacy else None))
    # Newest folders first by mtime.
    matched.sort(key=lambda item: item[0].root.stat().st_mtime, reverse=True)
    total = len(matched)
    page_items = []
    for rf, shots, has_full, legacy in matched[offset : offset + limit]:
        cover = None
        if shots:
            cover = _image_meta(shots[0], base, kind="vertical", sequence=1)
        elif has_full:
            cover = _image_meta(rf.full_screenshot_file, base, kind="full")
        elif legacy:
            cover = _image_meta(legacy, base, kind="legacy")
        page_items.append(
            {
                "folder_name": rf.folder_name,
                "date_bucket": rf.date_str or "legacy",
                "has_full_page": has_full,
                "vertical_count": len(shots),
                "total_bytes": rf.total_bytes(),
                "cover": cover,
                "repo_url": (
                    rf.github_link_file.read_text(encoding="utf-8", errors="ignore").strip()
                    if rf.github_link_file.is_file()
                    else None
                ),
            }
        )
    return {"items": page_items, "total": total}


@router.get("/folder/{folder_name}")
def get_folder_screenshots(
    folder_name: str,
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    if (
        "/" in folder_name
        or "\\" in folder_name
        or ".." in folder_name
        or folder_name.startswith(".")
    ):
        raise HTTPException(status_code=400, detail="Invalid folder name.")
    base = runtime.config.paths.repositories_dir
    rf = next(
        (c for c in _folder_manager(runtime).list_folders() if c.folder_name == folder_name), None
    )
    if rf is None:
        raise HTTPException(status_code=404, detail="Repository screenshot folder not found.")
    full_img = (
        _image_meta(rf.full_screenshot_file, base, kind="full")
        if rf.full_screenshot_file.is_file()
        else None
    )
    legacy_path = rf.root / "screenshot.png"
    legacy_img = _image_meta(legacy_path, base, kind="legacy") if legacy_path.is_file() else None
    verticals = [
        _image_meta(p, base, kind="vertical", sequence=idx + 1)
        for idx, p in enumerate(rf.list_vertical_screenshots())
    ]
    extras = [_image_meta(p, base, kind="extra") for p in rf.list_extra_pages()]
    repo_url = (
        rf.github_link_file.read_text(encoding="utf-8", errors="ignore").strip()
        if rf.github_link_file.is_file()
        else None
    )
    pkg_dir = runtime.config.paths.packages_dir
    matching_zips = []
    if pkg_dir.is_dir():
        for zp in sorted(pkg_dir.glob(f"{rf.folder_name}*.zip")):
            if zp.is_file() and not zp.is_symlink():
                matching_zips.append(
                    {
                        "name": zp.name,
                        "size_bytes": zp.stat().st_size,
                        "download_url": f"/api/v1/packages/download/{quote(zp.name, safe='')}",
                    }
                )
    return {
        "folder_name": rf.folder_name,
        "repo_url": repo_url,
        "full_page": full_img or legacy_img,
        "vertical": verticals,
        "extras": extras,
        "packages": matching_zips,
    }


@router.get("/image")
def serve_image(
    path: str = Query(..., min_length=1, max_length=500),
    preview: int = Query(default=0, ge=0, le=1),
    max_width: int = Query(default=420, ge=80, le=1080),
    download: int = Query(default=0, ge=0, le=1),
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> FileResponse:
    cleaned = str(path).strip().lstrip("/")
    if not cleaned or ".." in Path(cleaned).parts:
        raise HTTPException(status_code=400, detail="Invalid screenshot path.")
    resolved = is_safe_contained_file(
        runtime.config.paths.repositories_dir / cleaned,
        runtime.config.paths.repositories_dir,
        allowed_suffixes=ALLOWED_IMAGE_SUFFIXES,
    )
    if resolved is None:
        raise HTTPException(status_code=404, detail="Screenshot not found.")
    serve_path = resolved
    media_type = "image/png"
    if preview == 1 and download == 0:
        serve_path = runtime.get_or_create_preview(resolved, max_width=max_width)
        if serve_path.suffix.lower() in {".jpg", ".jpeg"}:
            media_type = "image/jpeg"
    headers = {"Cache-Control": "private, max-age=300"}
    if download == 1:
        return FileResponse(
            serve_path, media_type="image/png", filename=resolved.name, headers=headers
        )
    return FileResponse(serve_path, media_type=media_type, headers=headers)


@router.get("/capture/state")
def get_capture_state(
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    return {
        "capture_state": dict(runtime.capture_state),
        "settings": dict(runtime.config.screenshot),
        "recent_jobs": runtime.db.list_capture_jobs(limit=25),
    }


@router.put("/capture/settings")
def update_capture_settings(
    payload: CaptureSettingsUpdate,
    request: Request,
    session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    data = deepcopy(runtime.config.data)
    updates = payload.model_dump(exclude_none=True)
    if "wait_for_lazy_images" in updates:
        updates.setdefault("wait_for_images", updates.pop("wait_for_lazy_images"))
    for key, val in updates.items():
        data["screenshot"][key] = val
    try:
        validate_config(data)
    except ConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    runtime.config_manager.save_config_dict(data)
    runtime.reload_config()
    runtime.events.emit("config.changed", {"section": "screenshot", "by": session.username})
    runtime.db.record_web_audit(
        action="capture.settings_updated",
        username=session.username,
        ip_address=client_ip(request),
    )
    return {"saved": True, "settings": runtime.config.screenshot}


@router.post("/capture")
def start_manual_capture(
    payload: ManualCaptureRequest,
    request: Request,
    session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    """Capture a validated public GitHub repository URL. Local-only unless send_to_telegram=True."""
    try:
        canonical = validate_github_repo_url(payload.url)
    except SecurityError as exc:
        raise HTTPException(
            status_code=400, detail=f"Invalid GitHub repository URL: {exc}"
        ) from exc

    slug_parts = canonical.removeprefix("https://github.com/").split("/")
    owner, repo_name = slug_parts[0], slug_parts[1]
    full_name = f"{owner}/{repo_name}"
    existing = runtime.db.get_repository_by_name(full_name)
    gid = int(existing["github_id"]) if existing else 0

    if (
        payload.send_to_telegram
        and gid > 0
        and runtime.db.is_duplicate_handled(gid)
        and not payload.confirm_resend
    ):
        raise HTTPException(
            status_code=409,
            detail="Repository was already delivered to Telegram. Capture locally or pass confirm_resend=true.",
        )

    def _execute() -> dict[str, Any]:
        with runtime._job_lock:
            runtime.capture_state.update(
                {
                    "running": True,
                    "url": canonical,
                    "mode": payload.capture_mode,
                    "stage": "page_loading",
                    "page_height": 0,
                    "screenshots": 0,
                    "started_at": utc_now_iso(),
                    "finished_at": None,
                    "last_error": None,
                }
            )
        runtime.events.emit("capture.started", {"url": canonical, "mode": payload.capture_mode})
        fm = _folder_manager(runtime)
        rf = fm.resolve_folder(owner, repo_name, gid or None, create=True)
        fm.write_github_link(rf, canonical)
        cap_mgr = runtime.make_capture_manager()
        try:

            def _on_stage(stage: str) -> None:
                with runtime._job_lock:
                    runtime.capture_state["stage"] = stage
                runtime.events.emit("capture.progress", {"url": canonical, "stage": stage})

            def _on_scroll(rep: Any) -> None:
                h = int(getattr(rep, "final_height", 0) or 0)
                with runtime._job_lock:
                    runtime.capture_state["page_height"] = h
                runtime.events.emit(
                    "capture.progress",
                    {"url": canonical, "stage": "auto_scrolling", "page_height": h},
                )

            bundle = cap_mgr.capture_repository(
                canonical,
                rf.root,
                github_id=gid,
                owner=owner,
                repo_name=repo_name,
                capture_mode=payload.capture_mode,
                theme=payload.theme,
                extra_pages=payload.extra_pages,
                on_stage=_on_stage,
                on_scroll_progress=_on_scroll,
            )
            pkg_dict = None
            if bundle.success and bool(runtime.config.packaging.get("enabled", True)):
                _on_stage("zip_packaging")
                pkg = ZipBuilder(runtime.config, db=runtime.db).build_package(
                    rf,
                    github_id=gid,
                    full_name=full_name,
                    canonical_url=canonical,
                )
                pkg_dict = pkg.to_dict()
                if pkg.success:
                    runtime.events.emit(
                        "package.created", {"full_name": full_name, "path": str(pkg.primary_path)}
                    )
            delivery_queued = False
            if bundle.success and payload.send_to_telegram and gid > 0:
                if payload.confirm_resend:
                    runtime.db.reset_delivery_components_for_resend(gid)
                runtime.db.enqueue_task(gid, "delivery", reset_if_exists=True)
                delivery_queued = True
                runtime.events.emit("queue.updated", {"action": "manual_deliver", "github_id": gid})
            out = {
                "success": bool(bundle.success),
                "url": canonical,
                "folder_name": rf.folder_name,
                "screenshot_count": bundle.screenshot_count()
                if hasattr(bundle, "screenshot_count")
                else 0,
                "error": getattr(bundle, "error", None),
                "package": pkg_dict,
                "delivery_queued": delivery_queued,
                "local_only": not payload.send_to_telegram,
            }
            with runtime._job_lock:
                runtime.capture_state.update(
                    {
                        "running": False,
                        "stage": "completed" if bundle.success else "failed",
                        "screenshots": out["screenshot_count"],
                        "finished_at": utc_now_iso(),
                        "last_error": out["error"],
                        "last_result": out,
                    }
                )
            runtime.events.emit("capture.completed" if bundle.success else "capture.failed", out)
            return out
        except Exception:
            logger.exception("Manual capture failed for %s", canonical)
            msg = "Manual capture failed. Check logs for details."
            with runtime._job_lock:
                runtime.capture_state.update(
                    {
                        "running": False,
                        "stage": "failed",
                        "finished_at": utc_now_iso(),
                        "last_error": msg,
                    }
                )
            runtime.events.emit("capture.failed", {"url": canonical, "error": msg})
            return {"success": False, "url": canonical, "error": msg}
        finally:
            if hasattr(cap_mgr, "close"):
                cap_mgr.close()

    with runtime._job_lock:
        if runtime.capture_state["running"]:
            raise HTTPException(
                status_code=409, detail="Another manual capture is already running."
            )

    runtime.db.record_web_audit(
        action="capture.manual",
        username=session.username,
        target=canonical,
        ip_address=client_ip(request),
        detail=f"mode={payload.capture_mode} send={payload.send_to_telegram}",
    )
    if payload.sync:
        return _execute()
    runtime._executor.submit(_execute)
    return {"started": True, "url": canonical, "local_only": not payload.send_to_telegram}
