"""Backup & Recovery Center endpoints: ``/api/v1/backups/*``."""

from __future__ import annotations

import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse

from repoflux.backup import (
    BackupError,
    create_backup,
    list_backups,
    restore_backup,
    verify_backup,
)
from repoflux.security import SecurityError
from repoflux.web.auth import AuthenticatedSession
from repoflux.web.dependencies import client_ip, get_runtime, require_auth, require_csrf
from repoflux.web.schemas import BackupCreateRequest, BackupRestoreRequest
from repoflux.web.state import WebRuntime

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/backups", tags=["backups"])


@router.get("")
def get_backups(
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    raw = list_backups(runtime.config)
    items = []
    for entry in raw:
        fname = str(entry.get("name") or entry.get("filename") or "")
        if not fname and entry.get("path"):
            fname = Path(str(entry["path"])).name
        if not fname or fname.startswith("."):
            continue
        item = dict(entry)
        item["filename"] = fname
        is_archive = fname.endswith((".tar.gz", ".tgz"))
        item["is_archive"] = is_archive
        # Only verified archive files are downloadable; .db pre-migration snapshots stay local.
        item["download_url"] = (
            f"/api/v1/backups/download/{quote(fname, safe='')}" if is_archive else None
        )
        items.append(item)
    return {"items": items}


@router.post("")
def make_backup(
    payload: BackupCreateRequest,
    request: Request,
    session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    if payload.include_secrets and not (payload.passphrase and len(payload.passphrase) >= 8):
        raise HTTPException(
            status_code=400,
            detail="Credential backups require an encryption passphrase of at least 8 characters.",
        )
    try:
        res = create_backup(
            runtime.config,
            runtime.db,
            database_only=payload.database_only,
            include_screenshots=payload.include_screenshots,
            include_secrets=payload.include_secrets,
            passphrase=payload.passphrase if payload.include_secrets else None,
        )
    except (BackupError, SecurityError, RuntimeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    fname = res.archive_path.name
    runtime.events.emit("backup.created", {"filename": fname, "size_bytes": res.size_bytes})
    runtime.db.record_web_audit(
        action="backup.created",
        username=session.username,
        target=fname,
        ip_address=client_ip(request),
        detail=f"db_only={payload.database_only} shots={payload.include_screenshots} secrets={payload.include_secrets}",
    )
    return {
        "filename": fname,
        "size_bytes": res.size_bytes,
        "files_included": res.files_included,
        "includes_secrets": res.includes_secrets,
        "includes_screenshots": res.includes_screenshots,
        "sha256": res.sha256,
    }


@router.post("/verify/{filename}")
def verify_backup_endpoint(
    filename: str,
    _session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    resolved = runtime.resolve_backup_file(filename)
    if resolved is None:
        raise HTTPException(status_code=404, detail="Backup archive not found.")
    try:
        runtime.config.paths.tmp_dir.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="verify-", dir=runtime.config.paths.tmp_dir) as td:
            meta = verify_backup(resolved, work_dir=Path(td))
    except (BackupError, SecurityError) as exc:
        logger.warning("Backup verification failed for %s: %s", resolved.name, exc)
        return {
            "valid": False,
            "filename": resolved.name,
            "error": "Backup verification failed.",
        }
    return {"valid": True, "filename": resolved.name, "metadata": meta}


@router.get("/download/{filename}")
def download_backup(
    filename: str,
    allow_encrypted_secrets: bool = False,
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> FileResponse:
    resolved = runtime.resolve_backup_file(filename)
    if resolved is None:
        raise HTTPException(status_code=404, detail="Backup archive not found.")
    try:
        runtime.config.paths.tmp_dir.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="verify-", dir=runtime.config.paths.tmp_dir) as td:
            meta = verify_backup(resolved, work_dir=Path(td))
    except (BackupError, SecurityError) as exc:
        raise HTTPException(status_code=400, detail=f"Backup failed verification: {exc}") from exc
    if meta.get("includes_secrets"):
        if not meta.get("secrets_encryption"):
            raise HTTPException(
                status_code=403,
                detail="Plaintext credential backups cannot be downloaded through the web API.",
            )
        if not allow_encrypted_secrets:
            raise HTTPException(
                status_code=403,
                detail="This backup contains encrypted credentials. Pass allow_encrypted_secrets=true explicitly.",
            )
    return FileResponse(resolved, media_type="application/gzip", filename=resolved.name)


@router.post("/restore")
def restore_backup_endpoint(
    payload: BackupRestoreRequest,
    request: Request,
    session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    if not payload.confirm:
        raise HTTPException(
            status_code=400,
            detail="Administrator confirmation (confirm=true) is required before restoring a backup.",
        )
    resolved = runtime.resolve_backup_file(payload.filename)
    if resolved is None:
        raise HTTPException(status_code=404, detail="Backup archive not found.")
    try:
        res = restore_backup(
            resolved,
            runtime.config,
            runtime.config_manager,
            runtime.db,
            restore_secrets=payload.restore_secrets,
            passphrase=payload.passphrase if payload.restore_secrets else None,
            create_safety_backup=payload.create_safety_backup,
        )
    except (BackupError, SecurityError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    runtime.reload_config()
    runtime.events.emit("backup.restored", {"filename": resolved.name})
    runtime.db.record_web_audit(
        action="backup.restored",
        username=session.username,
        target=resolved.name,
        ip_address=client_ip(request),
    )
    return res
