"""FluxPack archive validation, anti-traversal checks, secret-exclusion rules, and safe extraction."""

from __future__ import annotations

import contextlib
import os
import posixpath
import stat
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from repoflux.security import SecurityError, compute_sha256, ensure_private_dir

EXCLUDED_BASENAMES: frozenset[str] = frozenset(
    {
        ".env",
        ".env.local",
        ".env.production",
        "config.yaml",
        "config.yml",
        "secrets.yaml",
        "secrets.yml",
        "secrets.enc",
        "secret.key",
        "credentials.json",
        "repoflux.db",
        "repoflux.db-wal",
        "repoflux.db-shm",
        "repoflux.pid",
        ".ds_store",
        "thumbs.db",
    }
)

EXCLUDED_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".db",
        ".sqlite",
        ".sqlite3",
        ".db-wal",
        ".db-shm",
        ".log",
        ".key",
        ".pem",
        ".p12",
        ".pfx",
        ".env",
        ".enc",
        ".tmp",
        ".part",
        ".pid",
        ".sock",
    }
)

EXCLUDED_DIR_NAMES: frozenset[str] = frozenset(
    {
        "config",
        "logs",
        "backups",
        "data",
        "database",
        "tmp",
        "temp",
        "__pycache__",
        ".git",
        ".venv",
    }
)

ALLOWED_DELIVERABLE_EXTENSIONS: frozenset[str] = frozenset({".png", ".txt"})


def is_excluded_archive_path(rel_path: str | Path, *, strict_deliverables: bool = False) -> bool:
    """Return True if *rel_path* matches excluded secrets/configs/DBs/logs/temp patterns."""
    raw = str(rel_path).replace("\\", "/")
    parts = [p for p in raw.split("/") if p]
    if not parts:
        return True
    for part in parts[:-1]:
        low = part.lower()
        if part.startswith(".") or low in EXCLUDED_DIR_NAMES:
            return True
    name = parts[-1]
    low_name = name.lower()
    if name.startswith(".") and low_name not in {""}:
        return True
    if low_name in EXCLUDED_BASENAMES or low_name.startswith(".env."):
        return True
    if low_name.endswith((".db-wal", ".db-shm", ".sqlite-wal", ".sqlite-shm")):
        return True
    ext = Path(low_name).suffix
    if ext in EXCLUDED_EXTENSIONS:
        return True
    return bool(strict_deliverables and ext not in ALLOWED_DELIVERABLE_EXTENSIONS)


def validate_archive_member_name(name: str) -> str:
    """Validate that a ZIP member name is strictly relative and free of path traversal."""
    if not name or "\x00" in name:
        raise SecurityError("Archive member name is empty or contains NUL byte.")
    if "\\" in name:
        raise SecurityError(f"Archive member contains backslash separator: {name!r}")
    if name.startswith("/") or (len(name) >= 2 and name[1] == ":"):
        raise SecurityError(f"Archive member uses an absolute or drive-prefixed path: {name!r}")
    norm = posixpath.normpath(name)
    if norm in {".", ".."} or norm.startswith("../"):
        raise SecurityError(f"Archive member escapes destination root: {name!r}")
    if any(seg == ".." for seg in name.split("/")):
        raise SecurityError(f"Archive member contains parent directory traversal: {name!r}")
    return norm


def _is_zip_symlink(info: zipfile.ZipInfo) -> bool:
    mode = info.external_attr >> 16
    return stat.S_ISLNK(mode) if mode else False


@dataclass
class ArchiveValidationResult:
    """Outcome of verifying a repository ZIP archive."""

    valid: bool
    path: Path
    size_bytes: int = 0
    sha256: str | None = None
    file_count: int = 0
    uncompressed_bytes: int = 0
    top_level_folders: tuple[str, ...] = ()
    members: tuple[str, ...] = ()
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "path": str(self.path),
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "file_count": self.file_count,
            "uncompressed_bytes": self.uncompressed_bytes,
            "top_level_folders": list(self.top_level_folders),
            "errors": list(self.errors),
            "warnings": list(self.warnings),
        }


