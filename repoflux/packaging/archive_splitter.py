"""FluxPack multi-part ZIP splitting for oversized repository collections and single-file checks."""

from __future__ import annotations

import contextlib
import os
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from repoflux.capture.image_validator import lossless_optimize_png
from repoflux.packaging.archive_validator import (
    is_excluded_archive_path,
    validate_archive_member_name,
    verify_zip_archive,
)
from repoflux.security import ensure_private_dir

# Conservative per-entry ZIP header + central directory overhead margin (bytes).
_ZIP_ENTRY_OVERHEAD = 256
_ZIP_EOCD_OVERHEAD = 1024


@dataclass(frozen=True)
class ArchivePart:
    """One independently valid ZIP archive produced by FluxPack."""

    part_number: int
    total_parts: int
    path: Path
    size_bytes: int
    sha256: str
    file_count: int
    members: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "part_number": self.part_number,
            "total_parts": self.total_parts,
            "path": str(self.path),
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "file_count": self.file_count,
            "members": list(self.members),
        }


@dataclass
class SplitArchiveResult:
    """Outcome of packaging/splitting a repository folder into one or more verified ZIP parts."""

    success: bool
    parts: list[ArchivePart] = field(default_factory=list)
    total_size_bytes: int = 0
    total_file_count: int = 0
    oversized_single_files: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    error: str | None = None

    @property
    def is_split(self) -> bool:
        return len(self.parts) > 1


def _compression_for(
    file_path: Path, *, store_png_uncompressed: bool, compression_level: int
) -> tuple[int, int | None]:
    if store_png_uncompressed and file_path.suffix.lower() == ".png":
        return zipfile.ZIP_STORED, None
    if int(compression_level) <= 0:
        return zipfile.ZIP_STORED, None
    return zipfile.ZIP_DEFLATED, max(1, min(9, int(compression_level)))


def _write_single_zip_atomic(
    dest_path: Path,
    entries: list[tuple[Path, str]],
    *,
    top_folder: str,
    store_png_uncompressed: bool,
    compression_level: int,
    tmp_dir: Path | None = None,
) -> ArchivePart:
    ensure_private_dir(dest_path.parent, mode=0o700)
    staging_parent = tmp_dir if tmp_dir is not None else dest_path.parent
    ensure_private_dir(staging_parent, mode=0o700)
    tmp_path = staging_parent / f".{dest_path.name}.tmp.{os.getpid()}.{time.monotonic_ns()}"
    same_fs = False
    try:
        same_fs = staging_parent.stat().st_dev == dest_path.parent.stat().st_dev
    except OSError:
        same_fs = False
    if not same_fs:
        tmp_path = dest_path.parent / f".{dest_path.name}.tmp.{os.getpid()}.{time.monotonic_ns()}"

    expected_members: set[str] = set()
    try:
        with zipfile.ZipFile(tmp_path, "w", allowZip64=True) as zf:
            for src_path, arcname in entries:
                norm = validate_archive_member_name(arcname)
                comp, level = _compression_for(
                    src_path,
                    store_png_uncompressed=store_png_uncompressed,
                    compression_level=compression_level,
                )
                zinfo = zipfile.ZipInfo.from_file(src_path, arcname=norm)
                zinfo.compress_type = comp
                # Restrict archive entry permissions to owner-only rw.
                zinfo.external_attr = 0o600 << 16
                with open(src_path, "rb") as fh:
                    data = fh.read()
                zf.writestr(zinfo, data, compress_type=comp, compresslevel=level)
                expected_members.add(norm)
        with contextlib.suppress(OSError):
            os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, dest_path)
    finally:
        tmp_path.unlink(missing_ok=True)

    check = verify_zip_archive(
        dest_path,
        expected_top_folder=top_folder,
        expected_members=expected_members,
        require_single_top_folder=True,
    )
    if not check.valid or not check.sha256:
        dest_path.unlink(missing_ok=True)
        raise RuntimeError(
            f"Generated ZIP failed verification ({dest_path.name}): {'; '.join(check.errors)}"
        )

    return ArchivePart(
        part_number=1,
        total_parts=1,
        path=dest_path,
        size_bytes=check.size_bytes,
        sha256=check.sha256,
        file_count=check.file_count,
        members=check.members,
    )


