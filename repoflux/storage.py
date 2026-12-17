"""Per-repository folder management, storage monitoring, cleanup, and ZIP export."""

from __future__ import annotations

import gzip
import os
import shutil
import time
import zipfile
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

from repoflux.config import RepoFluxConfig
from repoflux.database import Database
from repoflux.security import (
    ensure_private_dir,
    safe_join,
    sanitize_filename,
    validate_github_repo_url,
    write_private_file,
)
from repoflux.utils import to_iso, utc_now


@dataclass(frozen=True)
class RepoFolder:
    """Filesystem paths for a single selected repository."""

    folder: Path
    screenshot_path: Path
    link_file: Path


@dataclass(frozen=True)
class CleanupResult:
    """Summary returned by storage cleanup operations."""

    dry_run: bool
    screenshots_removed: int
    bytes_freed: int
    temp_items_removed: int
    temp_bytes_freed: int
    skipped_unsent: int


def directory_size(path: Path) -> tuple[int, int]:
    """Return ``(total_bytes, file_count)`` recursively under *path*."""
    if not path.exists():
        return 0, 0
    total = 0
    count = 0
    for item in path.rglob("*"):
        if item.is_file() and not item.is_symlink():
            try:
                total += item.stat().st_size
                count += 1
            except OSError:
                continue
    return total, count


