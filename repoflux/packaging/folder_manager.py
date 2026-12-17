"""Structured date-wise per-repository folder management (with v1.1.0 flat-folder lookup)."""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from repoflux.security import (
    SecurityError,
    ensure_private_dir,
    safe_join,
    sanitize_filename,
    write_private_file,
)
from repoflux.utils import utc_now

_DATE_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def build_repo_folder_name(owner: str, repo_name: str, github_id: int | None = None) -> str:
    """Build a collision-safe, filesystem-safe directory identifier ``<owner>_<repo>_<id>``."""
    safe_owner = sanitize_filename(owner or "repo", max_len=60, fallback="owner")
    safe_repo = sanitize_filename(repo_name or "project", max_len=80, fallback="repo")
    if github_id is not None and int(github_id) > 0:
        return f"{safe_owner}_{safe_repo}_{int(github_id)}"
    return f"{safe_owner}_{safe_repo}"


@dataclass(frozen=True)
class RepositoryFolder:
    """Paths inside one isolated repository directory."""

    root: Path
    folder_name: str
    date_str: str | None
    github_link_file: Path
    full_screenshot_file: Path
    screenshots_dir: Path
    pages_dir: Path

    def list_vertical_screenshots(self) -> list[Path]:
        if not self.screenshots_dir.is_dir():
            return []
        return sorted(
            p
            for p in self.screenshots_dir.iterdir()
            if p.is_file() and p.suffix.lower() == ".png" and not p.name.startswith(".")
        )

    def list_extra_pages(self) -> list[Path]:
        if not self.pages_dir.is_dir():
            return []
        return sorted(
            p
            for p in self.pages_dir.iterdir()
            if p.is_file() and p.suffix.lower() == ".png" and not p.name.startswith(".")
        )

    def list_deliverable_files(self) -> list[Path]:
        """Return strictly the repository-owned deliverable files (never secrets/DBs/logs)."""
        files: list[Path] = []
        if self.github_link_file.is_file():
            files.append(self.github_link_file)
        if self.full_screenshot_file.is_file():
            files.append(self.full_screenshot_file)
        files.extend(self.list_vertical_screenshots())
        files.extend(self.list_extra_pages())
        return files

    def total_bytes(self) -> int:
        return sum(p.stat().st_size for p in self.list_deliverable_files() if p.is_file())

    def to_dict(self) -> dict[str, Any]:
        return {
            "root": str(self.root),
            "folder_name": self.folder_name,
            "date": self.date_str,
            "has_link": self.github_link_file.is_file(),
            "has_full_screenshot": self.full_screenshot_file.is_file(),
            "screenshot_count": len(self.list_vertical_screenshots()),
            "extra_page_count": len(self.list_extra_pages()),
            "total_bytes": self.total_bytes(),
        }


