"""Shared WebRuntime coordinating RepoFlux services, bounded jobs, previews & events."""

from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from repoflux.config import ConfigManager, RepoFluxConfig
from repoflux.database import Database
from repoflux.monitoring.resources import FluxMonitor
from repoflux.security import ensure_private_dir
from repoflux.utils import utc_now_iso
from repoflux.web.auth import AuthService
from repoflux.web.events import FluxEvents, WebLogHandler

logger = logging.getLogger(__name__)
ALLOWED_REPO_FILE_SUFFIXES = frozenset({".png", ".txt"})
ALLOWED_IMAGE_SUFFIXES = frozenset({".png"})


def is_safe_contained_file(
    candidate: Path,
    base_dir: Path,
    *,
    allowed_suffixes: frozenset[str] | None = None,
    allowed_names: frozenset[str] | None = None,
) -> Path | None:
    """Resolve *candidate* inside *base_dir*, rejecting traversal, symlinks, and dotfiles."""
    try:
        base = base_dir.resolve(strict=False)
        # Walk raw relative parts to reject any symlinked segment before resolving.
        raw = candidate if candidate.is_absolute() else (base / candidate)
        if raw.is_symlink():
            return None
        resolved = raw.resolve(strict=True)
        rel = resolved.relative_to(base)
    except (OSError, ValueError):
        return None
    if not resolved.is_file():
        return None
    if any(part.startswith(".") or part in {"", ".", ".."} for part in rel.parts):
        return None
    # Verify no intermediate directory inside base is a symlink.
    cur = base
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            return None
    name_low = resolved.name.lower()
    if allowed_names is not None and name_low not in allowed_names:
        return None
    if allowed_suffixes is not None and not any(name_low.endswith(s) for s in allowed_suffixes):
        return None
    return resolved


