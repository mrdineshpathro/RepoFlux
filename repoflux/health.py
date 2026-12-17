"""Health diagnostics (``repoflux doctor``) and live status snapshots."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from repoflux import get_version
from repoflux.config import RepoFluxConfig
from repoflux.database import Database
from repoflux.github_api import GitHubAPIError, GitHubClient
from repoflux.screenshot import detect_browser, resolve_remote_cdp_ws_url
from repoflux.security import has_insecure_permissions, redact_text
from repoflux.storage import StorageManager
from repoflux.telegram_bot import TelegramBot, TelegramError
from repoflux.utils import check_internet_connectivity, detect_platform, format_bytes, is_termux


@dataclass(frozen=True)
class HealthCheck:
    """Single diagnostic check result."""

    name: str
    status: str  # "ok" | "warn" | "fail"
    message: str
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "status": self.status,
            "message": self.message,
            "details": self.details,
        }


def run_doctor(
    config: RepoFluxConfig,
    db: Database,
    *,
    deep: bool = True,
    service_status: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run diagnostic checks across platform, config, DB, storage, browser, and APIs."""
    checks: list[HealthCheck] = []
    plat = detect_platform()
    checks.append(
        HealthCheck(
            name="Platform",
            status="ok",
            message=f"{plat['distro']} ({plat['arch']}), Python {plat['python_version']}",
            details=plat,
        )
    )

    # Runtime directories & permissions.
    if config.paths.home.is_dir():
        if has_insecure_permissions(config.paths.home):
            checks.append(
                HealthCheck(
                    name="Runtime Directory",
                    status="warn",
                    message=f"{config.paths.home} has group/other permissions; restrict to 0700.",
                )
            )
        else:
            checks.append(
                HealthCheck(
                    name="Runtime Directory",
                    status="ok",
                    message=str(config.paths.home),
                )
            )
    else:
        checks.append(
            HealthCheck(
                name="Runtime Directory",
                status="warn",
                message=f"{config.paths.home} not initialized yet (run `repoflux setup`).",
            )
        )

    # .env permissions & credentials presence.
    env_file = config.paths.env_file
    if not env_file.is_file():
        checks.append(
            HealthCheck(
                name="Credentials (.env)",
                status="warn",
                message="Private .env file not found; run `repoflux setup`.",
            )
        )
    elif has_insecure_permissions(env_file):
        checks.append(
            HealthCheck(
                name="Credentials (.env)",
                status="fail",
                message=f"{env_file} is readable by group/others; run `chmod 600`.",
            )
        )
    else:
        missing = []
        if not config.active_github_token():
            missing.append("GITHUB_TOKEN (unauthenticated mode has low rate limits)")
        if config.telegram.get("enabled") and not config.credentials.telegram_bot_token:
            missing.append("TELEGRAM_BOT_TOKEN")
        if config.telegram.get("enabled") and not config.credentials.telegram_chat_id:
            missing.append("TELEGRAM_CHAT_ID")
        if missing:
            checks.append(
                HealthCheck(
                    name="Credentials (.env)",
                    status="warn",
                    message="Missing: " + ", ".join(missing),
                )
            )
        else:
            checks.append(
                HealthCheck(
                    name="Credentials (.env)",
                    status="ok",
                    message="Present with private permissions (0600).",
                )
            )

    # Database integrity.
    ok_db, detail_db = db.check_integrity()
    checks.append(
        HealthCheck(
            name="SQLite Database",
            status="ok" if ok_db else "fail",
            message=f"schema v{db.schema_version()}, integrity: {detail_db}",
        )
    )

    # Disk space.
    storage = StorageManager(config, db)
    disk_ok, free_b = storage.has_sufficient_disk_space()
    min_mb = int(config.storage.get("min_free_disk_mb", 150))
    if free_b < 50 * 1024 * 1024:
        disk_status = "fail"
    elif not disk_ok:
        disk_status = "warn"
    else:
        disk_status = "ok"
    checks.append(
        HealthCheck(
            name="Disk Space",
            status=disk_status,
            message=f"{format_bytes(free_b)} free (minimum configured: {min_mb} MiB)",
        )
    )

    # Categories.
    enabled_cats = config.categories_registry.load_enabled()
    checks.append(
        HealthCheck(
            name="Categories",
            status="ok" if enabled_cats else "warn",
            message=f"{len(enabled_cats)} enabled",
        )
    )

    # Browser.
    backend = str(config.screenshot.get("backend", "auto")).lower()
    remote_url = config.screenshot.get("remote_url")
    if not config.screenshot.get("enabled"):
        checks.append(
            HealthCheck(name="Browser", status="warn", message="Screenshots disabled in config.")
        )
    else:
        binfo = detect_browser(config.screenshot.get("browser_executable"))
        if binfo.found and binfo.compatible:
            checks.append(
                HealthCheck(
                    name="Browser",
                    status="warn" if binfo.warnings else "ok",
                    message=f"{binfo.version} ({binfo.executable})",
                    details={"warnings": list(binfo.warnings)},
                )
            )
        elif remote_url:
            if deep:
                try:
                    resolve_remote_cdp_ws_url(str(remote_url), timeout=8.0)
                    checks.append(
                        HealthCheck(
                            name="Browser (Remote)",
                            status="ok",
                            message=f"Reachable at {remote_url}",
                        )
                    )
                except Exception as exc:
                    checks.append(
                        HealthCheck(
                            name="Browser (Remote)", status="fail", message=redact_text(str(exc))
                        )
                    )
            else:
                checks.append(
                    HealthCheck(
                        name="Browser (Remote)", status="ok", message=f"Configured: {remote_url}"
                    )
                )
        else:
            hint = (
                "pkg install x11-repo && pkg install chromium"
                if is_termux()
                else "sudo apt install chromium"
            )
            checks.append(
                HealthCheck(
                    name="Browser",
                    status="fail" if backend in {"auto", "cdp", "cli"} else "warn",
                    message=f"No compatible Chromium binary found. Install via `{hint}` or set screenshot.remote_url.",
                    details={"warnings": list(binfo.warnings)},
                )
            )

    # Queue health.
    stats = db.get_stats()
    q_status = "ok"
    if stats["uncertain_deliveries"] > 0 or stats["failed_operations"] > 0:
        q_status = "warn"
    checks.append(
        HealthCheck(
            name="Task Queue",
            status=q_status,
            message=(
                f"pending_screenshots={stats['pending_screenshots']}, "
                f"pending_deliveries={stats['pending_deliveries']}, "
                f"failed={stats['failed_operations']}, "
                f"uncertain={stats['uncertain_deliveries']}"
            ),
        )
    )

    # Service status.
    if service_status is not None:
        running = bool(service_status.get("running"))
        checks.append(
            HealthCheck(
                name="Background Service",
                status="ok" if running else "warn",
                message=f"Running (PID {service_status.get('pid')})" if running else "Not running",
            )
        )

    # Termux:Boot.
    if is_termux():
        boot_script = Path.home() / ".termux" / "boot" / "repoflux"
        checks.append(
            HealthCheck(
                name="Termux:Boot",
                status="ok" if boot_script.is_file() else "warn",
                message=f"Enabled ({boot_script})"
                if boot_script.is_file()
                else "Not enabled (run `repoflux enable-boot`).",
            )
        )

    # Network & APIs (when deep=True).
    if deep:
        online = check_internet_connectivity()
        checks.append(
            HealthCheck(
                name="Internet Connectivity",
                status="ok" if online else "fail",
                message="Reachable (api.github.com:443)"
                if online
                else "Unable to reach api.github.com:443",
            )
        )
        if online:
            try:
                with GitHubClient(
                    token=config.active_github_token(),
                    base_url=config.github["api_base_url"],
                    db=db,
                    timeout_seconds=15,
                    max_retries=1,
                ) as gh:
                    auth = gh.verify_authentication()
                    if auth["authenticated"]:
                        who = auth["login"] or auth["token_type"]
                        checks.append(
                            HealthCheck(
                                name="GitHub API",
                                status="ok",
                                message=f"Authenticated ({who}), core {auth['core_remaining']}/{auth['core_limit']}, search {auth['search_remaining']}/{auth['search_limit']}",
                            )
                        )
                    else:
                        checks.append(
                            HealthCheck(
                                name="GitHub API",
                                status="warn",
                                message=f"Unauthenticated, core {auth['core_remaining']}/{auth['core_limit']} (add GITHUB_TOKEN for higher limits).",
                            )
                        )
            except GitHubAPIError as exc:
                checks.append(HealthCheck(name="GitHub API", status="fail", message=str(exc)))

            if config.telegram.get("enabled") and config.credentials.telegram_bot_token:
                try:
                    with TelegramBot(
                        config.credentials.telegram_bot_token, timeout_seconds=15
                    ) as bot:
                        tg_res = bot.test_connection(config.credentials.telegram_chat_id or None)
                        uname = tg_res.get("bot_username") or "unknown"
                        chat_msg = "chat verified" if tg_res["chat_verified"] else "chat ID not set"
                        checks.append(
                            HealthCheck(
                                name="Telegram Bot",
                                status="ok" if tg_res["chat_verified"] else "warn",
                                message=f"@{uname} connected ({chat_msg})",
                            )
                        )
                except TelegramError as exc:
                    checks.append(HealthCheck(name="Telegram Bot", status="fail", message=str(exc)))
            elif config.telegram.get("enabled"):
                checks.append(
                    HealthCheck(
                        name="Telegram Bot", status="warn", message="Bot token not configured."
                    )
                )

    # Update verification readiness.
    req_sig = bool(config.updates.get("require_signature", True))
    key_path = config.updates.get("trusted_key_path")
    if req_sig and (not key_path or not Path(str(key_path)).expanduser().is_file()):
        checks.append(
            HealthCheck(
                name="Update Signature Key",
                status="warn",
                message="require_signature=true but no trusted public key configured yet (see docs/UPDATING.md).",
            )
        )
    else:
        checks.append(
            HealthCheck(
                name="Update Signature Key",
                status="ok",
                message=f"Configured ({key_path})"
                if key_path
                else "Signature check optional in config.",
            )
        )

    statuses = {c.status for c in checks}
    overall = "fail" if "fail" in statuses else ("warn" if "warn" in statuses else "ok")
    return {
        "version": get_version(),
        "overall": overall,
        "checks": [c.to_dict() for c in checks],
    }