class FolderManager:
    """Creates, locates, validates, and cleans isolated per-repository folders."""

    def __init__(
        self,
        repositories_dir: Path | str,
        *,
        date_wise: bool = True,
    ) -> None:
        self.repositories_dir = Path(repositories_dir)
        self.date_wise = bool(date_wise)

    def _wrap(self, root: Path, date_str: str | None) -> RepositoryFolder:
        return RepositoryFolder(
            root=root,
            folder_name=root.name,
            date_str=date_str,
            github_link_file=root / "github_link.txt",
            full_screenshot_file=root / "full_repository.png",
            screenshots_dir=root / "screenshots",
            pages_dir=root / "pages",
        )

    def find_existing_folder(
        self, owner: str, repo_name: str, github_id: int | None = None
    ) -> RepositoryFolder | None:
        """Locate an existing repository folder (checks date-wise folders first, then flat v1.1.0)."""
        if not self.repositories_dir.is_dir():
            return None
        target = build_repo_folder_name(owner, repo_name, github_id)
        # Search date-wise folders newest-first.
        date_dirs = sorted(
            (
                p
                for p in self.repositories_dir.iterdir()
                if p.is_dir() and _DATE_DIR_RE.match(p.name)
            ),
            reverse=True,
        )
        for d in date_dirs:
            cand = d / target
            if cand.is_dir():
                return self._wrap(cand, d.name)
            if github_id is not None and int(github_id) > 0:
                suffix = f"_{int(github_id)}"
                for child in d.iterdir():
                    if child.is_dir() and child.name.endswith(suffix):
                        return self._wrap(child, d.name)
        # Legacy flat layout compatibility (v1.0.0 / v1.1.0).
        flat = self.repositories_dir / target
        if flat.is_dir():
            return self._wrap(flat, None)
        if github_id is not None and int(github_id) > 0:
            suffix = f"_{int(github_id)}"
            for child in self.repositories_dir.iterdir():
                if (
                    child.is_dir()
                    and not _DATE_DIR_RE.match(child.name)
                    and child.name.endswith(suffix)
                ):
                    return self._wrap(child, None)
        return None

    def resolve_folder(
        self,
        owner: str,
        repo_name: str,
        github_id: int | None = None,
        *,
        when: datetime | None = None,
        reuse_existing: bool = True,
        create: bool = False,
    ) -> RepositoryFolder:
        """Return the ``RepositoryFolder`` path for a repository without mixing unrelated repos."""
        if reuse_existing:
            existing = self.find_existing_folder(owner, repo_name, github_id)
            if existing is not None:
                if create:
                    ensure_private_dir(existing.root, mode=0o700)
                    ensure_private_dir(existing.screenshots_dir, mode=0o700)
                return existing

        folder_name = build_repo_folder_name(owner, repo_name, github_id)
        ensure_private_dir(self.repositories_dir, mode=0o700) if create else None
        date_str: str | None = None
        if self.date_wise:
            date_str = (when or utc_now()).strftime("%Y-%m-%d")
            root = safe_join(self.repositories_dir, date_str, folder_name)
        else:
            root = safe_join(self.repositories_dir, folder_name)

        if create:
            ensure_private_dir(root, mode=0o700)
            ensure_private_dir(root / "screenshots", mode=0o700)
        return self._wrap(root, date_str)

    def write_github_link(self, folder: RepositoryFolder, canonical_url: str) -> Path:
        """Write ``github_link.txt`` containing only the canonical GitHub URL."""
        ensure_private_dir(folder.root, mode=0o700)
        clean = str(canonical_url).strip() + "\n"
        write_private_file(folder.github_link_file, clean, mode=0o600)
        return folder.github_link_file

    def from_path(self, path: Path | str) -> RepositoryFolder:
        """Wrap an existing folder path after checking it lies inside ``repositories_dir``."""
        resolved = Path(path).resolve()
        base = self.repositories_dir.resolve()
        if resolved == base or base not in resolved.parents:
            raise SecurityError(f"Repository folder escapes repositories root: {path}")
        parent_name = resolved.parent.name
        date_str = parent_name if _DATE_DIR_RE.match(parent_name) else None
        return self._wrap(resolved, date_str)

    def list_folders(self) -> list[RepositoryFolder]:
        """List all repository folders (both date-wise and legacy flat)."""
        if not self.repositories_dir.is_dir():
            return []
        found: list[RepositoryFolder] = []
        for entry in sorted(self.repositories_dir.iterdir(), reverse=True):
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            if _DATE_DIR_RE.match(entry.name):
                for child in sorted(entry.iterdir()):
                    if child.is_dir() and not child.name.startswith("."):
                        found.append(self._wrap(child, entry.name))
            else:
                found.append(self._wrap(entry, None))
        return found

    def remove_folder(self, folder: RepositoryFolder) -> bool:
        """Delete an isolated repository folder and prune an empty parent date directory."""
        resolved = folder.root.resolve()
        base = self.repositories_dir.resolve()
        if base not in resolved.parents or not resolved.exists():
            return False
        shutil.rmtree(resolved, ignore_errors=False)
        if folder.date_str and resolved.parent != base and _DATE_DIR_RE.match(resolved.parent.name):
            try:
                if not any(resolved.parent.iterdir()):
                    resolved.parent.rmdir()
            except OSError:
                pass
        return True
