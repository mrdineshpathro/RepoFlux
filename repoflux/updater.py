"""Secure GitHub Releases self-update manager with verification and atomic rollback.

- Official source: ``https://github.com/mrdineshpathro/RepoFlux`` (GitHub Releases).
- Never downloads or executes unverified remote shell scripts.
- Enforces HTTPS-only GitHub asset domains and SHA-256 checksum verification.
- Enforces cryptographic detached signature verification by default (fail-closed)
  unless the caller explicitly overrides with ``allow_unsigned=True``.
- Preserves all user credentials, settings, SQLite database, duplicate history,
  screenshots, pending queues, logs, and boot integration.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from functools import total_ordering
from pathlib import Path
from typing import Any

import requests

from repoflux import GITHUB_REPO_SLUG, GITHUB_REPO_URL, get_version
from repoflux.backup import create_backup, restore_backup
from repoflux.config import ConfigManager, RepoFluxConfig
from repoflux.database import Database
from repoflux.github_api import GitHubClient
from repoflux.logger import get_logger
from repoflux.security import (
    SecurityError,
    ensure_private_dir,
    parse_sha256sums,
    redact_text,
    safe_extract_tar,
    safe_extract_zip,
    validate_github_release_asset_url,
    validate_github_repo_slug,
    verify_detached_signature,
    verify_sha256,
    write_private_file,
)
from repoflux.utils import FileLock, LockAcquisitionError, utc_now_iso

log = get_logger("updater")

MAX_RELEASE_ASSET_BYTES = 100 * 1024 * 1024  # 100 MiB safety cap.
_SEMVER_RE = re.compile(
    r"^v?(?P<major>0|[1-9]\d*)\.(?P<minor>0|[1-9]\d*)\.(?P<patch>0|[1-9]\d*)"
    r"(?:-(?P<prerelease>[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+(?P<build>[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
)
_SIG_SUFFIXES = (".sig", ".asc", ".minisig")


class UpdateError(RuntimeError):
    """Raised when checking, verifying, applying, or rolling back an update fails."""


@total_ordering
@dataclass(frozen=True)
class SemVer:
    """Strict Semantic Versioning 2.0.0 value with total ordering."""

    major: int
    minor: int
    patch: int
    prerelease: tuple[int | str, ...] = ()
    build: str = ""

    @classmethod
    def parse(cls, raw: str) -> SemVer:
        match = _SEMVER_RE.match(str(raw).strip())
        if not match:
            raise ValueError(f"Invalid semantic version: {raw!r}")
        pre_raw = match.group("prerelease")
        pre_parts: list[int | str] = []
        if pre_raw:
            for ident in pre_raw.split("."):
                pre_parts.append(int(ident) if ident.isdigit() else ident)
        return cls(
            major=int(match.group("major")),
            minor=int(match.group("minor")),
            patch=int(match.group("patch")),
            prerelease=tuple(pre_parts),
            build=match.group("build") or "",
        )

    @property
    def is_prerelease(self) -> bool:
        return bool(self.prerelease)

    def __str__(self) -> str:
        base = f"{self.major}.{self.minor}.{self.patch}"
        if self.prerelease:
            base += "-" + ".".join(str(p) for p in self.prerelease)
        return base

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, SemVer):
            return NotImplemented
        return (self.major, self.minor, self.patch, self.prerelease) == (
            other.major,
            other.minor,
            other.patch,
            other.prerelease,
        )

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, SemVer):
            return NotImplemented
        left_core = (self.major, self.minor, self.patch)
        right_core = (other.major, other.minor, other.patch)
        if left_core != right_core:
            return left_core < right_core
        # Per SemVer 2.0.0: a release without prerelease has higher precedence than one with prerelease.
        if not self.prerelease and not other.prerelease:
            return False
        if not self.prerelease:
            return False
        if not other.prerelease:
            return True
        for a, b in zip(self.prerelease, other.prerelease, strict=False):
            if a == b:
                continue
            if isinstance(a, int) and isinstance(b, int):
                return a < b
            if isinstance(a, int):
                return True
            if isinstance(b, int):
                return False
            return a < b
        return len(self.prerelease) < len(other.prerelease)


@dataclass(frozen=True)
class UpdateCheckResult:
    """Result of checking GitHub Releases for a newer version."""

    current_version: str
    latest_version: str | None
    channel: str
    update_available: bool
    release_tag: str | None = None
    release_name: str | None = None
    release_notes: str = ""
    release_url: str | None = None
    published_at: str | None = None
    prerelease: bool = False
    assets: tuple[dict[str, Any], ...] = ()
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "current_version": self.current_version,
            "latest_version": self.latest_version,
            "channel": self.channel,
            "update_available": self.update_available,
            "release_tag": self.release_tag,
            "release_name": self.release_name,
            "release_notes": self.release_notes,
            "release_url": self.release_url,
            "published_at": self.published_at,
            "prerelease": self.prerelease,
            "checked_at": utc_now_iso(),
            "error": self.error,
        }


@dataclass(frozen=True)
class UpdateApplyResult:
    """Result of executing an update or rollback."""

    updated: bool
    previous_version: str
    current_version: str
    rolled_back: bool = False
    backup_path: str | None = None
    signature_verified: bool = False
    message: str = ""


def _atomic_symlink(link_path: Path, target: Path) -> None:
    """Atomically replace a symbolic link using a sibling temp link + ``os.replace``."""
    link_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_link = link_path.parent / f".{link_path.name}.{os.getpid()}.{time.time_ns()}.lnk"
    try:
        os.symlink(str(target), str(tmp_link))
        os.replace(str(tmp_link), str(link_path))
    except Exception:
        if tmp_link.is_symlink() or tmp_link.exists():
            tmp_link.unlink(missing_ok=True)
        raise


def _check_requires_python(requires_python: str | None) -> tuple[bool, str]:
    """Verify minimum Python version constraints such as ``>=3.10``."""
    if not requires_python or not requires_python.strip():
        return True, "ok"
    cur = sys.version_info[:3]
    for clause in requires_python.split(","):
        spec = clause.strip()
        match = re.fullmatch(r"(>=|<=|==|!=|>|<)\s*(\d+)(?:\.(\d+))?(?:\.(\d+))?", spec)
        if not match:
            continue
        op = match.group(1)
        req = (int(match.group(2)), int(match.group(3) or 0), int(match.group(4) or 0))
        ok = {
            ">=": cur >= req,
            "<=": cur <= req,
            "==": cur[: len(req)] == req,
            "!=": cur[: len(req)] != req,
            ">": cur > req,
            "<": cur < req,
        }[op]
        if not ok:
            return (
                False,
                f"Requires Python {requires_python}, current is {cur[0]}.{cur[1]}.{cur[2]}.",
            )
    return True, "ok"


def _download_file(
    url: str, dest: Path, *, session: requests.Session | None = None, timeout: int = 60
) -> Path:
    """Download a verified HTTPS GitHub release asset with streaming size cap."""
    safe_url = validate_github_release_asset_url(url)
    sess = session or requests.Session()
    owns = session is None
    tmp_dest = dest.parent / f".{dest.name}.part"
    try:
        with sess.get(
            safe_url,
            stream=True,
            timeout=(15, timeout),
            verify=True,
            allow_redirects=True,
            headers={"User-Agent": f"RepoFlux/{get_version()} (+{GITHUB_REPO_URL})"},
        ) as resp:
            # Verify final redirect destination is also an official GitHub release host.
            validate_github_release_asset_url(resp.url)
            resp.raise_for_status()
            written = 0
            with tmp_dest.open("wb") as out:
                for chunk in resp.iter_content(chunk_size=65536):
                    if not chunk:
                        continue
                    written += len(chunk)
                    if written > MAX_RELEASE_ASSET_BYTES:
                        raise UpdateError(
                            f"Release asset exceeds {MAX_RELEASE_ASSET_BYTES} bytes limit."
                        )
                    out.write(chunk)
        os.replace(tmp_dest, dest)
        return dest
    except (SecurityError, UpdateError):
        tmp_dest.unlink(missing_ok=True)
        raise
    except Exception as exc:
        tmp_dest.unlink(missing_ok=True)
        raise UpdateError(f"Failed downloading {safe_url}: {redact_text(str(exc))}") from exc
    finally:
        if owns:
            sess.close()


class UpdateManager:
    """Checks, verifies, stages, switches, and rolls back RepoFlux releases."""

    def __init__(
        self,
        config: RepoFluxConfig,
        config_manager: ConfigManager,
        db: Database,
        *,
        github: GitHubClient | None = None,
        current_version: str | None = None,
        downloader: Callable[[str, Path], Path] | None = None,
        health_check_fn: Callable[[Path, str], tuple[bool, str]] | None = None,
    ) -> None:
        self.config = config
        self.config_manager = config_manager
        self.db = db
        self.github = github
        self._current_version_override = current_version
        self._downloader = downloader or _download_file
        self._health_check_fn = health_check_fn or self._default_post_update_health_check
        self.releases_dir = config.paths.releases_dir
        self.state_file = self.releases_dir / "update-state.json"
        self.current_link = self.releases_dir / "current"
        self.previous_link = self.releases_dir / "previous"

    @property
    def current_version(self) -> str:
        if self._current_version_override:
            return self._current_version_override.lstrip("v")
        # If running from a switched release, read its VERSION marker if present.
        if self.current_link.is_symlink() or self.current_link.is_dir():
            marker = self.current_link / "VERSION"
            if marker.is_file():
                val = marker.read_text(encoding="utf-8").strip().lstrip("v")
                if val:
                    return val
        return get_version()

    def _repo_slug(self) -> tuple[str, str]:
        slug = str(self.config.updates.get("repository", GITHUB_REPO_SLUG))
        return validate_github_repo_slug(slug)

    def _write_state(self, state: dict[str, Any]) -> None:
        ensure_private_dir(self.releases_dir, mode=0o700)
        write_private_file(self.state_file, json.dumps(state, indent=2), mode=0o600)

    def _clear_state(self) -> None:
        self.state_file.unlink(missing_ok=True)

    def recover_interrupted_update(self) -> str | None:
        """Detect and clean up or restore state after an interrupted update."""
        if not self.state_file.is_file():
            return None
        try:
            state = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            self._clear_state()
            return "Removed unreadable interrupted update state file."
        phase = state.get("phase")
        staged = Path(state["staged_dir"]) if state.get("staged_dir") else None
        prev_target = Path(state["previous_target"]) if state.get("previous_target") else None
        if phase in {"downloading", "verifying", "staging", "migrating"}:
            if (
                staged
                and staged.exists()
                and (
                    not self.current_link.exists()
                    or self.current_link.resolve() != staged.resolve()
                )
            ):
                shutil.rmtree(staged, ignore_errors=True)
            self._clear_state()
            return f"Cleaned up interrupted update during phase '{phase}'."
        if phase in {"switching", "verifying_health"}:
            if prev_target and prev_target.exists():
                _atomic_symlink(self.current_link, prev_target)
            elif self.current_link.is_symlink() and not self.current_link.exists():
                self.current_link.unlink(missing_ok=True)
            if (
                staged
                and staged.exists()
                and (not prev_target or staged.resolve() != prev_target.resolve())
            ):
                shutil.rmtree(staged, ignore_errors=True)
            backup_path = state.get("backup_path")
            if backup_path and Path(backup_path).is_file():
                try:
                    restore_backup(
                        backup_path,
                        self.config,
                        self.config_manager,
                        self.db,
                        restore_secrets=False,
                        create_safety_backup=False,
                    )
                except Exception as exc:
                    log.warning("Could not restore pre-update backup during recovery: %s", exc)
            self._clear_state()
            return f"Recovered and rolled back interrupted update from phase '{phase}'."
        self._clear_state()
        return None

    def check_for_update(
        self, *, channel: str | None = None, persist: bool = True
    ) -> UpdateCheckResult:
        """Query GitHub Releases and compare the latest eligible release against the current version."""
        eff_channel = (channel or str(self.config.updates.get("channel", "stable"))).lower()
        if eff_channel not in {"stable", "beta"}:
            raise UpdateError(f"Unsupported update channel: {eff_channel!r}")
        cur_str = self.current_version
        cur_ver = SemVer.parse(cur_str)
        owner, repo = self._repo_slug()

        owns_client = self.github is None
        client = self.github or GitHubClient(
            token=self.config.active_github_token(),
            base_url=self.config.github["api_base_url"],
            db=self.db,
            timeout_seconds=20,
            max_retries=1,
        )
        try:
            releases = client.list_releases(owner, repo, per_page=20)
        except Exception as exc:
            res = UpdateCheckResult(
                current_version=cur_str,
                latest_version=None,
                channel=eff_channel,
                update_available=False,
                error=redact_text(str(exc)),
            )
            return res
        finally:
            if owns_client:
                client.close()

        best_ver: SemVer | None = None
        best_rel: dict[str, Any] | None = None
        for rel in releases:
            if not isinstance(rel, dict) or rel.get("draft"):
                continue
            tag = str(rel.get("tag_name") or "").strip()
            try:
                parsed = SemVer.parse(tag)
            except ValueError:
                continue
            is_pre = bool(rel.get("prerelease")) or parsed.is_prerelease
            if eff_channel == "stable" and is_pre:
                continue
            if best_ver is None or parsed > best_ver:
                best_ver = parsed
                best_rel = rel

        if best_ver is None or best_rel is None:
            result = UpdateCheckResult(
                current_version=cur_str,
                latest_version=None,
                channel=eff_channel,
                update_available=False,
            )
        else:
            assets = tuple(
                {
                    "name": str(a.get("name", "")),
                    "browser_download_url": str(a.get("browser_download_url", "")),
                    "size": int(a.get("size", 0)),
                }
                for a in (best_rel.get("assets") or [])
                if isinstance(a, dict)
            )
            result = UpdateCheckResult(
                current_version=cur_str,
                latest_version=str(best_ver),
                channel=eff_channel,
                update_available=best_ver > cur_ver,
                release_tag=str(best_rel.get("tag_name")),
                release_name=str(best_rel.get("name") or best_rel.get("tag_name")),
                release_notes=str(best_rel.get("body") or ""),
                release_url=str(best_rel.get("html_url") or f"{GITHUB_REPO_URL}/releases"),
                published_at=best_rel.get("published_at"),
                prerelease=bool(best_rel.get("prerelease")) or best_ver.is_prerelease,
                assets=assets,
            )

        if persist:
            self.db.set_state("last_update_check", result.to_dict())
        return result

    @staticmethod
    def _select_release_assets(
        assets: tuple[dict[str, Any], ...], version: str
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, Any] | None]:
        """Select ``(package_asset, checksums_asset, signature_asset)``."""
        by_name = {a["name"]: a for a in assets}
        pkg: dict[str, Any] | None = None
        # Prefer pure-Python wheel, then source distribution tar.gz.
        for candidate in assets:
            name = candidate["name"].lower()
            if name.startswith("repoflux") and name.endswith(".whl") and version in name:
                pkg = candidate
                break
        if pkg is None:
            for candidate in assets:
                name = candidate["name"].lower()
                if (
                    name.startswith("repoflux")
                    and name.endswith(".tar.gz")
                    and "source" not in name
                ):
                    pkg = candidate
                    break
        if pkg is None:
            for candidate in assets:
                name = candidate["name"].lower()
                if name.startswith("repoflux") and name.endswith((".whl", ".tar.gz", ".zip")):
                    pkg = candidate
                    break

        checksums = by_name.get("SHA256SUMS") or by_name.get("SHA256SUMS.txt")
        sig: dict[str, Any] | None = None
        if checksums is not None:
            for suffix in _SIG_SUFFIXES:
                found = by_name.get(checksums["name"] + suffix)
                if found is not None:
                    sig = found
                    break
        return pkg, checksums, sig

    def _resolve_trusted_key(self, explicit_key: str | Path | None = None) -> Path | None:
        if explicit_key:
            p = Path(explicit_key).expanduser().resolve()
            return p if p.is_file() else None
        cfg_key = self.config.updates.get("trusted_key_path")
        if cfg_key:
            p = Path(str(cfg_key)).expanduser().resolve()
            return p if p.is_file() else None
        for default_name in (
            "release-signing.pub",
            "release-signing.asc",
            "release-signing.minisig.pub",
        ):
            p = self.config.paths.trusted_keys_dir / default_name
            if p.is_file():
                return p
        return None

    def _verify_and_stage_package(
        self, artifact: Path, stage_dir: Path, target_version: str
    ) -> None:
        site_dir = stage_dir / "site"
        ensure_private_dir(site_dir, mode=0o700)
        if artifact.suffix == ".whl":
            with zipfile.ZipFile(artifact, "r") as zf:
                meta_names = [n for n in zf.namelist() if n.endswith(".dist-info/METADATA")]
                for mn in meta_names:
                    text = zf.read(mn).decode("utf-8", errors="replace")
                    for line in text.splitlines():
                        if line.lower().startswith("requires-python:"):
                            spec = line.split(":", 1)[1].strip()
                            ok, msg = _check_requires_python(spec)
                            if not ok:
                                raise UpdateError(f"Dependency compatibility check failed: {msg}")
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pip",
                    "install",
                    "--no-deps",
                    "--no-index",
                    "--no-compile",
                    "--target",
                    str(site_dir),
                    str(artifact),
                ],
                capture_output=True,
                text=True,
                timeout=180,
                check=False,
            )
            if proc.returncode != 0:
                raise UpdateError(
                    f"Failed staging wheel: {(proc.stderr or proc.stdout).strip()[-400:]}"
                )
        elif artifact.name.endswith((".tar.gz", ".zip")):
            src_tmp = stage_dir / "src"
            if artifact.name.endswith(".tar.gz"):
                safe_extract_tar(artifact, src_tmp)
            else:
                safe_extract_zip(artifact, src_tmp)
            pkg_dirs = list(src_tmp.rglob("repoflux/__init__.py"))
            if not pkg_dirs:
                raise UpdateError("Release archive does not contain a valid 'repoflux' package.")
            repoflux_pkg = pkg_dirs[0].parent
            shutil.copytree(repoflux_pkg, site_dir / "repoflux", dirs_exist_ok=True)
            shutil.rmtree(src_tmp, ignore_errors=True)
        else:
            raise UpdateError(f"Unsupported release artifact format: {artifact.name}")

        write_private_file(stage_dir / "VERSION", f"{target_version}\n", mode=0o600)
        if (site_dir / "repoflux").is_dir():
            write_private_file(site_dir / "repoflux" / "VERSION", f"{target_version}\n", mode=0o600)

    def _default_post_update_health_check(
        self, stage_dir: Path, expected_version: str
    ) -> tuple[bool, str]:
        site_dir = stage_dir / "site"
        env = dict(os.environ)
        existing_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{site_dir}{os.pathsep}{existing_pp}" if existing_pp else str(site_dir)
        env["REPOFLUX_HOME"] = str(self.config.paths.home)
        code = (
            "import repoflux; "
            "from repoflux.config import ConfigManager; "
            "from repoflux.database import Database; "
            "cfg = ConfigManager().load(); "
            "db = Database(cfg.paths.db_file); "
            "ok, detail = db.check_integrity(); "
            "assert ok, detail; "
            "print(repoflux.get_version())"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if proc.returncode != 0:
            return False, (proc.stderr or proc.stdout or "Health check subprocess failed.").strip()[
                -400:
            ]
        reported = (proc.stdout or "").strip().splitlines()
        if not reported:
            return False, "Health check did not print installed version."
        marker = (stage_dir / "VERSION").read_text(encoding="utf-8").strip()
        if marker != expected_version:
            return False, f"Staged version marker mismatch: {marker} != {expected_version}"
        return True, f"Verified staged release v{expected_version}"

    def apply_update(
        self,
        *,
        channel: str | None = None,
        allow_unsigned: bool = False,
        trusted_key_path: str | Path | None = None,
        force: bool = False,
    ) -> UpdateApplyResult:
        """Download, verify, stage, migrate, switch, and validate a newer RepoFlux release."""
        ensure_private_dir(self.releases_dir, mode=0o700)
        ensure_private_dir(self.config.paths.tmp_dir, mode=0o700)

        try:
            lock = FileLock(self.config.paths.update_lock_file, timeout=0.0)
            lock.acquire()
        except LockAcquisitionError as exc:
            raise UpdateError("Another RepoFlux update is already in progress.") from exc

        try:
            recovery_msg = self.recover_interrupted_update()
            if recovery_msg:
                log.warning("Updater recovery: %s", recovery_msg)

            check = self.check_for_update(channel=channel, persist=True)
            if check.error:
                raise UpdateError(f"Update check failed: {check.error}")
            prev_ver = check.current_version
            if not check.latest_version or (not check.update_available and not force):
                return UpdateApplyResult(
                    updated=False,
                    previous_version=prev_ver,
                    current_version=prev_ver,
                    message=f"Already up to date (v{prev_ver}, {check.channel} channel).",
                )

            target_ver = check.latest_version
            pkg_asset, checksums_asset, sig_asset = self._select_release_assets(
                check.assets, target_ver
            )
            if pkg_asset is None:
                raise UpdateError(
                    f"Release v{target_ver} has no installable wheel or tarball asset."
                )
            if checksums_asset is None:
                raise UpdateError(f"Release v{target_ver} is missing required SHA256SUMS manifest.")

            require_sig = (
                bool(self.config.updates.get("require_signature", True)) and not allow_unsigned
            )
            work_dir = Path(
                tempfile.mkdtemp(prefix="repoflux-upd-", dir=str(self.config.paths.tmp_dir))
            )
            stage_dir = self.releases_dir / f"v{target_ver}"
            prev_target = (
                self.current_link.resolve()
                if self.current_link.is_symlink() and self.current_link.exists()
                else None
            )
            backup_path: str | None = None
            sig_verified = False

            try:
                self._write_state(
                    {
                        "phase": "downloading",
                        "target_version": target_ver,
                        "previous_version": prev_ver,
                        "staged_dir": str(stage_dir),
                        "previous_target": str(prev_target) if prev_target else None,
                        "started_at": utc_now_iso(),
                    }
                )
                sums_file = self._downloader(
                    checksums_asset["browser_download_url"], work_dir / checksums_asset["name"]
                )
                self._write_state({"phase": "verifying", "staged_dir": str(stage_dir)})

                key_file = self._resolve_trusted_key(trusted_key_path)
                if sig_asset is not None and key_file is not None:
                    sig_file = self._downloader(
                        sig_asset["browser_download_url"], work_dir / sig_asset["name"]
                    )
                    sig_res = verify_detached_signature(
                        sums_file,
                        sig_file,
                        key_file,
                        backend=str(self.config.updates.get("signature_backend", "auto")),
                        expected_fingerprint=self.config.updates.get("expected_fingerprint"),
                    )
                    if not sig_res.verified:
                        raise UpdateError(
                            f"Release signature verification failed: {sig_res.message}"
                        )
                    sig_verified = True
                elif require_sig:
                    reason = (
                        "Release is missing a detached signature file (SHA256SUMS.sig/.asc/.minisig)."
                        if sig_asset is None
                        else "No trusted release signing public key is configured."
                    )
                    raise UpdateError(
                        f"Refusing to install unverified release: {reason} "
                        "Configure updates.trusted_key_path (see docs/UPDATING.md) or pass --allow-unsigned explicitly."
                    )
                else:
                    log.warning(
                        "Proceeding with checksum-only update verification (--allow-unsigned)."
                    )

                sums_map = parse_sha256sums(sums_file.read_text(encoding="utf-8"))
                expected_hash = sums_map.get(pkg_asset["name"])
                if not expected_hash:
                    raise UpdateError(
                        f"SHA256SUMS does not contain an entry for {pkg_asset['name']}."
                    )

                pkg_file = self._downloader(
                    pkg_asset["browser_download_url"], work_dir / pkg_asset["name"]
                )
                if not verify_sha256(pkg_file, expected_hash):
                    raise UpdateError(
                        f"SHA-256 checksum mismatch for {pkg_asset['name']}. Update aborted."
                    )

                # Back up user database & configuration before touching state.
                if self.config.paths.db_file.is_file() or self.config.paths.config_file.is_file():
                    bkp = create_backup(
                        self.config,
                        self.db,
                        output_path=self.config.paths.backups_dir
                        / f"pre-update-v{prev_ver}-to-v{target_ver}.tar.gz",
                        include_secrets=False,
                        include_screenshots=False,
                    )
                    backup_path = str(bkp.archive_path)

                self._write_state(
                    {
                        "phase": "staging",
                        "staged_dir": str(stage_dir),
                        "previous_target": str(prev_target) if prev_target else None,
                        "backup_path": backup_path,
                    }
                )
                if stage_dir.exists() and (
                    not prev_target or stage_dir.resolve() != prev_target.resolve()
                ):
                    shutil.rmtree(stage_dir)
                ensure_private_dir(stage_dir, mode=0o700)
                self._verify_and_stage_package(pkg_file, stage_dir, target_ver)

                self._write_state(
                    {
                        "phase": "migrating",
                        "staged_dir": str(stage_dir),
                        "previous_target": str(prev_target) if prev_target else None,
                        "backup_path": backup_path,
                    }
                )
                self.config_manager.migrate_on_disk()
                self.db.initialize()

                # Record previous link before atomically switching current.
                self._write_state(
                    {
                        "phase": "switching",
                        "staged_dir": str(stage_dir),
                        "previous_target": str(prev_target) if prev_target else None,
                        "backup_path": backup_path,
                    }
                )
                if prev_target is not None:
                    _atomic_symlink(self.previous_link, prev_target)
                _atomic_symlink(self.current_link, stage_dir)

                self._write_state(
                    {
                        "phase": "verifying_health",
                        "staged_dir": str(stage_dir),
                        "previous_target": str(prev_target) if prev_target else None,
                        "backup_path": backup_path,
                    }
                )
                ok_health, health_msg = self._health_check_fn(stage_dir, target_ver)
                if not ok_health:
                    raise UpdateError(f"Post-update health check failed: {health_msg}")

                self.db.set_state(
                    "last_update",
                    {
                        "from_version": prev_ver,
                        "to_version": target_ver,
                        "updated_at": utc_now_iso(),
                        "backup_path": backup_path,
                        "signature_verified": sig_verified,
                    },
                )
                if hasattr(self.db, "record_update_event"):
                    self.db.record_update_event(
                        from_version=prev_ver,
                        to_version=target_ver,
                        channel=str(check.channel),
                        status="completed",
                        signature_verified=sig_verified,
                        rolled_back=False,
                        backup_path=backup_path,
                        message=f"Updated from v{prev_ver} to v{target_ver}",
                    )
                self._clear_state()
                return UpdateApplyResult(
                    updated=True,
                    previous_version=prev_ver,
                    current_version=target_ver,
                    rolled_back=False,
                    backup_path=backup_path,
                    signature_verified=sig_verified,
                    message=f"Successfully updated RepoFlux from v{prev_ver} to v{target_ver}.",
                )
            except Exception as exc:
                log.error(
                    "Update to v%s failed; initiating automatic rollback: %s", target_ver, exc
                )
                if prev_target is not None and prev_target.exists():
                    _atomic_symlink(self.current_link, prev_target)
                elif (
                    self.current_link.is_symlink()
                    and self.current_link.resolve() == stage_dir.resolve()
                ):
                    self.current_link.unlink(missing_ok=True)
                if stage_dir.exists() and (
                    not prev_target or stage_dir.resolve() != prev_target.resolve()
                ):
                    shutil.rmtree(stage_dir, ignore_errors=True)
                if backup_path and Path(backup_path).is_file():
                    try:
                        restore_backup(
                            backup_path,
                            self.config,
                            self.config_manager,
                            self.db,
                            restore_secrets=False,
                            create_safety_backup=False,
                        )
                    except Exception as restore_exc:
                        log.error("Automatic backup restoration failed: %s", restore_exc)
                self._clear_state()
                if hasattr(self.db, "record_update_event"):
                    self.db.record_update_event(
                        from_version=prev_ver,
                        to_version=target_ver,
                        channel=str(check.channel),
                        status="rolled_back",
                        signature_verified=sig_verified,
                        rolled_back=True,
                        backup_path=backup_path,
                        message=f"Update failed and was rolled back: {exc}",
                    )
                raise UpdateError(f"Update failed and was rolled back: {exc}") from exc
            finally:
                shutil.rmtree(work_dir, ignore_errors=True)
        finally:
            lock.release()

    def rollback(self, *, restore_data_backup: bool = False) -> UpdateApplyResult:
        """Manually switch ``releases/current`` back to ``releases/previous``."""
        try:
            lock = FileLock(self.config.paths.update_lock_file, timeout=0.0)
            lock.acquire()
        except LockAcquisitionError as exc:
            raise UpdateError("Another RepoFlux update is already in progress.") from exc

        try:
            if not self.previous_link.is_symlink() or not self.previous_link.exists():
                raise UpdateError("No previous staged release is available for rollback.")
            prev_ver = self.current_version
            target_dir = self.previous_link.resolve()
            old_current = (
                self.current_link.resolve()
                if self.current_link.is_symlink() and self.current_link.exists()
                else None
            )
            _atomic_symlink(self.current_link, target_dir)
            if old_current is not None and old_current != target_dir:
                _atomic_symlink(self.previous_link, old_current)

            restored_ver = (
                (target_dir / "VERSION").read_text(encoding="utf-8").strip().lstrip("v")
                if (target_dir / "VERSION").is_file()
                else target_dir.name.lstrip("v")
            )

            backup_used: str | None = None
            if restore_data_backup:
                last_upd = self.db.get_state_json("last_update") or {}
                bkp = last_upd.get("backup_path")
                if bkp and Path(bkp).is_file():
                    restore_backup(
                        bkp,
                        self.config,
                        self.config_manager,
                        self.db,
                        restore_secrets=False,
                        create_safety_backup=True,
                    )
                    backup_used = str(bkp)

            if hasattr(self.db, "record_update_event"):
                self.db.record_update_event(
                    from_version=prev_ver,
                    to_version=restored_ver,
                    channel=str(self.config.updates.get("channel", "stable")),
                    status="rolled_back",
                    signature_verified=True,
                    rolled_back=True,
                    backup_path=backup_used,
                    message=f"Manual rollback from v{prev_ver} to v{restored_ver}",
                )
            return UpdateApplyResult(
                updated=False,
                previous_version=prev_ver,
                current_version=restored_ver,
                rolled_back=True,
                backup_path=backup_used,
                message=f"Rolled back RepoFlux from v{prev_ver} to v{restored_ver}.",
            )
        finally:
            lock.release()