def handle_oversized_single_file(
    file_path: Path,
    *,
    max_single_bytes: int,
    strategy: str = "lossless_then_fail",
) -> tuple[bool, str | None, dict[str, Any]]:
    """Attempt lossless PNG optimization for an oversized file without silently reducing quality.

    Supported strategies:
      - ``lossless_then_fail`` (default): try lossless PNG optimization; fail if still over limit.
      - ``fail``: immediately report oversized error without modifying or skipping the file.
      - ``skip_with_warning``: explicitly configured strategy to omit the single oversized file
        while recording a clear warning (never enabled by default).
    """
    orig = file_path.stat().st_size
    if orig <= int(max_single_bytes):
        return True, None, {"path": str(file_path), "original_bytes": orig, "final_bytes": orig}

    strat = str(strategy or "lossless_then_fail").strip().lower()
    if strat == "lossless_then_fail" and file_path.suffix.lower() == ".png":
        opt = lossless_optimize_png(file_path, compress_level=9)
        if opt.final_bytes <= int(max_single_bytes):
            return (
                True,
                f"Losslessly optimized {file_path.name} from {orig} to {opt.final_bytes} bytes.",
                {
                    "path": str(file_path),
                    "original_bytes": orig,
                    "final_bytes": opt.final_bytes,
                    "optimized": opt.optimized,
                },
            )
        return (
            False,
            (
                f"File {file_path.name} ({opt.final_bytes} bytes after lossless optimization) "
                f"exceeds max_single_file limit ({max_single_bytes} bytes). "
                "Refusing to silently lower image quality or drop content."
            ),
            {
                "path": str(file_path),
                "original_bytes": orig,
                "final_bytes": opt.final_bytes,
                "optimized": opt.optimized,
                "max_single_bytes": int(max_single_bytes),
            },
        )

    if strat == "skip_with_warning":
        return (
            False,
            f"Skipped oversized file {file_path.name} ({orig} > {max_single_bytes} bytes) per explicit strategy.",
            {"path": str(file_path), "original_bytes": orig, "skipped": True},
        )

    return (
        False,
        (
            f"File {file_path.name} ({orig} bytes) exceeds max_single_file limit "
            f"({max_single_bytes} bytes). Refusing to silently lower quality or drop content."
        ),
        {"path": str(file_path), "original_bytes": orig, "max_single_bytes": int(max_single_bytes)},
    )


