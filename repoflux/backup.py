"""Verified database and configuration backup and restoration."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from repoflux import get_version
from repoflux.config import ConfigManager, RepoFluxConfig
from repoflux.database import Database
from repoflux.security import (
    compute_sha256,
    decrypt_bytes,
    encrypt_bytes,
    ensure_private_dir,
    has_authenticated_encryption,
    safe_extract_tar,
    verify_sha256,
    write_private_file,
)
from repoflux.utils import utc_now, utc_now_iso


class BackupError(RuntimeError):
    """Raised when backup creation, verification, or restoration fails."""


@dataclass(frozen=True)
class BackupResult:
    """Metadata describing a created backup archive."""

    archive_path: Path
    size_bytes: int
    files_included: int
    includes_secrets: bool
    includes_screenshots: bool
    sha256: str


def create_backup(
    config: RepoFluxConfig,
    db: Database,
    *,
    output_path: Path | str | None = None,
    include_screenshots: bool = False,
    include_secrets: bool = False,
    database_only: bool = False,
    passphrase: str | None = None,
    prefix: str = "repoflux-backup",
) -> BackupResult:
    """Create a consistent, checksummed ``.tar.gz`` backup with ``0o600`` permissions.

    Credentials are excluded by default. When ``include_secrets=True``, ``config/.env``
    is encrypted using AES-256-GCM + Scrypt (``RFENC1`` envelope via ``cryptography``)
    and never stored in plaintext.
    """
    ensure_private_dir(config.paths.backups_dir, mode=0o700)
    ensure_private_dir(config.paths.tmp_dir, mode=0o700)

    if include_secrets and config.paths.env_file.is_file():
        if not has_authenticated_encryption():
            raise BackupError(
                "Including secrets requires the optional 'cryptography' library "
                "(install `pip install 'repoflux[security]'` or `pkg install python-cryptography`). "
                "RepoFlux refuses to embed plaintext credentials in backups."
            )
        if not passphrase or len(passphrase) < 8:
            raise BackupError(
                "Including secrets requires an encryption passphrase of at least 8 characters."
            )

    stamp = utc_now().strftime("%Y%m%dT%H%M%SZ")
    dest = (
        Path(output_path).expanduser().resolve()
        if output_path
        else config.paths.backups_dir / f"{prefix}-{stamp}.tar.gz"
    )
    dest.parent.mkdir(parents=True, exist_ok=True)

    stage = Path(tempfile.mkdtemp(prefix="repoflux-backup-", dir=str(config.paths.tmp_dir)))
    try:
        checksums: dict[str, str] = {}
        staged_files: list[tuple[Path, str]] = []

        # Consistent online SQLite snapshot.
        db_snapshot = stage / "repoflux.db"
        if config.paths.db_file.is_file():
            db.backup_to(db_snapshot)
            ok, detail = _check_sqlite_file(db_snapshot)
            if not ok:
                raise BackupError(f"Database integrity check failed before backup: {detail}")
            checksums["data/repoflux.db"] = compute_sha256(db_snapshot)
            staged_files.append((db_snapshot, "data/repoflux.db"))

        if not database_only:
            for src, arc in (
                (config.paths.config_file, "config/config.yaml"),
                (config.paths.categories_file, "config/categories.yaml"),
            ):
                if src.is_file():
                    checksums[arc] = compute_sha256(src)
                    staged_files.append((src, arc))

            # Portable JSON snapshots of watchlists, favorites, and allow/blocklists.
            if config.paths.db_file.is_file() and hasattr(db, "list_watchlist"):
                lists_snap = {
                    "watchlists": db.list_watchlist(),
                    "favorites": db.list_favorites(limit=10000),
                    "blocklists": db.list_blocklist(),
                }
                lists_path = stage / "user-lists.json"
                lists_path.write_text(json.dumps(lists_snap, indent=2), encoding="utf-8")
                checksums["data/user-lists.json"] = compute_sha256(lists_path)
                staged_files.append((lists_path, "data/user-lists.json"))

        secrets_encrypted = False
        if include_secrets and not database_only and config.paths.env_file.is_file():
            enc_bytes = encrypt_bytes(config.paths.env_file.read_bytes(), str(passphrase))
            enc_path = stage / ".env.enc"
            enc_path.write_bytes(enc_bytes)
            os.chmod(enc_path, 0o600)
            checksums["config/.env.enc"] = compute_sha256(enc_path)
            staged_files.append((enc_path, "config/.env.enc"))
            secrets_encrypted = True

        if include_screenshots and not database_only and config.paths.repositories_dir.is_dir():
            repos_base = config.paths.repositories_dir.resolve()
            for root_str, dirs, files in os.walk(config.paths.repositories_dir, followlinks=False):
                dirs.sort()
                root = Path(root_str)
                if root.is_symlink() or root.name.startswith("."):
                    dirs.clear()
                    continue
                for fname in sorted(files):
                    if fname.startswith("."):
                        continue
                    fp = root / fname
                    if fp.is_symlink() or not fp.is_file():
                        continue
                    if fp.suffix.lower() not in {".png", ".txt"}:
                        continue
                    try:
                        rel = fp.resolve().relative_to(repos_base)
                    except ValueError:
                        continue
                    arc = f"repositories/{rel.as_posix()}"
                    checksums[arc] = compute_sha256(fp)
                    staged_files.append((fp, arc))

        metadata: dict[str, Any] = {
            "format_version": 2,
            "app_version": get_version(),
            "schema_version": db.schema_version() if config.paths.db_file.is_file() else 0,
            "created_at": utc_now_iso(),
            "database_only": database_only,
            "includes_secrets": secrets_encrypted,
            "secrets_encryption": "RFENC1-AES256GCM-SCRYPT" if secrets_encrypted else None,
            "includes_screenshots": include_screenshots and not database_only,
            "files": checksums,
        }
        meta_path = stage / "metadata.json"
        meta_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")

        tmp_archive = dest.parent / f".{dest.name}.{os.getpid()}.tmp"
        with tarfile.open(tmp_archive, mode="w:gz") as tf:
            tf.add(meta_path, arcname="metadata.json")
            for src, arc in staged_files:
                tf.add(src, arcname=arc)
        os.chmod(tmp_archive, 0o600)
        os.replace(tmp_archive, dest)
        digest = compute_sha256(dest)
        write_private_file(
            dest.with_suffix(dest.suffix + ".sha256"), f"{digest}  {dest.name}\n", mode=0o600
        )
        return BackupResult(
            archive_path=dest,
            size_bytes=dest.stat().st_size,
            files_included=len(staged_files),
            includes_secrets=bool(metadata["includes_secrets"]),
            includes_screenshots=include_screenshots,
            sha256=digest,
        )
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def verify_backup(archive_path: Path | str, *, work_dir: Path | None = None) -> dict[str, Any]:
    """Safely extract and verify checksums + SQLite integrity inside a backup archive."""
    archive = Path(archive_path).expanduser().resolve()
    if not archive.is_file():
        raise BackupError(f"Backup archive not found: {archive}")

    owned_tmp = work_dir is None
    extract_dir = work_dir or Path(tempfile.mkdtemp(prefix="repoflux-verify-"))
    try:
        safe_extract_tar(archive, extract_dir)
        meta_path = extract_dir / "metadata.json"
        if not meta_path.is_file():
            raise BackupError("Backup archive is missing metadata.json.")
        metadata = json.loads(meta_path.read_text(encoding="utf-8"))
        files_map = metadata.get("files")
        if not isinstance(files_map, dict):
            raise BackupError("Backup metadata.json has invalid 'files' section.")
        for rel, expected_hash in files_map.items():
            fp = (extract_dir / rel).resolve()
            fp.relative_to(extract_dir.resolve())
            if not fp.is_file():
                raise BackupError(f"Backup missing expected file: {rel}")
            if not verify_sha256(fp, str(expected_hash)):
                raise BackupError(f"Backup checksum mismatch for {rel}")
        db_file = extract_dir / "data" / "repoflux.db"
        if db_file.is_file():
            ok, detail = _check_sqlite_file(db_file)
            if not ok:
                raise BackupError(f"Backup SQLite database is corrupt: {detail}")
        return metadata
    finally:
        if owned_tmp:
            shutil.rmtree(extract_dir, ignore_errors=True)


def restore_backup(
    archive_path: Path | str,
    config: RepoFluxConfig,
    config_manager: ConfigManager,
    db: Database,
    *,
    restore_secrets: bool = False,
    passphrase: str | None = None,
    create_safety_backup: bool = True,
) -> dict[str, Any]:
    """Verify and restore a RepoFlux backup archive with automatic pre-restore snapshot."""
    ensure_private_dir(config.paths.tmp_dir, mode=0o700)
    extract_dir = Path(tempfile.mkdtemp(prefix="repoflux-restore-", dir=str(config.paths.tmp_dir)))
    safety_path: str | None = None
    try:
        metadata = verify_backup(archive_path, work_dir=extract_dir)
        if create_safety_backup and config.paths.db_file.is_file():
            safety = create_backup(
                config,
                db,
                output_path=config.paths.backups_dir
                / f"pre-restore-{utc_now().strftime('%Y%m%dT%H%M%SZ')}.tar.gz",
                include_secrets=False,
                include_screenshots=False,
            )
            safety_path = str(safety.archive_path)

        restored_db = extract_dir / "data" / "repoflux.db"
        if restored_db.is_file():
            db.close()
            for suffix in ("-wal", "-shm"):
                sidecar = Path(str(config.paths.db_file) + suffix)
                if sidecar.exists():
                    sidecar.unlink()
            tmp_db = config.paths.data_dir / f".repoflux.db.{os.getpid()}.restore"
            shutil.copyfile(restored_db, tmp_db)
            os.chmod(tmp_db, 0o600)
            os.replace(tmp_db, config.paths.db_file)

        for rel, target in (
            ("config/config.yaml", config.paths.config_file),
            ("config/categories.yaml", config.paths.categories_file),
        ):
            src = extract_dir / rel
            if src.is_file():
                write_private_file(target, src.read_bytes(), mode=0o600)

        env_enc_src = extract_dir / "config" / ".env.enc"
        env_src = extract_dir / "config" / ".env"
        secrets_restored = False
        if restore_secrets:
            if env_enc_src.is_file():
                if not passphrase:
                    raise BackupError(
                        "Backup contains encrypted credentials (config/.env.enc); "
                        "provide --passphrase to decrypt."
                    )
                try:
                    plain = decrypt_bytes(env_enc_src.read_bytes(), passphrase)
                except Exception as exc:
                    raise BackupError(f"Failed to decrypt config/.env.enc: {exc}") from exc
                write_private_file(config.paths.env_file, plain, mode=0o600)
                secrets_restored = True
            elif env_src.is_file():
                # Legacy v1.0.0 backup support when explicitly requested by the user.
                write_private_file(config.paths.env_file, env_src.read_bytes(), mode=0o600)
                secrets_restored = True

        repos_src = extract_dir / "repositories"
        if repos_src.is_dir():
            ensure_private_dir(config.paths.repositories_dir, mode=0o700)
            src_base = repos_src.resolve()
            dest_base = config.paths.repositories_dir.resolve()
            for root_str, dirs, files in os.walk(repos_src, followlinks=False):
                dirs.sort()
                root = Path(root_str)
                if root.is_symlink() or root.name.startswith("."):
                    dirs.clear()
                    continue
                for fname in sorted(files):
                    if fname.startswith("."):
                        continue
                    fp = root / fname
                    if fp.is_symlink() or not fp.is_file():
                        continue
                    if fp.suffix.lower() not in {".png", ".txt"}:
                        continue
                    try:
                        rel = fp.resolve().relative_to(src_base)
                        target = (dest_base / rel).resolve()
                        target.relative_to(dest_base)
                    except ValueError:
                        continue
                    ensure_private_dir(target.parent, mode=0o700)
                    write_private_file(target, fp.read_bytes(), mode=0o600)

        # Ensure restored data matches current app config & schema versions.
        config_manager.migrate_on_disk()
        applied = db.initialize()
        ok, detail = db.check_integrity()
        if not ok:
            raise BackupError(f"Restored database failed post-restore integrity check: {detail}")

        return {
            "restored_from": str(Path(archive_path).expanduser().resolve()),
            "backup_created_at": metadata.get("created_at"),
            "safety_backup": safety_path,
            "secrets_restored": secrets_restored,
            "migrations_applied": applied,
        }
    finally:
        shutil.rmtree(extract_dir, ignore_errors=True)


def list_backups(config: RepoFluxConfig) -> list[dict[str, Any]]:
    """List local RepoFlux backup archives with size and modification timestamp."""
    bdir = config.paths.backups_dir
    if not bdir.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for entry in sorted(bdir.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        if not entry.is_file():
            continue
        if not (entry.name.endswith(".tar.gz") or entry.name.endswith(".db")):
            continue
        st = entry.stat()
        items.append(
            {
                "name": entry.name,
                "path": str(entry),
                "size_bytes": int(st.st_size),
                "modified_ts": float(st.st_mtime),
                "has_sha256": entry.with_suffix(entry.suffix + ".sha256").is_file(),
            }
        )
    return items


def run_scheduled_backup(config: RepoFluxConfig, db: Database) -> BackupResult | None:
    """Create a periodic local backup (no secrets, no auto-upload) and prune older scheduled backups."""
    if not config.storage.get("scheduled_backup_enabled", False):
        return None
    interval_days = max(1, int(config.storage.get("scheduled_backup_interval_days", 7)))
    keep = max(1, int(config.storage.get("scheduled_backup_keep", 5)))
    last_iso = db.get_state("last_scheduled_backup_at")
    if last_iso:
        from datetime import timedelta

        from repoflux.utils import parse_iso

        last_dt = parse_iso(str(last_iso))
        if last_dt is not None and (utc_now() - last_dt) < timedelta(days=interval_days):
            return None
    result = create_backup(
        config,
        db,
        include_screenshots=False,
        include_secrets=False,
        prefix="scheduled-backup",
    )
    db.set_state("last_scheduled_backup_at", utc_now_iso())
    scheduled = sorted(
        config.paths.backups_dir.glob("scheduled-backup-*.tar.gz"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for old in scheduled[keep:]:
        old.unlink(missing_ok=True)
        old.with_suffix(old.suffix + ".sha256").unlink(missing_ok=True)
    return result


def _check_sqlite_file(path: Path) -> tuple[bool, str]:
    conn = sqlite3.connect(str(path))
    try:
        rows = conn.execute("PRAGMA integrity_check").fetchall()
        msgs = [str(r[0]) for r in rows]
        return msgs == ["ok"], "; ".join(msgs)
    except sqlite3.Error as exc:
        return False, str(exc)
    finally:
        conn.close()
