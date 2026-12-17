"""FluxGuard — automatic health monitoring, incident logging, and safe recovery.

Monitors process state, GitHub/Telegram connectivity, browser availability, SQLite
integrity, queue processing, scheduler responsiveness, storage, and crash events.
Applies bounded recovery with restart caps to prevent loops.
``doctor --fix`` executes only documented, safe repairs (never silently deletes data).
"""

from __future__ import annotations

import os
import shutil
import stat
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from repoflux.config import RepoFluxConfig
from repoflux.database import Database
from repoflux.health import run_doctor
from repoflux.logger import get_logger
from repoflux.security import has_insecure_permissions, redact_text
from repoflux.storage import StorageManager
from repoflux.utils import is_pid_running, parse_iso, to_iso, utc_now

log = get_logger("fluxguard")


@dataclass
class FluxGuardReport:
    """Outcome of a single FluxGuard inspection (and optional controlled recovery)."""

    overall: str  # "ok" | "warn" | "fail"
    checks: list[dict[str, Any]] = field(default_factory=list)
    incidents_recorded: int = 0
    recoveries_attempted: list[dict[str, Any]] = field(default_factory=list)
    scheduler_responsive: bool = True
    low_storage: bool = False
    recent_events: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "overall": self.overall,
            "scheduler_responsive": self.scheduler_responsive,
            "low_storage": self.low_storage,
            "incidents_recorded": self.incidents_recorded,
            "recoveries_attempted": self.recoveries_attempted,
            "checks": self.checks,
            "recent_events": self.recent_events,
        }