def collect_status_snapshot(
    config: RepoFluxConfig,
    db: Database,
    *,
    service_status: dict[str, Any] | None = None,
    check_network: bool = False,
) -> dict[str, Any]:
    """Assemble the complete status snapshot for CLI, JSON output, and dashboard."""
    stats = db.get_stats()
    storage = StorageManager(config, db).get_usage()
    enabled_cats = config.categories_registry.load_enabled()
    binfo = detect_browser(config.screenshot.get("browser_executable"))
    remote_url = config.screenshot.get("remote_url")
    rate_limits = db.get_state_json("github_rate_limits") or {}
    update_info = db.get_state_json("last_update_check") or {}

    internet: str = "unchecked"
    active_gh_tok = config.active_github_token()
    github_status = "configured" if active_gh_tok else "unauthenticated"
    telegram_status = (
        "configured"
        if (config.credentials.telegram_bot_token and config.credentials.telegram_chat_id)
        else ("disabled" if not config.telegram.get("enabled") else "unconfigured")
    )

    if check_network:
        online = check_internet_connectivity()
        internet = "online" if online else "offline"
        if online:
            try:
                with GitHubClient(
                    token=active_gh_tok,
                    base_url=config.github["api_base_url"],
                    db=db,
                    timeout_seconds=10,
                    max_retries=0,
                ) as gh:
                    gh.get_rate_limit()
                    rate_limits = {k: v.to_dict() for k, v in gh.rate_limits.items()}
                    github_status = "connected" if active_gh_tok else "connected (anon)"
            except GitHubAPIError:
                github_status = "error"
            if config.telegram.get("enabled") and config.credentials.telegram_bot_token:
                try:
                    with TelegramBot(
                        config.credentials.telegram_bot_token, timeout_seconds=10
                    ) as bot:
                        bot.verify_bot()
                        telegram_status = "connected"
                except TelegramError:
                    telegram_status = "error"

    if not config.screenshot.get("enabled"):
        browser_status = "disabled"
    elif binfo.found and binfo.compatible:
        browser_status = f"ready ({binfo.version})"
    elif remote_url:
        browser_status = f"remote ({remote_url})"
    else:
        browser_status = "missing"

    paused = db.get_state("paused", "false") == "true"
    svc = service_status or {"running": False, "pid": None, "uptime_seconds": None}

    from repoflux import EDITION
    from repoflux.platform_env import get_battery_status, get_memory_status

    batt = get_battery_status()
    mem = get_memory_status()
    top_ranked = db.get_top_ranked(limit=5) if hasattr(db, "get_top_ranked") else []
    fastest = db.get_fastest_growing(limit=5) if hasattr(db, "get_fastest_growing") else []
    cur_cat = (
        db.get_scheduler_state("current_category") if hasattr(db, "get_scheduler_state") else None
    )
    last_run_meta = (
        db.get_scheduler_state("last_run_summary") if hasattr(db, "get_scheduler_state") else None
    )
    health_events = db.list_health_events(limit=5) if hasattr(db, "list_health_events") else []

    return {
        "version": get_version(),
        "edition": EDITION,
        "timezone": config.application.get("timezone", "UTC"),
        "service": {
            "running": bool(svc.get("running")),
            "paused": paused,
            "pid": svc.get("pid"),
            "uptime_seconds": svc.get("uptime_seconds"),
            "wake_lock": bool(config.service.get("wake_lock", True)),
            "mode": str(config.discovery.get("mode", "balanced")),
            "current_category": cur_cat,
        },
        "connectivity": {
            "internet": internet,
            "github": github_status,
            "github_profile": str(config.github.get("active_profile", "default")),
            "telegram": telegram_status,
            "telegram_inline_buttons": bool(config.telegram.get("inline_buttons", False)),
            "telegram_remote_commands": bool(config.telegram.get("remote_commands", False)),
            "telegram_health_alerts": bool(config.telegram.get("health_alerts", False)),
            "telegram_daily_reports": bool(config.telegram.get("daily_reports", False)),
            "delivery_mode": str(config.telegram.get("delivery_mode", "folder")),
            "browser": browser_status,
            "screenshot_preset": str(config.screenshot.get("preset", "default")),
            "capture_mode": str(config.screenshot.get("capture_mode", "combined")),
            "rate_limits": rate_limits,
        },
        "categories": {
            "enabled_count": len(enabled_cats),
            "enabled": [c.id for c in enabled_cats],
        },
        "stats": stats,
        "last_run": last_run_meta or {},
        "ranking": {
            "highest_viral": top_ranked[0] if top_ranked else None,
            "fastest_growing": fastest[0] if fastest else None,
            "top_ranked": [
                {
                    "full_name": r["full_name"],
                    "stars": r.get("stars", 0),
                    "viral_score": r.get("viral_score"),
                    "viral_tier": r.get("viral_tier"),
                    "velocity_label": r.get("velocity_label"),
                    "stars_per_day_measured": r.get("stars_per_day_measured"),
                }
                for r in top_ranked
            ],
        },
        "system": {
            "battery": batt.to_dict(),
            "memory": mem.to_dict(),
            "recent_health_events": health_events,
        },
        "schedule": {
            "mode": str(config.discovery.get("mode", "balanced")),
            "interval_seconds": int(config.discovery["scan_interval_seconds"]),
            "max_repositories_per_scan": int(config.discovery["max_repositories_per_scan"]),
            "max_daily_deliveries": int(config.discovery.get("max_daily_deliveries", 20)),
            "last_scan_at": db.get_state("last_scan_at"),
            "next_scan_at": db.get_state("next_scan_at"),
        },
        "storage": storage,
        "capture_pipeline": (
            db.get_capture_and_package_stats()
            if hasattr(db, "get_capture_and_package_stats")
            else {}
        ),
        "packaging": {
            "enabled": bool(config.packaging.get("enabled", True)),
            "format": str(config.packaging.get("format", "zip")),
            "max_archive_mb": int(config.packaging.get("max_archive_mb", 48)),
            "split_oversized": bool(config.packaging.get("split_oversized", True)),
            "recent": db.list_packages(limit=10) if hasattr(db, "list_packages") else [],
        },
        "update": {
            "channel": config.updates.get("channel", "stable"),
            "available": bool(update_info.get("update_available", False)),
            "latest_version": update_info.get("latest_version"),
            "checked_at": update_info.get("checked_at"),
        },
    }
