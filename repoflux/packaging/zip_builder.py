"""FluxPack high-level ZIP package builder with SHA-256 checksums, DB recording, and cleanup."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from repoflux.config import RepoFluxConfig
from repoflux.database import Database
from repoflux.packaging.archive_splitter import ArchivePart, split_directory_into_zips
from repoflux.packaging.archive_validator import ArchiveValidationResult, verify_zip_archive
from repoflux.packaging.folder_manager import RepositoryFolder
from repoflux.security import ensure_private_dir, sanitize_filename, write_private_file


@dataclass
class PackageBuildResult:
    """Outcome of packaging one repository folder into verified ZIP archive(s)."""

    success: bool
    folder: RepositoryFolder
    package_id: int | None = None
    primary_path: Path | None = None
    parts: list[ArchivePart] = field(default_factory=list)
    total_size_bytes: int = 0
    file_count: int = 0
    sha256: str | None = None
    checksum_file: Path | None = None
    warnings: list[str] = field(default_factory=list)
    error: str | None = None

    @property
    def is_split(self) -> bool:
        return len(self.parts) > 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "success": self.success,
            "folder": self.folder.folder_name,
            "package_id": self.package_id,
            "primary_path": str(self.primary_path) if self.primary_path else None,
            "part_count": len(self.parts),
            "parts": [p.to_dict() for p in self.parts],
            "total_size_bytes": self.total_size_bytes,
            "file_count": self.file_count,
            "sha256": self.sha256,
            "checksum_file": str(self.checksum_file) if self.checksum_file else None,
            "warnings": list(self.warnings),
            "error": self.error,
        }


class ZipBuilder:
    """Builds, verifies, splits, and records isolated per-repository ZIP archives."""

    def __init__(self, config: RepoFluxConfig, *, db: Database | None = None) -> None:
        self.config = config
        self.db = db
        self.packages_dir = config.paths.packages_dir
        self.tmp_dir = config.paths.tmp_dir

    def build_package(
        self,
        folder: RepositoryFolder,
        *,
        github_id: int = 0,
        full_name: str = "",
        job_id: int | None = None,
        canonical_url: str | None = None,
        max_archive_bytes: int | None = None,
        max_single_file_bytes: int | None = None,
        include_files: list[Path] | None = None,
        force_rebuild: bool = True,
    ) -> PackageBuildResult:
        """Create and verify ZIP archive(s) for *folder* without mixing unrelated repositories."""
        if not folder.root.is_dir():
            return PackageBuildResult(False, folder, error=f"Folder does not exist: {folder.root}")

        if canonical_url and not folder.github_link_file.is_file():
            write_private_file(folder.github_link_file, canonical_url.strip() + "\n", mode=0o600)

        pkg_cfg = self.config.packaging
        tg_cfg = self.config.telegram
        cfg_pkg_mb = int(pkg_cfg.get("max_archive_mb", 48))
        cfg_tg_mb = int(tg_cfg.get("max_upload_mb", 48))
        eff_max_archive = (
            int(max_archive_bytes)
            if max_archive_bytes is not None
            else min(cfg_pkg_mb, cfg_tg_mb) * 1024 * 1024
        )
        eff_max_single = (
            int(max_single_file_bytes)
            if max_single_file_bytes is not None
            else int(pkg_cfg.get("max_single_file_mb", cfg_pkg_mb)) * 1024 * 1024
        )
        base_name = sanitize_filename(folder.folder_name, max_len=150, fallback="package")

        # Reuse an existing verified package when not rebuilding.
        if not force_rebuild and self.db is not None and int(github_id) > 0:
            existing = self.db.get_latest_package(int(github_id))
            if existing and existing.get("verified") and existing.get("parts"):
                all_ok = True
                reused_parts: list[ArchivePart] = []
                total_p = len(existing["parts"])
                for p in existing["parts"]:
                    pp = Path(str(p.get("file_path") or p.get("part_path") or ""))
                    chk = verify_zip_archive(
                        pp,
                        expected_top_folder=folder.folder_name,
                        expected_sha256=p.get("sha256"),
                    )
                    if not chk.valid or not chk.sha256:
                        all_ok = False
                        break
                    reused_parts.append(
                        ArchivePart(
                            part_number=int(p["part_number"]),
                            total_parts=total_p,
                            path=pp,
                            size_bytes=chk.size_bytes,
                            sha256=chk.sha256,
                            file_count=chk.file_count,
                            members=chk.members,
                        )
                    )
                if all_ok and reused_parts:
                    return PackageBuildResult(
                        success=True,
                        folder=folder,
                        package_id=int(existing["id"]),
                        primary_path=reused_parts[0].path,
                        parts=reused_parts,
                        total_size_bytes=sum(p.size_bytes for p in reused_parts),
                        file_count=sum(p.file_count for p in reused_parts),
                        sha256=existing.get("sha256") or reused_parts[0].sha256,
                        warnings=["Reused existing verified package."],
                    )

        if self.db is not None and int(github_id) > 0:
            self.db.set_pipeline_stage(int(github_id), "zip_packaging")

        ensure_private_dir(self.packages_dir, mode=0o700)
        deliverables = (
            include_files if include_files is not None else folder.list_deliverable_files()
        )
        split_res = split_directory_into_zips(
            folder.root,
            self.packages_dir,
            base_name=base_name,
            top_folder=folder.folder_name,
            max_archive_bytes=eff_max_archive,
            max_single_file_bytes=eff_max_single,
            oversized_strategy=str(
                pkg_cfg.get("oversized_single_file_strategy", "lossless_then_fail")
            ),
            compression_level=int(pkg_cfg.get("compression_level", 6)),
            store_png_uncompressed=bool(pkg_cfg.get("store_png_uncompressed", True)),
            split_enabled=bool(pkg_cfg.get("split_oversized", True)),
            include_files=deliverables,
            tmp_dir=self.tmp_dir,
        )
        if not split_res.success or not split_res.parts:
            return PackageBuildResult(
                False,
                folder,
                warnings=split_res.warnings,
                error=split_res.error or "Packaging failed.",
            )

        # Write a SHA-256 checksum sidecar for operators/verification.
        checksum_path = self.packages_dir / f"{base_name}.sha256"
        lines = [f"{p.sha256}  {p.path.name}" for p in split_res.parts]
        write_private_file(checksum_path, "\n".join(lines) + "\n", mode=0o600)

        primary = split_res.parts[0]
        pkg_id: int | None = None
        if self.db is not None and int(github_id) > 0:
            pkg_id = self.db.record_repository_package(
                github_id=int(github_id),
                full_name=full_name or folder.folder_name,
                folder_path=str(folder.root),
                package_path=str(primary.path),
                total_size_bytes=split_res.total_size_bytes,
                file_count=split_res.total_file_count,
                part_count=len(split_res.parts),
                sha256=primary.sha256,
                verified=True,
                status="ready",
                job_id=job_id,
                fmt="zip",
                parts=[
                    {
                        "part_number": p.part_number,
                        "total_parts": len(split_res.parts),
                        "file_path": str(p.path),
                        "size_bytes": p.size_bytes,
                        "sha256": p.sha256,
                        "file_count": p.file_count,
                        "status": "ready",
                    }
                    for p in split_res.parts
                ],
            )
            self.db.set_pipeline_stage(
                int(github_id),
                "link_delivery_pending",
                package_path=str(primary.path),
            )

        return PackageBuildResult(
            success=True,
            folder=folder,
            package_id=pkg_id,
            primary_path=primary.path,
            parts=split_res.parts,
            total_size_bytes=split_res.total_size_bytes,
            file_count=split_res.total_file_count,
            sha256=primary.sha256,
            checksum_file=checksum_path,
            warnings=split_res.warnings,
        )

    def verify_package_file(
        self, archive_path: Path | str, *, expected_sha256: str | None = None
    ) -> ArchiveValidationResult:
        """Verify a single ZIP archive on disk."""
        return verify_zip_archive(archive_path, expected_sha256=expected_sha256)

    def cleanup_incomplete_temp_archives(self) -> int:
        """Delete orphaned ``.*.tmp.*`` files left behind by crashed packaging runs."""
        removed = 0
        for base in (self.packages_dir, self.tmp_dir):
            if not base.is_dir():
                continue
            for p in base.iterdir():
                if p.is_file() and (".zip.tmp." in p.name or p.name.endswith(".zip.part")):
                    p.unlink(missing_ok=True)
                    removed += 1
        return removed
