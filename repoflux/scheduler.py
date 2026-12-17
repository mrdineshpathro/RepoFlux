"""Event-driven 24/7 scheduler and discovery-capture-delivery pipeline."""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

from repoflux.config import ConfigManager, RepoFluxConfig
from repoflux.database import Database
from repoflux.discovery import DiscoveryEngine
from repoflux.github_api import GitHubClient
from repoflux.health import collect_status_snapshot, run_doctor
from repoflux.logger import get_logger
from repoflux.screenshot import ScreenshotEngine
from repoflux.security import redact_text
from repoflux.storage import StorageManager
from repoflux.telegram_bot import TelegramBot
from repoflux.telegram_commands import TelegramCommandHandler
from repoflux.updater import UpdateManager
from repoflux.utils import (
    backoff_delay,
    check_internet_connectivity,
    parse_iso,
    to_iso,
    utc_now,
    utc_now_iso,
)

log = get_logger("scheduler")


@dataclass
class ScanSummary:
    """Result summary for one full scan-and-drain pipeline execution."""

    run_id: int | None = None
    status: str = "completed"
    trigger: str = "manual"
    discovered: int = 0
    duplicates_skipped: int = 0
    selected: int = 0
    screenshots_captured: int = 0
    screenshots_failed: int = 0
    delivered: int = 0
    delivery_failed: int = 0
    delivery_uncertain: int = 0
    rate_limited: bool = False
    selected_repos: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