class FluxGuard:
    """Automatic health monitor and bounded self-recovery controller."""

    def __init__(self, config: RepoFluxConfig, db: Database) -> None:
        self.config = config
        self.db = db
        self.storage = StorageManager(config, db)

    def _recoveries_in_last_hour(self) -> int:
        if not hasattr(self.db, "count_recent_recoveries"):
            return 0
        cutoff = to_iso(utc_now() - timedelta(hours=1)) or ""
        return int(self.db.count_recent_recoveries(cutoff))

    def _can_recover(self) -> bool:
        if not self.config.health.get("automatic_recovery", True):
            return False
        cap = int(self.config.health.get("max_recoveries_per_hour", 5))
        return self._recoveries_in_last_hour() < cap

    def record_incident(
        self,
        component: str,
        severity: str,
        message: str,
        *,
        recovery_action: str | None = None,
        recovery_succeeded: bool | None = None,
    ) -> None:
        if hasattr(self.db, "record_health_event"):
            self.db.record_health_event(
                component=component,
                severity=severity,
                message=redact_text(message)[:800],
                recovery_action=recovery_action,
                recovery_succeeded=recovery_succeeded,
            )

    def check_scheduler_responsiveness(
        self, service_status: dict[str, Any] | None = None
    ) -> tuple[bool, str]:
        """Verify the running scheduler heartbeat is fresh when the service is active."""
        if not service_status or not service_status.get("running"):
            return True, "Service not running"
        hb_raw = (
            self.db.get_scheduler_state("heartbeat_at")
            if hasattr(self.db, "get_scheduler_state")
            else self.db.get_state("scheduler_heartbeat_at")
        )
        if not hb_raw:
            started = parse_iso(
                service_status.get("started_at") or self.db.get_state("service_started_at")
            )
            if started and (utc_now() - started).total_seconds() < 120:
                return True, "Service starting up"
            return False, "No scheduler heartbeat recorded while service is running"
        hb_dt = parse_iso(str(hb_raw))
        if hb_dt is None:
            return False, "Unparseable scheduler heartbeat timestamp"
        stall_sec = int(self.config.health.get("scheduler_stall_seconds", 1800))
        age = (utc_now() - hb_dt).total_seconds()
        if age > stall_sec:
            return False, f"Scheduler heartbeat stalled ({int(age)}s ago, limit {stall_sec}s)"
        return True, f"Heartbeat {int(age)}s ago"

    def inspect(
        self,
        *,
        deep: bool = False,
        service_status: dict[str, Any] | None = None,
        attempt_recovery: bool = False,
        screenshot_engine: Any | None = None,
        on_restart_service: Any | None = None,
        on_alert: Any | None = None,
    ) -> FluxGuardReport:
        """Run health checks, log incidents, and optionally perform bounded recovery."""
        doc = run_doctor(self.config, self.db, deep=deep, service_status=service_status)
        checks = list(doc.get("checks", []))

        sched_ok, sched_msg = self.check_scheduler_responsiveness(service_status)
        checks.append(
            {
                "name": "Scheduler Responsiveness",
                "status": "ok" if sched_ok else "fail",
                "message": sched_msg,
                "details": {},
            }
        )

        alert_mb = int(self.config.storage.get("low_storage_alert_mb", 300))
        _, free_b = self.storage.has_sufficient_disk_space(min_free_mb=0)
        low_storage = free_b < alert_mb * 1024 * 1024
        if low_storage:
            checks.append(
                {
                    "name": "Low Storage Alert",
                    "status": "warn",
                    "message": (
                        f"Free disk space ({free_b // (1024 * 1024)} MiB) is below "
                        f"alert threshold ({alert_mb} MiB)."
                    ),
                    "details": {},
                }
            )

        incidents = 0
        recoveries: list[dict[str, Any]] = []
        alerts: list[str] = []

        for chk in checks:
            st = chk.get("status", "ok")
            if st == "fail":
                self.record_incident(chk["name"], "error", chk["message"])
                incidents += 1
                alerts.append(f"[ERROR] {chk['name']}: {chk['message']}")
            elif st == "warn" and chk["name"] in {"Low Storage Alert", "Disk Space", "Task Queue"}:
                self.record_incident(chk["name"], "warning", chk["message"])
                incidents += 1

        if attempt_recovery and self._can_recover():
            from repoflux.capture.capture_resume import recover_interrupted_captures
            from repoflux.packaging.zip_builder import ZipBuilder

            stale_sec = int(self.config.database.get("stale_task_seconds", 600))
            rec = self.db.recover_stale_tasks(stale_sec)
            cap_rec = recover_interrupted_captures(self.db, stale_seconds=max(stale_sec, 600))
            if cap_rec.get("interrupted_jobs_recovered"):
                rec["interrupted_captures"] = cap_rec["interrupted_jobs_recovered"]
            orphan_zips = ZipBuilder(self.config, db=self.db).cleanup_incomplete_temp_archives()
            if orphan_zips:
                recoveries.append(
                    {
                        "component": "Packaging",
                        "action": "cleanup_temp_archives",
                        "removed": orphan_zips,
                        "ok": True,
                    }
                )
            if any(rec.values()):
                recoveries.append(
                    {
                        "component": "Task Queue",
                        "action": "recover_stale_tasks",
                        "result": rec,
                        "ok": True,
                    }
                )
                self.record_incident(
                    "Task Queue",
                    "info",
                    f"Recovered stale tasks: {rec}",
                    recovery_action="recover_stale_tasks",
                    recovery_succeeded=True,
                )

            if screenshot_engine is not None and hasattr(screenshot_engine, "reset_browser"):
                browser_failed = any(
                    c["name"].startswith("Browser") and c["status"] == "fail" for c in checks
                )
                if browser_failed and self._can_recover():
                    try:
                        screenshot_engine.reset_browser()
                        recoveries.append(
                            {"component": "Browser", "action": "reset_browser", "ok": True}
                        )
                        self.record_incident(
                            "Browser",
                            "warning",
                            "Recycled pooled Chromium process after failure.",
                            recovery_action="reset_browser",
                            recovery_succeeded=True,
                        )
                    except Exception as exc:
                        recoveries.append(
                            {
                                "component": "Browser",
                                "action": "reset_browser",
                                "ok": False,
                                "error": str(exc),
                            }
                        )
                        self.record_incident(
                            "Browser",
                            "error",
                            f"Failed resetting browser: {exc}",
                            recovery_action="reset_browser",
                            recovery_succeeded=False,
                        )

            if low_storage and self._can_recover():
                cnt, freed = self.storage.cleanup_temp_files(dry_run=False)
                if cnt > 0:
                    recoveries.append(
                        {
                            "component": "Storage",
                            "action": "cleanup_temp",
                            "removed": cnt,
                            "bytes_freed": freed,
                            "ok": True,
                        }
                    )
                    self.record_incident(
                        "Storage",
                        "info",
                        f"Cleaned {cnt} stale temp items ({freed} bytes) during low-storage recovery.",
                        recovery_action="cleanup_temp",
                        recovery_succeeded=True,
                    )

            if not sched_ok and on_restart_service is not None and self._can_recover():
                try:
                    on_restart_service()
                    recoveries.append(
                        {"component": "Service", "action": "restart_supervisor", "ok": True}
                    )
                    self.record_incident(
                        "Service",
                        "warning",
                        "Restarted stalled scheduler service via supervisor.",
                        recovery_action="restart_supervisor",
                        recovery_succeeded=True,
                    )
                except Exception as exc:
                    recoveries.append(
                        {
                            "component": "Service",
                            "action": "restart_supervisor",
                            "ok": False,
                            "error": str(exc),
                        }
                    )
                    self.record_incident(
                        "Service",
                        "error",
                        f"Failed restarting stalled service: {exc}",
                        recovery_action="restart_supervisor",
                        recovery_succeeded=False,
                    )

        if alerts and on_alert is not None and self.config.telegram.get("health_alerts", False):
            try:
                on_alert("RepoFlux FluxGuard Health Alert:\n" + "\n".join(alerts[:10]))
            except Exception as exc:
                log.debug("Could not dispatch Telegram health alert: %s", redact_text(str(exc)))

        statuses = {c["status"] for c in checks}
        overall = "fail" if "fail" in statuses else ("warn" if "warn" in statuses else "ok")
        recent = (
            self.db.list_health_events(limit=15) if hasattr(self.db, "list_health_events") else []
        )
        return FluxGuardReport(
            overall=overall,
            checks=checks,
            incidents_recorded=incidents,
            recoveries_attempted=recoveries,
            scheduler_responsive=sched_ok,
            low_storage=low_storage,
            recent_events=recent,
        )

    def run_safe_fixes(self, *, yes: bool = False) -> list[dict[str, Any]]:
        """Execute only documented, non-destructive repairs for ``repoflux doctor --fix``.

        Never deletes user repositories, screenshots, database history, or credentials.
        """
        actions: list[dict[str, Any]] = []

        self.config.paths.ensure_dirs()
        for d in (
            self.config.paths.home,
            self.config.paths.config_dir,
            self.config.paths.data_dir,
            self.config.paths.logs_dir,
            self.config.paths.backups_dir,
            self.config.paths.tmp_dir,
            self.config.paths.run_dir,
        ):
            if has_insecure_permissions(d):
                try:
                    os.chmod(d, 0o700)
                    actions.append({"action": f"chmod 0700 {d}", "status": "fixed"})
                except OSError as exc:
                    actions.append({"action": f"chmod 0700 {d}", "status": f"failed: {exc}"})

        for fp in (
            self.config.paths.env_file,
            self.config.paths.config_file,
            self.config.paths.categories_file,
            self.config.paths.db_file,
        ):
            if fp.is_file() and (stat.S_IMODE(fp.stat().st_mode) & 0o077):
                try:
                    os.chmod(fp, 0o600)
                    actions.append({"action": f"chmod 0600 {fp}", "status": "fixed"})
                except OSError as exc:
                    actions.append({"action": f"chmod 0600 {fp}", "status": f"failed: {exc}"})

        for pf in (self.config.paths.pid_file, self.config.paths.supervisor_pid_file):
            if pf.is_file():
                raw = pf.read_text(encoding="ascii", errors="ignore").strip()
                pid = int(raw) if raw.isdigit() else None
                if not is_pid_running(pid):
                    pf.unlink(missing_ok=True)
                    actions.append(
                        {"action": f"removed stale PID file {pf.name}", "status": "fixed"}
                    )

        rec = self.db.recover_stale_tasks(int(self.config.database.get("stale_task_seconds", 600)))
        if any(rec.values()):
            actions.append({"action": f"recovered stale tasks ({rec})", "status": "fixed"})

        purged = self.db.purge_expired_http_cache()
        if purged > 0:
            actions.append(
                {"action": f"purged {purged} expired HTTP cache row(s)", "status": "fixed"}
            )

        if yes:
            cnt, freed = self.storage.cleanup_temp_files(dry_run=False)
            if cnt > 0:
                actions.append(
                    {
                        "action": f"removed {cnt} stale temp item(s) ({freed} bytes)",
                        "status": "fixed",
                    }
                )
        else:
            cnt, freed = self.storage.cleanup_temp_files(dry_run=True)
            if cnt > 0:
                actions.append(
                    {
                        "action": (
                            f"found {cnt} stale temp item(s) ({freed} bytes); "
                            "re-run with --yes to delete"
                        ),
                        "status": "skipped",
                    }
                )

        ok, detail = self.db.check_integrity()
        actions.append(
            {
                "action": "SQLite integrity check",
                "status": "ok" if ok else f"fail ({detail}) — restore from a verified backup",
            }
        )

        if yes and self.config.paths.tmp_dir.is_dir():
            for entry in list(self.config.paths.tmp_dir.glob("repoflux-shot-*")):
                if entry.is_dir():
                    shutil.rmtree(entry, ignore_errors=True)
                    actions.append(
                        {
                            "action": f"removed orphan browser temp dir {entry.name}",
                            "status": "fixed",
                        }
                    )

        for act in actions:
            if act["status"] == "fixed":
                self.record_incident(
                    "doctor --fix",
                    "info",
                    act["action"],
                    recovery_action="doctor_fix",
                    recovery_succeeded=True,
                )
        return actions