class WebRuntime:
    """Holds shared RepoFlux backend instances for the FastAPI application."""

    def __init__(
        self,
        *,
        home: str | Path | None = None,
        config_manager: ConfigManager | None = None,
        db: Database | None = None,
        scheduler_factory: Callable[..., Any] | None = None,
        capture_factory: Callable[..., Any] | None = None,
        telegram_factory: Callable[..., Any] | None = None,
        github_factory: Callable[..., Any] | None = None,
        updater_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.config_manager = config_manager or ConfigManager(home=home)
        self._config_lock = threading.RLock()
        self._config: RepoFluxConfig = self.config_manager.load(ensure_dirs=True)
        self.db = db or Database(self._config.paths.db_file)
        if db is None:
            self.db.initialize(
                backup_before_migration=bool(
                    self._config.database.get("backup_before_migration", True)
                )
            )
        self.events = FluxEvents()
        self.log_handler = WebLogHandler(maxlen=1000)
        self._attach_log_handler()
        self.started_at = utc_now_iso()
        self.started_monotonic = time.monotonic()
        self.monitor = FluxMonitor(started_at_monotonic=self.started_monotonic)
        self.auth = AuthService(
            self.db,
            session_timeout_minutes=int(self._config.web.get("session_timeout_minutes", 60)),
        )
        # Bounded concurrency=1 worker matching Termux RAM/CPU budget.
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="repoflux-web")
        self._job_lock = threading.Lock()
        self.scan_state: dict[str, Any] = {
            "running": False,
            "started_at": None,
            "finished_at": None,
            "current_category": None,
            "current_query": None,
            "discovered": 0,
            "filtered": 0,
            "ranked": 0,
            "duplicates": 0,
            "selected": 0,
            "last_error": None,
            "last_summary": None,
        }
        self.capture_state: dict[str, Any] = {
            "running": False,
            "url": None,
            "mode": None,
            "stage": "idle",
            "page_height": 0,
            "screenshots": 0,
            "started_at": None,
            "finished_at": None,
            "last_error": None,
            "last_result": None,
        }
        # Injectable factories for clean isolated testing.
        self.scheduler_factory = scheduler_factory
        self.capture_factory = capture_factory
        self.telegram_factory = telegram_factory
        self.github_factory = github_factory
        self.updater_factory = updater_factory
        self._github_rate_cache: dict[str, Any] | None = None
        self._github_rate_ts: float = 0.0

    def _attach_log_handler(self) -> None:
        root_logger = logging.getLogger("repoflux")
        if self.log_handler not in root_logger.handlers:
            root_logger.addHandler(self.log_handler)

    def shutdown(self) -> None:
        root_logger = logging.getLogger("repoflux")
        if self.log_handler in root_logger.handlers:
            root_logger.removeHandler(self.log_handler)
        self._executor.shutdown(wait=False, cancel_futures=True)

    @property
    def config(self) -> RepoFluxConfig:
        with self._config_lock:
            return self._config

    def reload_config(self) -> RepoFluxConfig:
        with self._config_lock:
            self._config = self.config_manager.load(ensure_dirs=True)
            self.auth.session_timeout_minutes = max(
                5, int(self._config.web.get("session_timeout_minutes", 60))
            )
            return self._config

    def make_github_client(self) -> Any:
        cfg = self.config
        if self.github_factory is not None:
            return self.github_factory(cfg, self.db)
        from repoflux.github_api import GitHubClient

        return GitHubClient(
            token=cfg.active_github_token() or None,
            base_url=str(cfg.github.get("api_base_url", "https://api.github.com")),
            db=self.db,
            timeout_seconds=int(cfg.github.get("timeout_seconds", 30)),
            cache_ttl_seconds=int(cfg.github.get("cache_ttl_seconds", 1800)),
            max_rate_limit_wait_seconds=int(cfg.github.get("max_rate_limit_wait_seconds", 65)),
            max_retries=int(cfg.github.get("max_retries", 3)),
        )

    def make_telegram_bot(self) -> Any:
        cfg = self.config
        if self.telegram_factory is not None:
            return self.telegram_factory(cfg)
        token = cfg.credentials.telegram_bot_token.strip()
        if not token:
            return None
        from repoflux.telegram_bot import TelegramBot

        return TelegramBot(
            token,
            timeout_seconds=int(cfg.telegram.get("timeout_seconds", 45)),
        )

    def make_scheduler(self) -> Any:
        cfg = self.config
        if self.scheduler_factory is not None:
            return self.scheduler_factory(cfg, self.config_manager, self.db)
        from repoflux.scheduler import Scheduler

        return Scheduler(cfg, self.config_manager, self.db)

    def make_capture_manager(self) -> Any:
        cfg = self.config
        if self.capture_factory is not None:
            return self.capture_factory(cfg, self.db)
        from repoflux.capture.capture_manager import CaptureManager

        return CaptureManager(cfg, db=self.db)

    def make_updater(self) -> Any:
        cfg = self.config
        if self.updater_factory is not None:
            return self.updater_factory(cfg, self.config_manager, self.db)
        from repoflux.updater import UpdateManager

        return UpdateManager(cfg, self.config_manager, db=self.db)

    def resolve_repo_file(self, relative_path: str) -> Path | None:
        cleaned = str(relative_path or "").strip().lstrip("/")
        if not cleaned or ".." in Path(cleaned).parts:
            return None
        return is_safe_contained_file(
            self.config.paths.repositories_dir / cleaned,
            self.config.paths.repositories_dir,
            allowed_suffixes=ALLOWED_REPO_FILE_SUFFIXES,
        )

    def resolve_package_file(self, filename: str) -> Path | None:
        cleaned = str(filename or "").strip()
        if not cleaned or "/" in cleaned or "\\" in cleaned or ".." in cleaned:
            return None
        return is_safe_contained_file(
            self.config.paths.packages_dir / cleaned,
            self.config.paths.packages_dir,
            allowed_suffixes=frozenset({".zip"}),
        )

    def resolve_backup_file(self, filename: str) -> Path | None:
        cleaned = str(filename or "").strip()
        if not cleaned or "/" in cleaned or "\\" in cleaned or ".." in cleaned:
            return None
        return is_safe_contained_file(
            self.config.paths.backups_dir / cleaned,
            self.config.paths.backups_dir,
            allowed_suffixes=frozenset({".tar.gz", ".tgz"}),
        )

    def get_or_create_preview(self, image_path: Path, *, max_width: int = 420) -> Path:
        """Return a small cached preview for dashboard speed without altering the original."""
        safe_w = max(80, min(1080, int(max_width)))
        try:
            st = image_path.stat()
        except OSError:
            return image_path
        if st.st_size < 65_536:
            return image_path
        try:
            from PIL import Image
        except ImportError:
            return image_path
        cache_dir = self.config.paths.preview_cache_dir
        ensure_private_dir(cache_dir, mode=0o700)
        key = hashlib.sha256(
            f"{image_path}:{st.st_mtime_ns}:{st.st_size}:{safe_w}".encode()
        ).hexdigest()[:24]
        preview_path = cache_dir / f"{key}.jpg"
        if preview_path.is_file():
            return preview_path
        try:
            with Image.open(image_path) as im:
                if im.width <= safe_w:
                    return image_path
                ratio = safe_w / float(im.width)
                new_h = max(1, min(1600, int(im.height * ratio)))
                # For very tall full-page screenshots, crop preview to top viewport band for speed.
                if int(im.height * ratio) > 1600:
                    crop_h = int(1600 / ratio)
                    work = im.crop((0, 0, im.width, min(im.height, crop_h)))
                else:
                    work = im
                resized = work.convert("RGB").resize((safe_w, new_h), Image.Resampling.LANCZOS)
                tmp_path = cache_dir / f".{key}.{os.getpid()}.tmp.jpg"
                resized.save(tmp_path, format="JPEG", quality=82, optimize=True)
                os.chmod(tmp_path, 0o600)
                os.replace(tmp_path, preview_path)
            self._evict_preview_cache()
            return preview_path
        except Exception:
            return image_path

    def _evict_preview_cache(self) -> None:
        cache_dir = self.config.paths.preview_cache_dir
        if not cache_dir.is_dir():
            return
        cap = int(self.config.web.get("preview_cache_mb", 128)) * 1024 * 1024
        files = []
        total = 0
        for p in cache_dir.iterdir():
            if p.is_file() and not p.name.startswith("."):
                try:
                    st = p.stat()
                    files.append((st.st_mtime, st.st_size, p))
                    total += st.st_size
                except OSError:
                    continue
        if total <= cap:
            return
        files.sort()
        for _, sz, p in files:
            if total <= cap:
                break
            try:
                p.unlink()
                total -= sz
            except OSError:
                continue

    def submit_scan(
        self,
        *,
        dry_run: bool = False,
        capture: bool = True,
        deliver: bool = True,
        max_repositories: int | None = None,
        trigger: str = "web_manual",
    ) -> bool:
        """Queue an immediate scan on the bounded worker if none is running."""
        with self._job_lock:
            if self.scan_state["running"]:
                return False
            self.scan_state.update(
                {
                    "running": True,
                    "started_at": utc_now_iso(),
                    "finished_at": None,
                    "current_category": None,
                    "current_query": None,
                    "discovered": 0,
                    "filtered": 0,
                    "ranked": 0,
                    "duplicates": 0,
                    "selected": 0,
                    "last_error": None,
                }
            )
        self.events.emit("discovery.started", {"trigger": trigger, "dry_run": dry_run})

        def _run() -> None:
            from repoflux.utils import FileLock, LockAcquisitionError

            scan_lock = FileLock(self.config.paths.run_dir / "scan.lock", timeout=0.0)
            try:
                scan_lock.acquire()
            except LockAcquisitionError:
                with self._job_lock:
                    self.scan_state["running"] = False
                    self.scan_state["finished_at"] = utc_now_iso()
                    self.scan_state["last_error"] = "Another scan is currently running."
                self.events.emit("discovery.completed", {"status": "skipped_locked"})
                return
            try:
                sched = self.make_scheduler()
                summary = sched.run_scan(
                    trigger=trigger,
                    dry_run=dry_run,
                    capture=capture,
                    deliver=deliver,
                    max_repositories=max_repositories,
                )
                sdict = (
                    summary.to_dict()
                    if hasattr(summary, "to_dict")
                    else {k: v for k, v in vars(summary).items() if not k.startswith("_")}
                )
                with self._job_lock:
                    self.scan_state.update(
                        {
                            "running": False,
                            "finished_at": utc_now_iso(),
                            "discovered": int(
                                sdict.get("discovered", sdict.get("discovered_count", 0)) or 0
                            ),
                            "duplicates": int(
                                sdict.get("duplicates", sdict.get("duplicate_count", 0)) or 0
                            ),
                            "selected": int(
                                sdict.get("selected", sdict.get("selected_count", 0)) or 0
                            ),
                            "last_error": sdict.get("error"),
                            "last_summary": sdict,
                        }
                    )
                self.events.emit("discovery.completed", {"status": "completed", "summary": sdict})
                self.events.emit("queue.updated", {"source": "scan"})
            except Exception:
                logger.exception("Web-triggered discovery scan failed.")
                msg = "Discovery scan failed. Check logs for details."
                with self._job_lock:
                    self.scan_state["running"] = False
                    self.scan_state["finished_at"] = utc_now_iso()
                    self.scan_state["last_error"] = msg
                self.events.emit("discovery.completed", {"status": "failed", "error": msg})
            finally:
                scan_lock.release()

        self._executor.submit(_run)
        return True

    def get_cached_github_quota(self, *, force: bool = False) -> dict[str, Any]:
        """Return GitHub rate-limit metadata when available without spamming the API."""
        now_m = time.monotonic()
        if (
            not force
            and self._github_rate_cache is not None
            and (now_m - self._github_rate_ts) < 120
        ):
            return dict(self._github_rate_cache)
        if not force:
            # Never initiate an outbound network request during ordinary offline page loads.
            return self._github_rate_cache or {
                "available": False,
                "authenticated": bool(self.config.active_github_token()),
                "detail": "Click refresh to query GitHub API rate limit.",
            }
        client = self.make_github_client()
        try:
            rl = client.get_rate_limit()
            data = rl.to_dict() if hasattr(rl, "to_dict") else dict(rl)
            data["available"] = True
            data["authenticated"] = bool(self.config.active_github_token())
            self._github_rate_cache = data
            self._github_rate_ts = now_m
            return dict(data)
        except Exception as exc:
            logger.warning("GitHub rate-limit query failed: %s", exc)
            return {
                "available": False,
                "authenticated": bool(self.config.active_github_token()),
                "detail": "Unable to query GitHub API rate limit.",
            }
        finally:
            if hasattr(client, "close"):
                client.close()