class Scheduler:
    """Coordinates discovery, screenshot capture, Telegram delivery, and low-power sleeping."""

    def __init__(
        self,
        config: RepoFluxConfig,
        config_manager: ConfigManager,
        db: Database,
        *,
        github: GitHubClient | None = None,
        screenshot_engine: ScreenshotEngine | None = None,
        capture_manager: Any | None = None,
        telegram_bot: TelegramBot | None = None,
        connectivity_check: Any = check_internet_connectivity,
        sleep_fn: Any = time.sleep,
    ) -> None:
        self.config = config
        self.config_manager = config_manager
        self.db = db
        self.storage = StorageManager(config, db)
        self._github_override = github
        self._legacy_shot_override = screenshot_engine is not None and not hasattr(
            screenshot_engine, "capture_repository"
        )
        self.screenshot_engine = screenshot_engine or ScreenshotEngine(config)
        self._capture_manager_override = capture_manager
        self.capture_manager = capture_manager
        self._telegram_override = telegram_bot
        self._check_online = connectivity_check
        self._sleep = sleep_fn
        self.worker_id = f"pid-{os.getpid()}"
        self.wake_event = threading.Event()
        self._scan_lock = threading.Lock()
        self._last_update_check_ts = 0.0

    def _get_capture_manager(self) -> Any | None:
        """Return FluxCapture V3 manager, or None when a legacy single-shot stub is injected."""
        if self._capture_manager_override is not None:
            return self._capture_manager_override
        if self._legacy_shot_override:
            return None
        if self.capture_manager is None:
            from repoflux.capture.capture_manager import CaptureManager

            self.capture_manager = CaptureManager(self.config, db=self.db, sleep_fn=self._sleep)
        return self.capture_manager

    def reload_config(self) -> None:
        self.config = self.config_manager.load()
        self.storage = StorageManager(self.config, self.db)
        if hasattr(self.screenshot_engine, "close"):
            try:
                self.screenshot_engine.close()
            except Exception as exc:
                log.debug("Failed closing previous screenshot engine on reload: %s", exc)
        if self.capture_manager is not None and self._capture_manager_override is None:
            if hasattr(self.capture_manager, "close"):
                try:
                    self.capture_manager.close()
                except Exception as exc:
                    log.debug("Failed closing capture manager on reload: %s", exc)
            self.capture_manager = None
        self.screenshot_engine = ScreenshotEngine(self.config)
        self.wake_event.set()

    def _make_github(self) -> tuple[GitHubClient, bool]:
        if self._github_override is not None:
            return self._github_override, False
        client = GitHubClient(
            token=self.config.active_github_token(),
            base_url=self.config.github["api_base_url"],
            db=self.db,
            timeout_seconds=int(self.config.github["timeout_seconds"]),
            cache_ttl_seconds=int(self.config.github["cache_ttl_seconds"]),
            max_rate_limit_wait_seconds=int(self.config.github["max_rate_limit_wait_seconds"]),
            max_retries=int(self.config.github["max_retries"]),
        )
        return client, True

    def _make_telegram(self) -> tuple[TelegramBot | None, bool]:
        if self._telegram_override is not None:
            return self._telegram_override, False
        token = self.config.credentials.telegram_bot_token
        if not token:
            return None, False
        return TelegramBot(
            token, timeout_seconds=int(self.config.telegram["timeout_seconds"])
        ), True

    def compute_effective_interval(self) -> int:
        """Compute the adaptive scan interval in seconds based on mode, battery, quota, and queue."""
        from repoflux.config import SCHEDULER_MODE_INTERVALS
        from repoflux.platform_env import get_battery_status

        mode = str(self.config.discovery.get("mode", "balanced")).lower()
        base = int(self.config.discovery["scan_interval_seconds"])
        if mode in SCHEDULER_MODE_INTERVALS:
            base = SCHEDULER_MODE_INTERVALS[mode]

        multiplier = 1.0
        perf = self.config.performance
        if perf.get("battery_aware", True):
            batt = get_battery_status()
            if batt.available and batt.percentage is not None and not batt.is_charging:
                crit = int(perf.get("critical_battery_percent", 10))
                low = int(perf.get("low_battery_percent", 20))
                if batt.percentage <= crit:
                    multiplier = max(multiplier, 3.0)
                elif batt.percentage <= low:
                    multiplier = max(multiplier, 1.8)

        rl = self.db.get_state_json("github_rate_limits") or {}
        search_rl = rl.get("search") or {}
        if isinstance(search_rl, dict) and search_rl.get("limit"):
            rem = int(search_rl.get("remaining", search_rl["limit"]))
            if rem <= max(2, int(search_rl["limit"]) // 10):
                multiplier = max(multiplier, 2.0)

        return max(300, min(7 * 86400, int(base * multiplier)))

    def _check_power_and_network_policy(self, *, trigger: str) -> str | None:
        """Return a skip reason if battery-critical or Wi-Fi-only blocks a scheduled scan."""
        if trigger == "manual":
            return None
        from repoflux.platform_env import get_battery_status, is_on_wifi

        perf = self.config.performance
        if perf.get("battery_aware", True):
            batt = get_battery_status()
            if batt.available and batt.percentage is not None and not batt.is_charging:
                crit = int(perf.get("critical_battery_percent", 10))
                if batt.percentage <= crit:
                    return f"Battery critical ({batt.percentage}%, unplugged); deferring scheduled scan."
        if perf.get("wifi_only", False):
            wifi = is_on_wifi()
            if wifi is False:
                return "Wi-Fi-only mode enabled and device is not on Wi-Fi."
        return None

    def _should_defer_screenshots(self, *, trigger: str) -> str | None:
        if trigger == "manual":
            return None
        from repoflux.platform_env import get_battery_status, get_memory_status

        perf = self.config.performance
        if perf.get("charging_only", False) or perf.get("charging_only_capture", False):
            batt = get_battery_status()
            if batt.available and not batt.is_charging:
                return "charging_only_capture enabled and device is not charging."
        min_free_ram = int(perf.get("min_free_ram_mb", 0) or 0)
        max_ram_mb = int(perf.get("max_memory_mb", 0) or 0)
        if min_free_ram > 0 or max_ram_mb > 0:
            mem = get_memory_status()
            if mem.available_bytes is not None:
                avail_mb = mem.available_bytes / (1024 * 1024)
                floor = max(
                    float(min_free_ram), min(128.0, max_ram_mb / 2.0) if max_ram_mb > 0 else 0.0
                )
                if avail_mb < floor:
                    return f"Low available RAM ({int(avail_mb)} MiB < {int(floor)} MiB); deferring browser launch."
        return None

    def _should_defer_uploads(self, *, trigger: str) -> str | None:
        if trigger == "manual":
            return None
        from repoflux.platform_env import is_on_wifi

        perf = self.config.performance
        if perf.get("wifi_only_upload", False) or perf.get("wifi_only", False):
            wifi = is_on_wifi()
            if wifi is False:
                return "wifi_only_upload enabled and device is not on Wi-Fi."
        return None

    def run_scan(
        self,
        *,
        trigger: str = "manual",
        dry_run: bool = False,
        capture: bool = True,
        deliver: bool = True,
        max_repositories: int | None = None,
    ) -> ScanSummary:
        """Execute discovery, enqueue selected repos, and drain due screenshot/delivery queues."""
        summary = ScanSummary(trigger=trigger)
        if not self._scan_lock.acquire(blocking=False):
            summary.status = "skipped"
            summary.errors.append("A scan is already in progress.")
            return summary

        try:
            stale_sec = int(self.config.database.get("stale_task_seconds", 600))
            if not dry_run:
                recovered = self.db.recover_stale_tasks(stale_sec)
                if any(recovered.values()):
                    log.warning("Recovered stale tasks before scan: %s", recovered)

            policy_skip = self._check_power_and_network_policy(trigger=trigger)
            if policy_skip is not None:
                summary.status = "skipped"
                summary.errors.append(policy_skip)
                log.info("Skipping scan (%s): %s", trigger, policy_skip)
                return summary

            if not self._check_online():
                summary.status = "offline"
                summary.errors.append(
                    "No internet connectivity; pending tasks remain safely queued."
                )
                log.warning("Skipping scan (%s): offline.", trigger)
                return summary

            disk_ok, free_b = self.storage.has_sufficient_disk_space()
            if not disk_ok and not dry_run:
                summary.status = "failed"
                summary.errors.append(f"Insufficient disk space ({free_b} bytes free).")
                log.error("Aborting scan: insufficient disk space.")
                return summary

            run_id = None if dry_run else self.db.start_scan_run(trigger)
            disc_run_id = (
                None
                if dry_run or not hasattr(self.db, "start_discovery_run")
                else self.db.start_discovery_run(
                    trigger=trigger, mode=str(self.config.discovery.get("mode", "balanced"))
                )
            )
            summary.run_id = run_id
            queries_executed = 0
            raw_scanned = 0
            rejected_count = 0

            def _on_cat(name: str) -> None:
                if not dry_run and hasattr(self.db, "set_scheduler_state"):
                    self.db.set_scheduler_state("current_category", name)

            gh, owns_gh = self._make_github()
            try:
                engine = DiscoveryEngine(self.config, self.db, gh)
                disc = engine.discover(
                    max_repositories=max_repositories, dry_run=dry_run, on_category=_on_cat
                )
                queries_executed = disc.queries_executed
                raw_scanned = disc.raw_items_seen
                rejected_count = disc.filtered_out
                summary.discovered = disc.unique_candidates
                summary.duplicates_skipped = disc.duplicates_skipped
                summary.rate_limited = disc.rate_limited
                summary.errors.extend(disc.errors)

                max_attempts = int(self.config.database.get("max_queue_attempts", 5))
                want_shot = bool(self.config.screenshot.get("enabled", True)) and capture
                for cand in disc.selected:
                    gid = int(cand.repo["github_id"])
                    prio = (
                        cand.ranking.viral_score
                        if cand.ranking and cand.ranking.viral_score is not None
                        else (cand.ranking.total_score if cand.ranking else 0.0)
                    )
                    if not dry_run:
                        self.db.select_and_enqueue_screenshot(
                            gid,
                            max_attempts=max_attempts,
                            enqueue_screenshot=want_shot,
                            priority=prio,
                        )
                    summary.selected_repos.append(
                        {
                            "github_id": gid,
                            "full_name": cand.repo["full_name"],
                            "url": cand.repo["url"],
                            "stars": cand.repo["stars"],
                            "category": cand.primary_category,
                            "score": cand.ranking.total_score if cand.ranking else 0.0,
                            "viral_score": cand.ranking.viral_score if cand.ranking else 0.0,
                            "viral_tier": cand.ranking.viral_tier if cand.ranking else "Low",
                            "velocity_label": cand.ranking.velocity_label
                            if cand.ranking
                            else "insufficient_data",
                        }
                    )
                summary.selected = len(disc.selected)
            finally:
                if owns_gh:
                    gh.close()

            if not dry_run:
                if hasattr(self.db, "set_scheduler_state"):
                    self.db.set_scheduler_state("current_category", "idle")
                    self.db.set_scheduler_state(
                        "last_run_summary",
                        {
                            "scanned": raw_scanned,
                            "selected": summary.selected,
                            "rejected": rejected_count,
                            "duplicates": summary.duplicates_skipped,
                            "queries": queries_executed,
                        },
                    )
                if capture and self.config.screenshot.get("enabled", True):
                    defer_reason = self._should_defer_screenshots(trigger=trigger)
                    if defer_reason:
                        log.info("Deferring screenshot queue: %s", defer_reason)
                    else:
                        s_ok, s_fail = self.process_screenshot_queue()
                        summary.screenshots_captured = s_ok
                        summary.screenshots_failed = s_fail
                if deliver and self.config.telegram.get("enabled", True):
                    up_defer = self._should_defer_uploads(trigger=trigger)
                    if up_defer:
                        log.info("Deferring delivery queue: %s", up_defer)
                    else:
                        d_ok, d_fail, d_unc = self.process_delivery_queue()
                        summary.delivered = d_ok
                        summary.delivery_failed = d_fail
                        summary.delivery_uncertain = d_unc

                # Optional separate watchlist monitoring sweep.
                if (
                    self.config.watchlist.get("enabled", True)
                    and self.config.watchlist.get("scan_with_discovery", True)
                    and trigger in {"scheduled", "startup"}
                ):
                    self._run_watchlist_sweep(deliver_alerts=deliver)

                self.storage.cleanup_temp_files()
                self.db.purge_expired_http_cache()
                if self.config.storage.get("compress_archived_logs", True) and hasattr(
                    self.storage, "compress_archived_logs"
                ):
                    self.storage.compress_archived_logs()
                if self.config.storage.get("automatic_cleanup", False):
                    self.storage.cleanup_old_screenshots(include_temp=False)
                obs_days = int(self.config.database.get("observation_retention_days", 90))
                if hasattr(self.db, "prune_old_observations"):
                    self.db.prune_old_observations(obs_days)
                if hasattr(self.db, "prune_old_rejections"):
                    self.db.prune_old_rejections(30)
                if hasattr(self.db, "prune_old_health_events"):
                    self.db.prune_old_health_events(
                        int(self.config.database.get("history_retention_days", 90))
                    )

                # Optional scheduled local backup (never auto-uploaded, no secrets).
                if trigger in {"scheduled", "startup"}:
                    try:
                        from repoflux.backup import run_scheduled_backup

                        run_scheduled_backup(self.config, self.db)
                    except Exception as exc:
                        log.warning("Scheduled local backup failed: %s", redact_text(str(exc)))

                now_iso = utc_now_iso()
                self.db.set_state("last_scan_at", now_iso)
                status = (
                    "completed"
                    if not summary.errors
                    and summary.screenshots_failed == 0
                    and summary.delivery_failed == 0
                    else "partial"
                )
                summary.status = status
                if run_id is not None:
                    self.db.finish_scan_run(
                        run_id,
                        status=status,
                        discovered_count=summary.discovered,
                        duplicate_count=summary.duplicates_skipped,
                        selected_count=summary.selected,
                        screenshots_captured=summary.screenshots_captured,
                        delivered_count=summary.delivered,
                        failed_count=summary.screenshots_failed + summary.delivery_failed,
                        error="; ".join(summary.errors) if summary.errors else None,
                    )
                if disc_run_id is not None and hasattr(self.db, "finish_discovery_run"):
                    self.db.finish_discovery_run(
                        disc_run_id,
                        status=status,
                        queries_executed=queries_executed,
                        scanned_count=raw_scanned,
                        discovered_count=summary.discovered,
                        rejected_count=rejected_count,
                        duplicate_count=summary.duplicates_skipped,
                        selected_count=summary.selected,
                        screenshots_captured=summary.screenshots_captured,
                        delivered_count=summary.delivered,
                        failed_count=summary.screenshots_failed + summary.delivery_failed,
                        error="; ".join(summary.errors) if summary.errors else None,
                    )
            log.info(
                "Scan finished (trigger=%s status=%s discovered=%d dup=%d selected=%d shots=%d delivered=%d uncertain=%d)",
                trigger,
                summary.status,
                summary.discovered,
                summary.duplicates_skipped,
                summary.selected,
                summary.screenshots_captured,
                summary.delivered,
                summary.delivery_uncertain,
            )
            return summary
        except Exception as exc:
            msg = redact_text(str(exc))
            summary.status = "failed"
            summary.errors.append(msg)
            log.exception("Scan failed unexpectedly: %s", msg)
            if summary.run_id is not None:
                self.db.finish_scan_run(summary.run_id, status="failed", error=msg)
            return summary
        finally:
            self._scan_lock.release()

    def process_screenshot_queue(self, *, max_items: int = 50) -> tuple[int, int]:
        """Drain due screenshot tasks. Returns ``(captured_count, failed_count)``."""
        captured = 0
        failed = 0
        want_delivery = bool(self.config.telegram.get("enabled", True))
        max_attempts = int(self.config.database.get("max_queue_attempts", 5))
        cap_mgr = self._get_capture_manager()

        for _ in range(max_items):
            task = self.db.claim_next_task("screenshot", self.worker_id)
            if task is None:
                break
            tid = int(task["id"])
            gid = int(task["github_id"])

            if cap_mgr is not None:
                from repoflux.packaging.folder_manager import FolderManager
                from repoflux.packaging.zip_builder import ZipBuilder

                fm = FolderManager(
                    self.config.paths.repositories_dir,
                    date_wise=bool(self.config.storage.get("date_wise_folders", True)),
                )
                rf = fm.resolve_folder(task["owner"], task["name"], gid, create=True)
                fm.write_github_link(rf, task["url"])
                bundle = cap_mgr.capture_repository(
                    task["url"],
                    rf.root,
                    github_id=gid,
                    owner=task["owner"],
                    repo_name=task["name"],
                )
                if bundle.success:
                    primary_shot = bundle.full_screenshot_path or (
                        bundle.slices[0].path if bundle.slices else None
                    )
                    if bool(self.config.packaging.get("enabled", True)):
                        pkg_res = ZipBuilder(self.config, db=self.db).build_package(
                            rf,
                            github_id=gid,
                            full_name=task["full_name"],
                            job_id=bundle.job_id,
                            canonical_url=task["url"],
                        )
                        if not pkg_res.success:
                            delay = backoff_delay(
                                int(task["attempts"]) + 1, base=30.0, max_delay=3600.0
                            )
                            self.db.fail_task(
                                tid,
                                gid,
                                "screenshot",
                                error=f"Packaging failed: {pkg_res.error}",
                                retryable=False,
                                retry_delay_seconds=delay,
                            )
                            failed += 1
                            log.warning(
                                "Packaging failed for %s: %s", task["full_name"], pkg_res.error
                            )
                            continue
                    self.db.complete_screenshot_task(
                        tid,
                        gid,
                        folder_path=str(rf.root),
                        screenshot_path=str(primary_shot) if primary_shot else str(rf.root),
                        enqueue_delivery=want_delivery,
                        max_delivery_attempts=max_attempts,
                    )
                    if hasattr(self.db, "record_screenshot_event") and primary_shot is not None:
                        self.db.record_screenshot_event(
                            github_id=gid,
                            full_name=task["full_name"],
                            preset=str(self.config.screenshot.get("capture_mode", "combined")),
                            theme=str(self.config.screenshot.get("theme", "dark")),
                            backend=str(bundle.backend or "cdp-v3"),
                            width=int(self.config.screenshot.get("width", 1080)),
                            height=int(
                                bundle.scroll_report.final_height_px
                                if bundle.scroll_report
                                else self.config.screenshot.get("height", 1920)
                            ),
                            size_bytes=primary_shot.stat().st_size if primary_shot.is_file() else 0,
                            file_path=str(primary_shot),
                            status="captured",
                        )
                    captured += 1
                    log.info(
                        "Captured %s via FluxCapture V3 (mode=%s slices=%d)",
                        task["full_name"],
                        bundle.capture_mode,
                        bundle.screenshot_count,
                    )
                else:
                    delay = backoff_delay(int(task["attempts"]) + 1, base=30.0, max_delay=3600.0)
                    new_status = self.db.fail_task(
                        tid,
                        gid,
                        "screenshot",
                        error=bundle.error or "FluxCapture V3 failed",
                        retryable=bundle.retryable,
                        retry_delay_seconds=delay,
                    )
                    failed += 1
                    log.warning(
                        "FluxCapture failed for %s (status=%s): %s",
                        task["full_name"],
                        new_status,
                        bundle.error,
                    )
                continue

            folder = self.storage.get_repo_folder(task["owner"], task["name"], gid, create=True)
            result = self.screenshot_engine.capture(
                task["url"],
                folder.screenshot_path,
                owner=task["owner"],
                repo_name=task["name"],
            )
            if result.success and result.path is not None:
                self.storage.write_github_link(folder, task["url"])
                self.db.complete_screenshot_task(
                    tid,
                    gid,
                    folder_path=str(folder.folder),
                    screenshot_path=str(result.path),
                    enqueue_delivery=want_delivery,
                    max_delivery_attempts=max_attempts,
                )
                if hasattr(self.db, "record_screenshot_event"):
                    self.db.record_screenshot_event(
                        github_id=gid,
                        full_name=task["full_name"],
                        preset=str(self.config.screenshot.get("preset", "default")),
                        theme=str(self.config.screenshot.get("theme", "dark")),
                        backend=str(getattr(result, "backend", None) or "chromium"),
                        width=int(getattr(result, "width", 0) or 0),
                        height=int(getattr(result, "height", 0) or 0),
                        size_bytes=int(getattr(result, "size_bytes", 0) or 0),
                        file_path=str(result.path),
                        status="captured",
                    )
                captured += 1
                log.info(
                    "Captured screenshot for %s (%dx%d)",
                    task["full_name"],
                    result.width,
                    result.height,
                )
            else:
                delay = backoff_delay(int(task["attempts"]) + 1, base=30.0, max_delay=3600.0)
                new_status = self.db.fail_task(
                    tid,
                    gid,
                    "screenshot",
                    error=result.error or "Screenshot capture failed",
                    retryable=result.retryable,
                    retry_delay_seconds=delay,
                )
                failed += 1
                log.warning(
                    "Screenshot failed for %s (status=%s): %s",
                    task["full_name"],
                    new_status,
                    result.error,
                )
        return captured, failed

    def process_delivery_queue(self, *, max_items: int = 50) -> tuple[int, int, int]:
        """Drain due Telegram delivery tasks. Returns ``(delivered, failed, uncertain)``."""
        chat_id = self.config.credentials.telegram_chat_id.strip()
        bot, owns_bot = self._make_telegram()
        if bot is None or not chat_id:
            log.debug("Telegram credentials not configured; leaving delivery tasks queued.")
            return 0, 0, 0

        delivered = 0
        failed = 0
        uncertain = 0
        send_as_doc = bool(self.config.telegram.get("send_as_document", True))
        inline_buttons = bool(self.config.telegram.get("inline_buttons", False))
        pacing = float(self.config.telegram.get("delivery_delay_seconds", 1.5))
        daily_cap = int(self.config.discovery.get("max_daily_deliveries", 0) or 0)
        delivered_today = (
            self.db.count_delivered_today() if hasattr(self.db, "count_delivered_today") else 0
        )

        try:
            for idx in range(max_items):
                if daily_cap > 0 and (delivered_today + delivered) >= daily_cap:
                    log.info(
                        "Daily delivery cap reached (%d/%d); remaining deliveries stay queued.",
                        delivered_today + delivered,
                        daily_cap,
                    )
                    break
                task = self.db.claim_next_task("delivery", self.worker_id)
                if task is None:
                    break
                tid = int(task["id"])
                gid = int(task["github_id"])
                shot_path_str = task.get("screenshot_path")
                use_v3_delivery = hasattr(bot, "send_repository_link") and hasattr(
                    bot, "send_document"
                )
                if not use_v3_delivery and (not shot_path_str or not Path(shot_path_str).is_file()):
                    self.db.fail_task(
                        tid,
                        gid,
                        "delivery",
                        error="Screenshot file missing on disk; re-run screenshot capture.",
                        retryable=False,
                    )
                    failed += 1
                    continue

                if idx > 0 and pacing > 0:
                    self._sleep(pacing)

                if use_v3_delivery:
                    from repoflux.delivery.delivery_queue import DeliveryQueueManager
                    from repoflux.delivery.telegram_sender import SmartTelegramSender
                    from repoflux.packaging.folder_manager import FolderManager
                    from repoflux.packaging.zip_builder import ZipBuilder

                    dmode = str(self.config.telegram.get("delivery_mode", "folder")).lower()
                    fm = FolderManager(
                        self.config.paths.repositories_dir,
                        date_wise=bool(self.config.storage.get("date_wise_folders", True)),
                    )
                    rf = fm.find_existing_folder(task["owner"], task["name"], gid)
                    qm = DeliveryQueueManager(self.config, self.db)
                    parts, pkg_id = qm._load_package_parts(gid)
                    if (
                        dmode in {"folder", "complete"}
                        and not parts
                        and rf is not None
                        and bool(self.config.packaging.get("enabled", True))
                    ):
                        built = ZipBuilder(self.config, db=self.db).build_package(
                            rf,
                            github_id=gid,
                            full_name=task["full_name"],
                            canonical_url=task["url"],
                        )
                        if built.success:
                            parts = built.parts
                            pkg_id = built.package_id
                    if dmode in {"folder", "complete"} and not parts:
                        self.db.fail_task(
                            tid,
                            gid,
                            "delivery",
                            error="Verified ZIP package missing on disk; rebuild package before retrying.",
                            retryable=False,
                        )
                        failed += 1
                        continue
                    sender = SmartTelegramSender(self.config, bot, db=self.db, sleep_fn=self._sleep)
                    sres = sender.deliver_repository(
                        github_id=gid,
                        repo_url=task["url"],
                        folder=rf,
                        parts=parts,
                        package_id=pkg_id,
                        delivery_mode=dmode,
                        chat_id=chat_id,
                    )
                    if sres.success:
                        self.db.complete_delivery_task(
                            tid, gid, message_id=sres.primary_message_id, chat_id=chat_id
                        )
                        if bool(self.config.storage.get("delete_package_after_delivery", False)):
                            for p in parts:
                                p.path.unlink(missing_ok=True)
                        delivered += 1
                        log.info(
                            "Delivered %s via Telegram V3 (mode=%s link_msg=%s zip_msg=%s)",
                            task["full_name"],
                            dmode,
                            sres.link_message_id,
                            sres.archive_message_id,
                        )
                    elif sres.delivery_uncertain:
                        self.db.mark_delivery_uncertain(
                            tid, gid, sres.error or "Uncertain Telegram delivery outcome."
                        )
                        uncertain += 1
                    elif sres.retry_after is not None:
                        wait_s = float(sres.retry_after + 2)
                        self.db.fail_task(
                            tid,
                            gid,
                            "delivery",
                            error=sres.error or f"Telegram rate limit ({wait_s}s)",
                            retryable=True,
                            retry_delay_seconds=wait_s,
                            count_attempt=False,
                        )
                        break
                    else:
                        delay = backoff_delay(
                            int(task["attempts"]) + 1, base=30.0, max_delay=3600.0
                        )
                        self.db.fail_task(
                            tid,
                            gid,
                            "delivery",
                            error=sres.error or "Telegram V3 delivery failed.",
                            retryable=sres.retryable,
                            retry_delay_seconds=delay,
                        )
                        failed += 1
                    continue

                if inline_buttons:
                    res = bot.send_repository(
                        chat_id,
                        shot_path_str,
                        task["url"],
                        send_as_document=send_as_doc,
                        inline_buttons=True,
                        github_id=gid,
                    )
                else:
                    res = bot.send_repository(
                        chat_id,
                        shot_path_str,
                        task["url"],
                        send_as_document=send_as_doc,
                    )
                if res.outcome == "delivered":
                    self.db.complete_delivery_task(
                        tid,
                        gid,
                        message_id=res.message_id,
                        chat_id=chat_id,
                    )
                    delivered += 1
                    log.info(
                        "Delivered %s to Telegram (message_id=%s)",
                        task["full_name"],
                        res.message_id,
                    )
                elif res.outcome == "uncertain":
                    self.db.mark_delivery_uncertain(
                        tid,
                        gid,
                        res.error or "Uncertain Telegram delivery outcome.",
                    )
                    uncertain += 1
                    log.warning(
                        "Delivery outcome uncertain for %s (id=%d); NOT auto-resending to avoid duplicate.",
                        task["full_name"],
                        gid,
                    )
                elif res.outcome == "rate_limited":
                    wait_s = float((res.retry_after or 30) + 2)
                    self.db.fail_task(
                        tid,
                        gid,
                        "delivery",
                        error=res.error or f"Telegram rate limit ({wait_s}s)",
                        retryable=True,
                        retry_delay_seconds=wait_s,
                        count_attempt=False,
                    )
                    log.warning(
                        "Telegram flood limit hit; rescheduled %s in %.0fs.",
                        task["full_name"],
                        wait_s,
                    )
                    break
                else:
                    delay = backoff_delay(int(task["attempts"]) + 1, base=30.0, max_delay=3600.0)
                    new_status = self.db.fail_task(
                        tid,
                        gid,
                        "delivery",
                        error=res.error or "Telegram delivery failed.",
                        retryable=res.retryable,
                        retry_delay_seconds=delay,
                    )
                    failed += 1
                    log.warning(
                        "Delivery failed for %s (status=%s): %s",
                        task["full_name"],
                        new_status,
                        res.error,
                    )
                    if res.http_status in {401, 403}:
                        break
        finally:
            if owns_bot:
                bot.close()
        return delivered, failed, uncertain

    def _schedule_next_scan(self) -> str:
        interval = self.compute_effective_interval()
        nxt = to_iso(utc_now() + timedelta(seconds=interval)) or utc_now_iso()
        self.db.set_state("next_scan_at", nxt)
        return nxt

    def _run_watchlist_sweep(self, *, deliver_alerts: bool = True) -> None:
        """Run optional watchlist monitoring separately from general discovery."""
        try:
            from repoflux.watchlist import WatchlistManager

            gh, owns_gh = self._make_github()
            try:
                mgr = WatchlistManager(self.config, self.db, github=gh)
                summary = mgr.scan(dry_run=False)
            finally:
                if owns_gh:
                    gh.close()
            if (
                deliver_alerts
                and summary.events
                and self.config.watchlist.get("notify_via_telegram", True)
                and self.config.telegram.get("enabled", True)
            ):
                chat_id = self.config.credentials.telegram_chat_id.strip()
                bot, owns_bot = self._make_telegram()
                if bot is not None and chat_id:
                    try:
                        lines = [f"RepoFlux Watchlist Update ({len(summary.events)} event(s)):"]
                        for ev in summary.events[:15]:
                            lines.append(f"- {ev['summary']}\n  {ev['url']}")
                        bot.send_text(chat_id, "\n".join(lines))
                        for ev in summary.events:
                            self.db.mark_watchlist_event_notified(ev["event_key"])
                    finally:
                        if owns_bot:
                            bot.close()
        except Exception as exc:
            log.warning("Watchlist sweep failed: %s", redact_text(str(exc)))

    def _maybe_run_fluxguard(self, service_status_provider: Any = None) -> None:
        if not self.config.health.get("enabled", True):
            return
        interval = int(self.config.health.get("check_interval_seconds", 900))
        last_ts = float(getattr(self, "_last_health_check_ts", 0.0))
        if last_ts and (time.monotonic() - last_ts) < interval:
            return
        self._last_health_check_ts = time.monotonic()
        try:
            from repoflux.fluxguard import FluxGuard

            fg = FluxGuard(self.config, self.db)
            svc = service_status_provider() if service_status_provider else None

            def _send_alert(msg: str) -> None:
                chat_id = self.config.credentials.telegram_chat_id.strip()
                bot, owns_bot = self._make_telegram()
                if bot is not None and chat_id:
                    try:
                        bot.send_text(chat_id, msg)
                    finally:
                        if owns_bot:
                            bot.close()

            fg.inspect(
                deep=False,
                service_status=svc,
                attempt_recovery=bool(self.config.health.get("automatic_recovery", True)),
                screenshot_engine=self.screenshot_engine,
                on_alert=_send_alert if self.config.telegram.get("health_alerts", False) else None,
            )
        except Exception as exc:
            log.debug("FluxGuard periodic check failed: %s", redact_text(str(exc)))

    def _maybe_send_daily_report(self) -> None:
        if not self.config.telegram.get("daily_reports", False):
            return
        if not self.config.telegram.get("enabled", True):
            return
        now = utc_now()
        target_hour = int(self.config.telegram.get("daily_report_hour", 21))
        if now.hour < target_hour:
            return
        today = now.strftime("%Y-%m-%d")
        if self.db.get_state("last_daily_report_date") == today:
            return
        chat_id = self.config.credentials.telegram_chat_id.strip()
        bot, owns_bot = self._make_telegram()
        if bot is None or not chat_id:
            return
        try:
            from repoflux.exports import build_daily_report

            report = build_daily_report(
                self.db,
                mode=str(self.config.discovery.get("mode", "balanced")),
                storage_usage=self.storage.get_usage(),
            )
            bot.send_text(chat_id, report)
            self.db.set_state("last_daily_report_date", today)
        except Exception as exc:
            log.warning("Failed sending daily report: %s", redact_text(str(exc)))
        finally:
            if owns_bot:
                bot.close()

    def _maybe_check_updates(self) -> None:
        if not self.config.updates.get("automatic_check", True):
            return
        interval = int(self.config.updates.get("check_interval_seconds", 86400))
        if (
            self._last_update_check_ts
            and (time.monotonic() - self._last_update_check_ts) < interval
        ):
            return
        self._last_update_check_ts = time.monotonic()
        try:
            updater = UpdateManager(self.config, self.config_manager, self.db)
            check = updater.check_for_update(persist=True)
            if check.update_available:
                log.info(
                    "New RepoFlux release available: v%s (installed v%s).",
                    check.latest_version,
                    check.current_version,
                )
                if self.config.updates.get("automatic_install", False):
                    log.info("automatic_install is enabled; attempting verified update.")
                    updater.apply_update(allow_unsigned=False)
        except Exception as exc:
            log.warning("Periodic update check failed: %s", redact_text(str(exc)))

    def _poll_telegram_commands(self, handler: TelegramCommandHandler) -> None:
        if not self.config.telegram.get("remote_commands", False):
            return
        bot, owns_bot = self._make_telegram()
        if bot is None:
            return
        try:
            handler.poll_once(bot, timeout=1)
        except Exception as exc:
            log.debug("Telegram command poll skipped: %s", redact_text(str(exc)))
        finally:
            if owns_bot:
                bot.close()

    def run_forever(
        self,
        stop_event: threading.Event,
        *,
        skip_initial_scan: bool = False,
        service_status_provider: Any = None,
    ) -> None:
        """Run the low-power event-driven scheduling loop until *stop_event* is set."""
        self.db.recover_stale_tasks(int(self.config.database.get("stale_task_seconds", 600)))
        self.db.set_state("service_started_at", utc_now_iso())

        cmd_handler = TelegramCommandHandler(
            self.config,
            self.config_manager,
            self.db,
            on_scan_requested=self.wake_event.set,
            on_config_changed=lambda _cfg: self.reload_config(),
            status_provider=(
                lambda: collect_status_snapshot(
                    self.config,
                    self.db,
                    service_status=service_status_provider() if service_status_provider else None,
                )
            ),
            health_provider=lambda: run_doctor(self.config, self.db, deep=False),
            update_checker=lambda: (
                UpdateManager(self.config, self.config_manager, self.db)
                .check_for_update()
                .to_dict()
            ),
        )

        # Recover any interrupted software update on startup.
        try:
            rec = UpdateManager(
                self.config, self.config_manager, self.db
            ).recover_interrupted_update()
            if rec:
                log.warning("Startup update recovery: %s", rec)
        except Exception as exc:
            log.warning("Startup update recovery error: %s", exc)

        paused = self.db.get_state("paused", "false") == "true"
        immediate = (
            bool(self.config.service.get("immediate_initial_scan", True)) and not skip_initial_scan
        )
        if immediate and not paused and self.config.discovery.get("enabled", True):
            self.run_scan(trigger="startup")
            self._schedule_next_scan()
        elif not self.db.get_state("next_scan_at"):
            self._schedule_next_scan()

        try:
            while not stop_event.is_set():
                self.wake_event.clear()
                if hasattr(self.db, "set_scheduler_state"):
                    self.db.set_scheduler_state("heartbeat_at", utc_now_iso())
                paused = self.db.get_state("paused", "false") == "true"

                pending_req = self.db.get_state("pending_scan_request")
                if pending_req:
                    self.db.delete_state("pending_scan_request")
                    self.run_scan(trigger=str(pending_req))
                    if not paused:
                        self._schedule_next_scan()

                now = utc_now()
                next_scan_dt = parse_iso(self.db.get_state("next_scan_at"))
                if (
                    not paused
                    and self.config.discovery.get("enabled", True)
                    and (next_scan_dt is None or now >= next_scan_dt)
                ):
                    self.run_scan(trigger="scheduled")
                    self._schedule_next_scan()
                else:
                    # Drain any due retry tasks between scheduled scans when online.
                    due_iso = self.db.next_due_task_time()
                    due_dt = parse_iso(due_iso)
                    if due_dt is not None and due_dt <= utc_now() and self._check_online():
                        if self.config.screenshot.get("enabled", True):
                            self.process_screenshot_queue()
                        if self.config.telegram.get("enabled", True):
                            self.process_delivery_queue()

                self._maybe_check_updates()
                self._maybe_run_fluxguard(service_status_provider=service_status_provider)
                self._maybe_send_daily_report()
                self._poll_telegram_commands(cmd_handler)

                sleep_seconds = self._compute_sleep_seconds()
                # Sleep on an event instead of busy-looping; combine stop and wake signals.
                self._wait_interruptible(stop_event, sleep_seconds)
        finally:
            if hasattr(self.screenshot_engine, "close"):
                try:
                    self.screenshot_engine.close()
                except Exception as exc:
                    log.debug("Failed closing screenshot engine on shutdown: %s", exc)
            self.db.delete_state("service_started_at")

    def _compute_sleep_seconds(self) -> float:
        now = utc_now()
        cap = 30.0
        if self.config.telegram.get("remote_commands", False):
            cap = min(cap, float(self.config.telegram.get("polling_interval_seconds", 5)))
        candidates = [cap]
        next_scan = parse_iso(self.db.get_state("next_scan_at"))
        if next_scan is not None:
            candidates.append(max(1.0, (next_scan - now).total_seconds()))
        due = parse_iso(self.db.next_due_task_time())
        if due is not None:
            candidates.append(max(1.0, (due - now).total_seconds()))
        return max(0.5, min(candidates))

    def _wait_interruptible(self, stop_event: threading.Event, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while not stop_event.is_set() and not self.wake_event.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            stop_event.wait(timeout=min(remaining, 1.0))