class StorageManager:
    """Manages isolated repository directories, disk checks, retention, and export."""

    def __init__(self, config: RepoFluxConfig, db: Database | None = None) -> None:
        self.config = config
        self.db = db

    @property
    def repositories_dir(self) -> Path:
        return self.config.paths.repositories_dir

    def build_folder_name(self, owner: str, repo_name: str, github_id: int) -> str:
        """Build a sanitized folder name: ``owner_repository_123456``."""
        safe_owner = sanitize_filename(owner, max_len=40, fallback="owner")
        safe_repo = sanitize_filename(repo_name, max_len=80, fallback="repo")
        return f"{safe_owner}_{safe_repo}_{int(github_id)}"

    def get_repo_folder(
        self, owner: str, repo_name: str, github_id: int, *, create: bool = True
    ) -> RepoFolder:
        folder_name = self.build_folder_name(owner, repo_name, github_id)
        folder = safe_join(self.repositories_dir, folder_name)
        if create:
            ensure_private_dir(self.repositories_dir, mode=0o700)
            ensure_private_dir(folder, mode=0o700)
        return RepoFolder(
            folder=folder,
            screenshot_path=safe_join(folder, "screenshot.png"),
            link_file=safe_join(folder, "github_link.txt"),
        )

    def write_github_link(self, folder: RepoFolder, url: str) -> Path:
        """Validate and atomically save ``github_link.txt`` with only the canonical URL."""
        canonical = validate_github_repo_url(url)
        ensure_private_dir(folder.folder, mode=0o700)
        return write_private_file(folder.link_file, f"{canonical}\n", mode=0o600)

    def has_sufficient_disk_space(self, min_free_mb: int | None = None) -> tuple[bool, int]:
        """Return ``(ok, free_bytes)`` for the filesystem holding ``repositories_dir``."""
        threshold_mb = (
            int(min_free_mb)
            if min_free_mb is not None
            else int(self.config.storage.get("min_free_disk_mb", 150))
        )
        probe = self.repositories_dir
        while not probe.exists() and probe.parent != probe:
            probe = probe.parent
        usage = shutil.disk_usage(probe)
        return usage.free >= threshold_mb * 1024 * 1024, int(usage.free)

    def get_usage(self) -> dict[str, Any]:
        """Collect storage metrics across all RepoFlux runtime directories."""
        from repoflux.packaging.folder_manager import FolderManager

        paths = self.config.paths
        repo_bytes, repo_files = directory_size(paths.repositories_dir)
        pkg_dir = getattr(paths, "packages_dir", paths.home / "packages")
        pkg_bytes, pkg_files = directory_size(pkg_dir)
        pkg_zips = (
            sum(1 for p in pkg_dir.iterdir() if p.is_file() and p.suffix.lower() == ".zip")
            if pkg_dir.is_dir()
            else 0
        )
        data_bytes, _ = directory_size(paths.data_dir)
        log_bytes, _ = directory_size(paths.logs_dir)
        backup_bytes, backup_files = directory_size(paths.backups_dir)
        tmp_bytes, tmp_files = directory_size(paths.tmp_dir)
        fm = FolderManager(
            paths.repositories_dir,
            date_wise=bool(self.config.storage.get("date_wise_folders", True)),
        )
        folders = fm.list_folders()
        folder_count = len(folders)
        screenshot_count = 0
        full_screenshot_count = 0
        vertical_screenshot_count = 0
        for rf in folders:
            if (rf.root / "screenshot.png").is_file():
                screenshot_count += 1
            if rf.full_screenshot_file.is_file():
                full_screenshot_count += 1
                screenshot_count += 1
            v_cnt = len(rf.list_vertical_screenshots())
            vertical_screenshot_count += v_cnt
            screenshot_count += v_cnt
        _, free_bytes = self.has_sufficient_disk_space(min_free_mb=0)
        probe = paths.home if paths.home.exists() else Path.home()
        disk = shutil.disk_usage(probe)
        total_bytes = repo_bytes + pkg_bytes + data_bytes + log_bytes + backup_bytes + tmp_bytes
        return {
            "repositories_dir": str(paths.repositories_dir),
            "packages_dir": str(pkg_dir),
            "repository_folders": folder_count,
            "screenshots_on_disk": screenshot_count,
            "full_screenshots_on_disk": full_screenshot_count,
            "vertical_screenshots_on_disk": vertical_screenshot_count,
            "repositories_bytes": repo_bytes,
            "repositories_files": repo_files,
            "packages_bytes": pkg_bytes,
            "packages_files": pkg_files,
            "packages_zip_count": pkg_zips,
            "database_bytes": data_bytes,
            "logs_bytes": log_bytes,
            "backups_bytes": backup_bytes,
            "backups_count": backup_files,
            "tmp_bytes": tmp_bytes,
            "tmp_files": tmp_files,
            "total_bytes": total_bytes,
            "disk_total_bytes": int(disk.total),
            "disk_used_bytes": int(disk.used),
            "disk_free_bytes": free_bytes,
        }

    def cleanup_temp_files(
        self, *, max_age_hours: int | None = None, dry_run: bool = False
    ) -> tuple[int, int]:
        """Remove stale temporary scratch files and directories from ``tmp/``."""
        hours = (
            int(max_age_hours)
            if max_age_hours is not None
            else int(self.config.storage.get("temp_max_age_hours", 24))
        )
        tmp_dir = self.config.paths.tmp_dir
        if not tmp_dir.is_dir():
            return 0, 0
        cutoff_ts = time.time() - max(0, hours) * 3600
        removed = 0
        freed = 0
        for entry in list(tmp_dir.iterdir()):
            try:
                mtime = entry.stat().st_mtime
            except OSError:
                continue
            if mtime > cutoff_ts:
                continue
            if entry.is_dir() and not entry.is_symlink():
                size, _ = directory_size(entry)
                if not dry_run:
                    shutil.rmtree(entry, ignore_errors=True)
            else:
                try:
                    size = entry.stat().st_size
                except OSError:
                    size = 0
                if not dry_run:
                    try:
                        entry.unlink()
                    except OSError:
                        continue
            removed += 1
            freed += size
        return removed, freed

    def cleanup_old_screenshots(
        self,
        *,
        retention_days: int | None = None,
        dry_run: bool = False,
        include_temp: bool = True,
        include_favorites: bool = False,
    ) -> CleanupResult:
        """Delete ONLY delivered screenshots older than ``retention_days``.

        Never removes unsent, pending, failed, or uncertain screenshots.
        Protects user favorites unless ``include_favorites=True`` is explicitly passed.
        Never deletes duplicate-prevention records from SQLite.
        """
        tmp_removed, tmp_freed = (0, 0)
        if include_temp:
            tmp_removed, tmp_freed = self.cleanup_temp_files(dry_run=dry_run)

        if self.db is None:
            return CleanupResult(dry_run, 0, 0, tmp_removed, tmp_freed, 0)

        days = (
            int(retention_days)
            if retention_days is not None
            else int(self.config.storage.get("retention_days", 30))
        )
        cutoff = to_iso(utc_now() - timedelta(days=max(0, days))) or ""
        candidates = self.db.get_delivered_screenshots_before(cutoff)
        removed = 0
        freed = 0
        skipped_unsent = 0
        base = self.repositories_dir.resolve()

        def _try_remove(row: dict[str, Any]) -> bool:
            nonlocal removed, freed, skipped_unsent
            gid = int(row["github_id"])
            shot_str = row.get("screenshot_path")
            if not shot_str:
                return False
            shot_path = Path(shot_str).resolve()
            try:
                shot_path.relative_to(base)
            except ValueError:
                skipped_unsent += 1
                return False
            fresh = self.db.get_repository(gid) if self.db else None
            if not fresh or fresh.get("delivery_status") != "delivered":
                skipped_unsent += 1
                return False
            if (
                not include_favorites
                and self.db is not None
                and hasattr(self.db, "is_favorite")
                and self.db.is_favorite(gid)
            ):
                skipped_unsent += 1
                return False
            size = 0
            if shot_path.is_file():
                try:
                    size = shot_path.stat().st_size
                except OSError:
                    size = 0
                if not dry_run:
                    try:
                        shot_path.unlink()
                    except OSError:
                        return False
                removed += 1
                freed += size
            if not dry_run and self.db is not None:
                self.db.mark_screenshot_cleaned(gid)
            return True

        seen_gids: set[int] = set()
        for row in candidates:
            seen_gids.add(int(row["github_id"]))
            _try_remove(row)

        # Enforce optional max_screenshot_mb cap over oldest delivered screenshots.
        max_mb = int(self.config.storage.get("max_screenshot_mb", 0) or 0)
        if max_mb > 0 and hasattr(self.db, "get_delivered_screenshots_all"):
            cap_bytes = max_mb * 1024 * 1024
            current_bytes, _ = directory_size(self.repositories_dir)
            effective_bytes = max(0, current_bytes - (freed if dry_run else 0))
            if effective_bytes > cap_bytes:
                for row in self.db.get_delivered_screenshots_all():
                    if effective_bytes <= cap_bytes:
                        break
                    gid = int(row["github_id"])
                    if gid in seen_gids:
                        continue
                    prev_freed = freed
                    if _try_remove(row):
                        effective_bytes = max(0, effective_bytes - (freed - prev_freed))

        if bool(self.config.storage.get("compress_archived_logs", True)) and not dry_run:
            self.compress_archived_logs()

        return CleanupResult(
            dry_run=dry_run,
            screenshots_removed=removed,
            bytes_freed=freed,
            temp_items_removed=tmp_removed,
            temp_bytes_freed=tmp_freed,
            skipped_unsent=skipped_unsent,
        )

    def compress_archived_logs(self) -> int:
        """Gzip-compress rotated log files (``*.log.1``, ``*.log.2``, ...) in ``logs/``."""
        logs_dir = self.config.paths.logs_dir
        if not logs_dir.is_dir():
            return 0
        compressed = 0
        for entry in sorted(logs_dir.iterdir()):
            if not entry.is_file() or entry.suffix == ".gz":
                continue
            parts = entry.name.split(".log.")
            if len(parts) == 2 and parts[1].isdigit():
                gz_path = entry.with_name(entry.name + ".gz")
                try:
                    with entry.open("rb") as src, gzip.open(gz_path, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    entry.unlink()
                    compressed += 1
                except OSError:
                    gz_path.unlink(missing_ok=True)
        return compressed

    def cleanup_logs(self, *, keep_recent: int = 2, dry_run: bool = False) -> tuple[int, int]:
        """Remove older rotated/compressed log archives while keeping the active log and newest backups."""
        logs_dir = self.config.paths.logs_dir
        if not logs_dir.is_dir():
            return 0, 0
        rotated = sorted(
            [p for p in logs_dir.iterdir() if p.is_file() and (".log." in p.name)],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        to_remove = rotated[max(0, int(keep_recent)) :]
        removed = 0
        freed = 0
        for p in to_remove:
            size = p.stat().st_size
            if not dry_run:
                try:
                    p.unlink()
                except OSError:
                    continue
            removed += 1
            freed += size
        return removed, freed

    def export_zip(
        self, output_path: Path | str, *, only_delivered: bool = False
    ) -> tuple[Path, int]:
        """Export stored repository folders into a ZIP archive."""
        dest = Path(output_path).expanduser().resolve()
        dest.parent.mkdir(parents=True, exist_ok=True)
        delivered_folders: set[str] | None = None
        if only_delivered and self.db is not None:
            with self.db.readonly() as conn:
                rows = conn.execute(
                    "SELECT folder_path FROM repositories WHERE delivery_status = 'delivered' AND folder_path IS NOT NULL"
                ).fetchall()
                delivered_folders = {str(Path(r["folder_path"]).resolve()) for r in rows}

        files_added = 0
        allowed_suffixes = {".png", ".txt"}
        with zipfile.ZipFile(dest, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            if self.repositories_dir.is_dir():
                base = self.repositories_dir.resolve()
                for root_str, dirs, files in os.walk(self.repositories_dir, followlinks=False):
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
                        if fp.suffix.lower() not in allowed_suffixes:
                            continue
                        resolved = fp.resolve()
                        try:
                            rel = resolved.relative_to(base)
                        except ValueError:
                            continue
                        if delivered_folders is not None:
                            parent_strs = {str(p) for p in resolved.parents}
                            if not (parent_strs & delivered_folders):
                                continue
                        comp = (
                            zipfile.ZIP_STORED
                            if fp.suffix.lower() == ".png"
                            else zipfile.ZIP_DEFLATED
                        )
                        zf.write(fp, arcname=f"repositories/{rel.as_posix()}", compress_type=comp)
                        files_added += 1
        return dest, files_added