def verify_zip_archive(
    archive_path: Path | str,
    *,
    expected_top_folder: str | None = None,
    expected_sha256: str | None = None,
    expected_members: set[str] | None = None,
    require_single_top_folder: bool = True,
    max_total_uncompressed_bytes: int = 1024 * 1024 * 1024,
    check_crc: bool = True,
) -> ArchiveValidationResult:
    """Verify ZIP integrity, anti-traversal safety, single-repo isolation, and CRC/SHA-256."""
    fp = Path(archive_path)
    errors: list[str] = []
    warnings: list[str] = []

    if not fp.is_file():
        return ArchiveValidationResult(False, fp, errors=[f"Archive not found: {fp}"])
    size_bytes = fp.stat().st_size
    if size_bytes <= 0:
        return ArchiveValidationResult(False, fp, 0, errors=["Archive file is empty (0 bytes)."])

    sha = compute_sha256(fp)
    if expected_sha256 and sha.lower() != expected_sha256.strip().lower():
        errors.append(f"SHA-256 mismatch: expected {expected_sha256}, got {sha}.")

    if not zipfile.is_zipfile(fp):
        errors.append("File is not a valid or complete ZIP archive.")
        return ArchiveValidationResult(False, fp, size_bytes, sha, errors=errors)

    top_dirs: set[str] = set()
    members: list[str] = []
    seen_lower: set[str] = set()
    total_uncompressed = 0

    try:
        with zipfile.ZipFile(fp, "r") as zf:
            infos = zf.infolist()
            if not infos:
                errors.append("ZIP archive contains zero entries.")
            for info in infos:
                try:
                    norm = validate_archive_member_name(info.filename)
                except SecurityError as exc:
                    errors.append(str(exc))
                    continue
                if _is_zip_symlink(info):
                    errors.append(f"Archive member is a symlink (forbidden): {info.filename}")
                    continue
                if info.flag_bits & 0x1:
                    errors.append(f"Archive member is encrypted (unexpected): {info.filename}")
                    continue
                if info.is_dir():
                    top_dirs.add(norm.split("/", 1)[0])
                    continue
                if "/" not in norm:
                    if require_single_top_folder:
                        errors.append(
                            f"Archive member {norm!r} is outside a top-level repository folder."
                        )
                else:
                    top_dirs.add(norm.split("/", 1)[0])
                    rel_inside = norm.split("/", 1)[1]
                    if is_excluded_archive_path(rel_inside):
                        errors.append(f"Excluded sensitive/internal file in archive: {norm}")

                low = norm.lower()
                if low in seen_lower:
                    errors.append(f"Duplicate or case-colliding archive entry: {norm}")
                seen_lower.add(low)
                members.append(norm)
                total_uncompressed += max(0, int(info.file_size))
                if total_uncompressed > int(max_total_uncompressed_bytes):
                    errors.append(
                        f"Archive uncompressed size exceeds safety cap ({max_total_uncompressed_bytes} bytes)."
                    )
                    break

            if check_crc and not errors:
                bad = zf.testzip()
                if bad is not None:
                    errors.append(f"CRC integrity check failed for entry: {bad}")
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, EOFError) as exc:
        errors.append(f"Corrupt or incomplete ZIP archive: {exc}")

    if require_single_top_folder and len(top_dirs) > 1:
        errors.append(f"Archive mixes multiple top-level folders (forbidden): {sorted(top_dirs)}")
    if expected_top_folder and top_dirs and top_dirs != {expected_top_folder}:
        errors.append(
            f"Unexpected top-level folder: expected {expected_top_folder!r}, got {sorted(top_dirs)}."
        )
    if expected_members is not None:
        missing = sorted(expected_members - set(members))
        if missing:
            errors.append(f"Archive is missing expected file(s): {missing[:5]}")
    if not members and not errors:
        errors.append("ZIP archive contains no files.")

    return ArchiveValidationResult(
        valid=len(errors) == 0,
        path=fp,
        size_bytes=size_bytes,
        sha256=sha,
        file_count=len(members),
        uncompressed_bytes=total_uncompressed,
        top_level_folders=tuple(sorted(top_dirs)),
        members=tuple(members),
        errors=errors,
        warnings=warnings,
    )


def safe_extract_zip(
    archive_path: Path | str,
    dest_dir: Path | str,
    *,
    max_total_bytes: int = 1024 * 1024 * 1024,
) -> list[Path]:
    """Safely extract a verified ZIP archive into *dest_dir* (blocks ZipSlip and symlinks)."""
    check = verify_zip_archive(
        archive_path,
        require_single_top_folder=False,
        max_total_uncompressed_bytes=max_total_bytes,
    )
    if not check.valid:
        raise SecurityError("Refusing to extract invalid ZIP archive: " + "; ".join(check.errors))

    dest = Path(dest_dir).resolve()
    ensure_private_dir(dest, mode=0o700)
    extracted: list[Path] = []
    written_total = 0

    with zipfile.ZipFile(archive_path, "r") as zf:
        for info in zf.infolist():
            norm = validate_archive_member_name(info.filename)
            target = (dest / norm).resolve()
            if target != dest and dest not in target.parents:
                raise SecurityError(f"ZipSlip blocked during extraction: {info.filename}")
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, open(target, "wb") as dst:
                while True:
                    chunk = src.read(65_536)
                    if not chunk:
                        break
                    written_total += len(chunk)
                    if written_total > int(max_total_bytes):
                        raise SecurityError("Extracted byte limit exceeded.")
                    dst.write(chunk)
            with contextlib.suppress(OSError):
                os.chmod(target, 0o600)
            extracted.append(target)
    return extracted
