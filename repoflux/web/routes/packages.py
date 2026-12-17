"""Repository folder & FluxPack ZIP package manager: ``/api/v1/packages/*``."""

from __future__ import annotations

from datetime import datetime, timezone
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse

from repoflux.packaging.archive_validator import verify_zip_archive
from repoflux.packaging.folder_manager import FolderManager
from repoflux.packaging.zip_builder import ZipBuilder
from repoflux.security import compute_sha256
from repoflux.web.auth import AuthenticatedSession
from repoflux.web.dependencies import client_ip, get_runtime, require_auth, require_csrf
from repoflux.web.state import ALLOWED_REPO_FILE_SUFFIXES, WebRuntime

router = APIRouter(prefix="/api/v1/packages", tags=["packages"])


def _fm(runtime: WebRuntime) -> FolderManager:
    return FolderManager(
        runtime.config.paths.repositories_dir,
        date_wise=bool(runtime.config.storage.get("date_wise_folders", True)),
    )


@router.get("")
def list_packages(
    q: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    pkg_dir = runtime.config.paths.packages_dir
    needle = q.strip().lower() if q and q.strip() else None
    disk_files = []
    if pkg_dir.is_dir():
        for zp in sorted(pkg_dir.glob("*.zip"), key=lambda p: p.stat().st_mtime, reverse=True):
            if zp.is_symlink() or not zp.is_file() or zp.name.startswith("."):
                continue
            if needle and needle not in zp.name.lower():
                continue
            st = zp.stat()
            disk_files.append(
                {
                    "filename": zp.name,
                    "size_bytes": st.st_size,
                    "modified_at": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc)
                    .isoformat()
                    .replace("+00:00", "Z"),
                    "download_url": f"/api/v1/packages/download/{quote(zp.name, safe='')}",
                }
            )
    db_rows = runtime.db.list_packages(limit=limit)
    if needle:
        db_rows = [
            r
            for r in db_rows
            if needle in str(r.get("full_name", "")).lower()
            or needle in str(r.get("package_path", "")).lower()
        ]
    return {"files": disk_files[:limit], "records": db_rows}


@router.get("/folders")
def list_folders(
    q: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    needle = q.strip().lower() if q and q.strip() else None
    base = runtime.config.paths.repositories_dir.resolve()
    items = []
    for rf in _fm(runtime).list_folders():
        if needle and needle not in rf.folder_name.lower():
            continue
        try:
            rel_dir = rf.root.resolve().relative_to(base).as_posix()
        except ValueError:
            continue
        items.append(
            {
                "folder_name": rf.folder_name,
                "relative_dir": rel_dir,
                "date_bucket": rf.root.parent.name if rf.root.parent != base else "legacy",
                "screenshot_count": len(rf.list_vertical_screenshots()),
                "has_full_page": rf.full_screenshot_file.is_file(),
                "has_link": rf.github_link_file.is_file(),
                "total_bytes": rf.total_bytes(),
                "modified_at": datetime.fromtimestamp(rf.root.stat().st_mtime, tz=timezone.utc)
                .isoformat()
                .replace("+00:00", "Z"),
            }
        )
    items.sort(key=lambda x: x["modified_at"], reverse=True)
    return {"items": items[:limit], "total": len(items)}


@router.get("/folders/{folder_name}")
def inspect_folder(
    folder_name: str,
    include_checksums: bool = Query(default=False),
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
    rf = next((c for c in _fm(runtime).list_folders() if c.folder_name == folder_name), None)
    if rf is None:
        raise HTTPException(status_code=404, detail="Repository folder not found.")
    base = runtime.config.paths.repositories_dir.resolve()
    files = []
    for fp in sorted(rf.root.rglob("*")):
        if fp.is_symlink() or not fp.is_file():
            continue
        if any(part.startswith(".") for part in fp.relative_to(rf.root).parts):
            continue
        if fp.suffix.lower() not in ALLOWED_REPO_FILE_SUFFIXES:
            continue
        rel = fp.resolve().relative_to(base).as_posix()
        inner_rel = fp.resolve().relative_to(rf.root.resolve()).as_posix()
        st = fp.stat()
        files.append(
            {
                "name": inner_rel,
                "relative_path": rel,
                "size_bytes": st.st_size,
                "sha256": compute_sha256(fp) if include_checksums else None,
                "download_url": f"/api/v1/packages/file?path={quote(rel, safe='')}",
            }
        )
    return {
        "folder_name": rf.folder_name,
        "total_bytes": sum(f["size_bytes"] for f in files),
        "file_count": len(files),
        "files": files,
    }


@router.get("/file")
def download_repo_file(
    path: str = Query(..., min_length=1, max_length=500),
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> FileResponse:
    resolved = runtime.resolve_repo_file(path)
    if resolved is None:
        raise HTTPException(status_code=404, detail="File not found or not permitted.")
    media = "image/png" if resolved.suffix.lower() == ".png" else "text/plain; charset=utf-8"
    return FileResponse(resolved, media_type=media, filename=resolved.name)


@router.get("/download/{filename}")
def download_package(
    filename: str,
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> FileResponse:
    resolved = runtime.resolve_package_file(filename)
    if resolved is None:
        raise HTTPException(status_code=404, detail="Package not found.")
    return FileResponse(resolved, media_type="application/zip", filename=resolved.name)


@router.post("/verify/{filename}")
def verify_package(
    filename: str,
    _session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    resolved = runtime.resolve_package_file(filename)
    if resolved is None:
        raise HTTPException(status_code=404, detail="Package not found.")
    res = verify_zip_archive(resolved).to_dict()
    res["sha256"] = compute_sha256(resolved)
    return res


@router.post("/rebuild/{folder_name}")
def rebuild_package(
    folder_name: str,
    request: Request,
    session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    if (
        "/" in folder_name
        or "\\" in folder_name
        or ".." in folder_name
        or folder_name.startswith(".")
    ):
        raise HTTPException(status_code=400, detail="Invalid folder name.")
    rf = next((c for c in _fm(runtime).list_folders() if c.folder_name == folder_name), None)
    if rf is None:
        raise HTTPException(status_code=404, detail="Repository folder not found.")
    gid = 0
    tail = rf.folder_name.rsplit("_", 1)[-1]
    if tail.isdigit():
        gid = int(tail)
    res = ZipBuilder(runtime.config, db=runtime.db).build_package(
        rf, github_id=gid, full_name=rf.folder_name, force_rebuild=True
    )
    if not res.success:
        raise HTTPException(status_code=400, detail=res.error or "Failed to rebuild package.")
    runtime.events.emit("package.created", {"folder": rf.folder_name, "rebuilt": True})
    runtime.db.record_web_audit(
        action="package.rebuilt",
        username=session.username,
        target=rf.folder_name,
        ip_address=client_ip(request),
    )
    return res.to_dict()