def split_directory_into_zips(
    source_dir: Path | str,
    output_dir: Path | str,
    *,
    base_name: str,
    top_folder: str,
    max_archive_bytes: int = 48 * 1024 * 1024,
    max_single_file_bytes: int | None = None,
    oversized_strategy: str = "lossless_then_fail",
    compression_level: int = 6,
    store_png_uncompressed: bool = True,
    split_enabled: bool = True,
    include_files: list[Path] | None = None,
    tmp_dir: Path | None = None,
) -> SplitArchiveResult:
    """Pack files from *source_dir* into one ZIP or sequential independently valid ``_part_NNN.zip`` archives.

    Every part preserves the single ``<top_folder>/...`` root directory so extracting parts
    never mixes unrelated repositories or loses screenshot sequence numbering.
    """
    src_root = Path(source_dir).resolve()
    out_root = Path(output_dir)
    ensure_private_dir(out_root, mode=0o700)
    limit = max(16 * 1024, int(max_archive_bytes))
    single_limit = int(max_single_file_bytes) if max_single_file_bytes is not None else limit
    # Reserve minimal space for ZIP headers so a single file fits in its own valid ZIP.
    effective_single_limit = max(
        4096, min(single_limit, limit - _ZIP_EOCD_OVERHEAD - _ZIP_ENTRY_OVERHEAD)
    )

    if include_files is not None:
        candidates = [Path(p).resolve() for p in include_files if Path(p).is_file()]
    else:
        candidates = sorted(p.resolve() for p in src_root.rglob("*") if p.is_file())

    warnings: list[str] = []
    oversized_records: list[dict[str, Any]] = []
    entries: list[tuple[Path, str, int]] = []  # (path, arcname, size_bytes)

    for fp in candidates:
        if fp.is_symlink():
            warnings.append(f"Skipped symlink: {fp.name}")
            continue
        if src_root not in fp.parents:
            return SplitArchiveResult(
                False, error=f"Refusing to package file outside repository folder: {fp}"
            )
        rel = fp.relative_to(src_root).as_posix()
        if is_excluded_archive_path(rel, strict_deliverables=True):
            warnings.append(f"Excluded non-deliverable/sensitive file: {rel}")
            continue
        ok, msg, meta = handle_oversized_single_file(
            fp, max_single_bytes=effective_single_limit, strategy=oversized_strategy
        )
        if not ok:
            oversized_records.append(meta)
            if str(oversized_strategy).lower() == "skip_with_warning":
                if msg:
                    warnings.append(msg)
                continue
            return SplitArchiveResult(
                False,
                oversized_single_files=oversized_records,
                warnings=warnings,
                error=msg,
            )
        if msg:
            warnings.append(msg)
        arcname = f"{top_folder}/{rel}"
        validate_archive_member_name(arcname)
        entries.append((fp, arcname, fp.stat().st_size))

    if not entries:
        return SplitArchiveResult(
            False, warnings=warnings, error="No deliverable files to package."
        )

    # Stable order: github_link.txt, full_repository.png, screenshots/screenshot_NNN.png, then rest.
    def _sort_key(item: tuple[Path, str, int]) -> tuple[int, str]:
        rel = item[1].split("/", 1)[1]
        if rel == "github_link.txt":
            return (0, rel)
        if rel == "full_repository.png":
            return (1, rel)
        if rel.startswith("screenshots/"):
            return (2, rel)
        return (3, rel)

    entries.sort(key=_sort_key)

    # Greedily bin-pack into parts while preserving file order.
    batches: list[list[tuple[Path, str]]] = []
    current_batch: list[tuple[Path, str]] = []
    current_est = _ZIP_EOCD_OVERHEAD

    for fp, arcname, fsize in entries:
        entry_cost = fsize + _ZIP_ENTRY_OVERHEAD + len(arcname.encode("utf-8")) * 2
        if current_batch and (current_est + entry_cost) > limit:
            batches.append(current_batch)
            current_batch = []
            current_est = _ZIP_EOCD_OVERHEAD
        current_batch.append((fp, arcname))
        current_est += entry_cost
    if current_batch:
        batches.append(current_batch)

    if len(batches) > 1 and not split_enabled:
        return SplitArchiveResult(
            False,
            warnings=warnings,
            error=(
                f"Repository package requires {len(batches)} parts to fit within "
                f"{limit} bytes, but packaging.split_oversized is disabled."
            ),
        )

    # Remove stale previous archives for this base_name before writing new verified ones.
    for stale in out_root.glob(f"{base_name}_part_*.zip"):
        stale.unlink(missing_ok=True)
    single_dest = out_root / f"{base_name}.zip"
    if len(batches) > 1:
        single_dest.unlink(missing_ok=True)

    # Build and verify each batch; if a single built ZIP slightly overflows ``limit``, split it.
    built_parts: list[ArchivePart] = []
    total_parts = len(batches)
    idx = 0
    while idx < len(batches):
        batch = batches[idx]
        part_num = idx + 1
        dest = (
            single_dest if total_parts == 1 else (out_root / f"{base_name}_part_{part_num:03d}.zip")
        )
        try:
            raw_part = _write_single_zip_atomic(
                dest,
                batch,
                top_folder=top_folder,
                store_png_uncompressed=store_png_uncompressed,
                compression_level=compression_level,
                tmp_dir=tmp_dir,
            )
        except Exception as exc:
            for prev in built_parts:
                prev.path.unlink(missing_ok=True)
            return SplitArchiveResult(False, warnings=warnings, error=str(exc))

        if raw_part.size_bytes > limit:
            dest.unlink(missing_ok=True)
            if len(batch) == 1 or not split_enabled:
                for prev in built_parts:
                    prev.path.unlink(missing_ok=True)
                return SplitArchiveResult(
                    False,
                    warnings=warnings,
                    error=(
                        f"Archive {dest.name} ({raw_part.size_bytes} bytes) exceeds "
                        f"max_archive_bytes ({limit})."
                    ),
                )
            # Re-partition remaining batches and restart cleanly so part numbering stays consistent.
            mid = max(1, len(batch) // 2)
            batches[idx : idx + 1] = [batch[:mid], batch[mid:]]
            total_parts = len(batches)
            for prev in built_parts:
                prev.path.unlink(missing_ok=True)
            single_dest.unlink(missing_ok=True)
            built_parts.clear()
            idx = 0
            continue

        built_parts.append(
            ArchivePart(
                part_number=part_num,
                total_parts=total_parts,
                path=raw_part.path,
                size_bytes=raw_part.size_bytes,
                sha256=raw_part.sha256,
                file_count=raw_part.file_count,
                members=raw_part.members,
            )
        )
        idx += 1

    # Ensure total_parts matches final count on every part.
    final_count = len(built_parts)
    final_parts = [
        ArchivePart(
            part_number=i + 1,
            total_parts=final_count,
            path=p.path,
            size_bytes=p.size_bytes,
            sha256=p.sha256,
            file_count=p.file_count,
            members=p.members,
        )
        for i, p in enumerate(built_parts)
    ]

    return SplitArchiveResult(
        success=True,
        parts=final_parts,
        total_size_bytes=sum(p.size_bytes for p in final_parts),
        total_file_count=sum(p.file_count for p in final_parts),
        oversized_single_files=oversized_records,
        warnings=warnings,
    )
