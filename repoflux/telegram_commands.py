"""Authorized-only Telegram remote management command handler.

Strictly forbids arbitrary shell execution and never exposes credentials or tokens.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from repoflux import APP_NAME, get_version
from repoflux.config import ConfigError, ConfigManager, RepoFluxConfig
from repoflux.database import Database
from repoflux.logger import get_logger
from repoflux.security import constant_time_equals, redact_text
from repoflux.storage import StorageManager
from repoflux.telegram_bot import TelegramBot
from repoflux.utils import format_bytes, format_duration, format_local_time, parse_duration_seconds

log = get_logger("telegram_commands")

SUPPORTED_COMMANDS = (
    "/start",
    "/help",
    "/status",
    "/scan",
    "/pause",
    "/resume",
    "/stats",
    "/latest",
    "/queue",
    "/categories",
    "/watchlist",
    "/favorites",
    "/blocklist",
    "/interval",
    "/limit",
    "/health",
    "/storage",
    "/capturemode",
    "/deliverymode",
    "/screenshots",
    "/packages",
    "/failed",
    "/retry",
    "/version",
    "/checkupdate",
    "/report",
)


class TelegramCommandHandler:
    """Dispatches allowlisted management commands from authorized Telegram users/chats."""

    def __init__(
        self,
        config: RepoFluxConfig,
        config_manager: ConfigManager,
        db: Database,
        *,
        on_scan_requested: Callable[[], None] | None = None,
        on_config_changed: Callable[[RepoFluxConfig], None] | None = None,
        status_provider: Callable[[], dict[str, Any]] | None = None,
        health_provider: Callable[[], dict[str, Any]] | None = None,
        update_checker: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self.config = config
        self.config_manager = config_manager
        self.db = db
        self.storage = StorageManager(config, db)
        self._on_scan_requested = on_scan_requested
        self._on_config_changed = on_config_changed
        self._status_provider = status_provider
        self._health_provider = health_provider
        self._update_checker = update_checker

    def is_authorized(self, message: dict[str, Any]) -> bool:
        """Verify both chat ID and sender user ID in constant time."""
        chat = message.get("chat") or {}
        sender = message.get("from") or {}
        chat_id = str(chat.get("id", "")).strip()
        chat_type = str(chat.get("type", "")).strip().lower()
        user_id = str(sender.get("id", "")).strip()
        if not chat_id or not user_id:
            return False
        if sender.get("is_bot"):
            return False

        allowed_chats = self.config.authorized_chat_ids()
        if not allowed_chats or not any(
            constant_time_equals(chat_id, allowed) for allowed in allowed_chats
        ):
            return False

        allowed_users = self.config.authorized_user_ids()
        if allowed_users:
            return any(constant_time_equals(user_id, allowed) for allowed in allowed_users)

        # In a 1:1 private chat, user_id equals chat_id. Group/channel chats require explicit user IDs.
        if chat_type == "private":
            return constant_time_equals(user_id, chat_id)
        return False

    def handle_update(self, update: dict[str, Any]) -> tuple[str, int | None, str] | None:
        """Process one Telegram update. Returns ``(chat_id, reply_to_id, reply_text)`` or ``None``."""
        message = update.get("message")
        if not isinstance(message, dict):
            return None
        text = str(message.get("text") or "").strip()
        if not text.startswith("/"):
            return None

        chat_id = str((message.get("chat") or {}).get("id", "")).strip()
        user_id = str((message.get("from") or {}).get("id", "")).strip()
        msg_id = message.get("message_id")

        if not self.is_authorized(message):
            log.warning(
                "Rejected unauthorized Telegram command from chat_id=%s user_id=%s",
                chat_id or "unknown",
                user_id or "unknown",
            )
            return None

        parts = text.split(maxsplit=1)
        raw_cmd = parts[0].lower()
        args = parts[1].strip() if len(parts) > 1 else ""
        if "@" in raw_cmd:
            cmd_name, mentioned_bot = raw_cmd.split("@", 1)
            expected_bot = self.config.credentials.telegram_bot_username.lower().lstrip("@")
            if expected_bot and mentioned_bot != expected_bot:
                return None
            raw_cmd = cmd_name

        reply = self.dispatch(raw_cmd, args)
        return chat_id, (int(msg_id) if msg_id is not None else None), redact_text(reply)

    def is_authorized_callback(self, callback_query: dict[str, Any]) -> bool:
        """Verify an inline button callback's sender user ID and originating chat ID."""
        sender = callback_query.get("from") or {}
        message = callback_query.get("message") or {}
        chat = message.get("chat") or {}
        synthetic = {"chat": chat, "from": sender}
        return self.is_authorized(synthetic)

    def handle_callback(
        self, callback_query: dict[str, Any]
    ) -> tuple[str, str, str | None, str | None] | None:
        """Process one callback_query.

        Returns ``(callback_query_id, toast_text, chat_id_for_reply, optional_reply_text)`` or ``None``.
        """
        cb_id = str(callback_query.get("id") or "").strip()
        if not cb_id:
            return None
        if not self.is_authorized_callback(callback_query):
            log.warning("Rejected unauthorized Telegram callback_query.")
            return cb_id, "Unauthorized.", None, None
        data = str(callback_query.get("data") or "").strip()
        chat_id = str(
            ((callback_query.get("message") or {}).get("chat") or {}).get("id", "")
        ).strip()

        if data == "rf:pause":
            self.db.set_state("paused", "true")
            return cb_id, "Discovery paused.", None, None
        if data == "rf:status":
            return cb_id, "Status sent.", chat_id or None, redact_text(self._cmd_status(""))
        if data.startswith(("rf:fav:", "rf:watch:", "rf:block:")):
            _, action, raw_gid = data.split(":", 2)
            if not raw_gid.isdigit():
                return cb_id, "Invalid repository ID.", None, None
            gid = int(raw_gid)
            repo = self.db.get_repository(gid)
            if repo is None:
                return cb_id, f"Repository {gid} not found.", None, None
            if action == "fav":
                self.db.add_favorite(gid, repo["full_name"], repo["url"])
                return cb_id, f"Saved {repo['full_name']} to favorites.", None, None
            if action == "watch":
                self.db.add_watchlist_entry("repository", repo["full_name"])
                return cb_id, f"Added {repo['full_name']} to watchlist.", None, None
            if action == "block":
                self.db.add_blocklist_entry(
                    "repository", repo["full_name"], list_kind="block", reason="telegram_button"
                )
                self.db.add_blocklist_entry(
                    "github_id", str(gid), list_kind="block", reason="telegram_button"
                )
                return cb_id, f"Blocked {repo['full_name']}.", None, None
        return cb_id, "Unsupported action.", None, None

    def poll_once(self, bot: TelegramBot, *, timeout: int = 5) -> int:
        """Poll Telegram once, deduplicate updates, advance offset, and reply."""
        raw_offset = self.db.get_state("telegram_update_offset")
        offset = int(raw_offset) if raw_offset and str(raw_offset).isdigit() else None
        include_cb = bool(self.config.telegram.get("inline_buttons", False))
        try:
            updates = bot.get_updates(
                offset=offset, timeout=timeout, limit=20, include_callbacks=include_cb
            )
        except TypeError:
            updates = bot.get_updates(offset=offset, timeout=timeout, limit=20)
        handled = 0
        for upd in updates:
            uid = upd.get("update_id")
            if uid is not None:
                self.db.set_state("telegram_update_offset", str(int(uid) + 1))
                kind = "callback_query" if "callback_query" in upd else "message"
                if hasattr(self.db, "is_telegram_update_processed"):
                    if self.db.is_telegram_update_processed(int(uid)):
                        continue
                    self.db.mark_telegram_update_processed(int(uid), kind=kind)
            cb = upd.get("callback_query")
            if isinstance(cb, dict):
                cb_res = self.handle_callback(cb)
                if cb_res is not None:
                    cb_id, toast, chat_id, reply_text = cb_res
                    if hasattr(bot, "answer_callback_query"):
                        bot.answer_callback_query(cb_id, text=toast)
                    if chat_id and reply_text:
                        bot.send_text(chat_id, reply_text)
                    handled += 1
                continue
            result = self.handle_update(upd)
            if result is not None:
                chat_id, reply_to, reply_text = result
                bot.send_text(chat_id, reply_text, reply_to_message_id=reply_to)
                handled += 1
        return handled

    def dispatch(self, command: str, args: str = "") -> str:
        """Execute an already-authorized command and return plain-text response."""
        handlers: dict[str, Callable[[str], str]] = {
            "/start": self._cmd_start,
            "/help": self._cmd_help,
            "/status": self._cmd_status,
            "/scan": self._cmd_scan,
            "/pause": self._cmd_pause,
            "/resume": self._cmd_resume,
            "/stats": self._cmd_stats,
            "/latest": self._cmd_latest,
            "/categories": self._cmd_categories,
            "/watchlist": self._cmd_watchlist,
            "/favorites": self._cmd_favorites,
            "/blocklist": self._cmd_blocklist,
            "/interval": self._cmd_interval,
            "/limit": self._cmd_limit,
            "/queue": self._cmd_queue,
            "/health": self._cmd_health,
            "/storage": self._cmd_storage,
            "/capturemode": self._cmd_capturemode,
            "/deliverymode": self._cmd_deliverymode,
            "/screenshots": self._cmd_screenshots,
            "/packages": self._cmd_packages,
            "/failed": self._cmd_failed,
            "/retry": self._cmd_retry,
            "/version": self._cmd_version,
            "/checkupdate": self._cmd_checkupdate,
            "/report": self._cmd_report,
        }
        fn = handlers.get(command)
        if fn is None:
            return f"Unknown command: {command}\nSend /help to list supported commands."
        try:
            return fn(args)
        except Exception as exc:
            log.error("Error executing Telegram command %s: %s", command, redact_text(str(exc)))
            return f"Command failed: {redact_text(str(exc))}"

    def _tz(self) -> str:
        return str(self.config.application.get("timezone", "UTC"))

    def _cmd_start(self, _args: str) -> str:
        return (
            f"{APP_NAME} v{get_version()} remote control is active.\n"
            "Authorized chat verified.\n"
            "Send /help to view available commands."
        )

    def _cmd_help(self, _args: str) -> str:
        return "\n".join(
            [
                f"{APP_NAME} v{get_version()} Commands:",
                "/status - Application, mode, and schedule status",
                "/scan - Request an immediate scan",
                "/pause - Pause scheduled discovery",
                "/resume - Resume scheduled discovery",
                "/stats - Discovery and delivery statistics",
                "/latest - Last delivered repository",
                "/queue - Pending, failed, and uncertain queue counts",
                "/categories - Enabled discovery categories",
                "/watchlist [list|add <type> <target>|remove <type> <target>] - Manage watchlist",
                "/favorites [list] - View saved favorite repositories",
                "/blocklist [list|add <type> <value>|remove <type> <value>] - Manage blocklist",
                "/interval [value] - View or set scan interval (e.g. 6h, 30m, 21600)",
                "/limit [1-50] - View or set max repositories per scan",
                "/health - Service & FluxGuard health summary",
                "/storage - Storage and disk usage",
                "/capturemode [full|vertical|combined|readme|extended] - View/set capture mode",
                "/deliverymode [folder|screenshots|full|complete|preview] - View/set delivery mode",
                "/screenshots - Recent capture jobs & screenshot counts",
                "/packages - Recent verified repository ZIP packages",
                "/failed - List failed or uncertain capture/delivery items",
                "/retry <github_id|all> - Requeue failed items for retry",
                "/version - Installed version",
                "/checkupdate - Check official GitHub Releases",
                "/report - Generate a concise daily summary report",
            ]
        )

    def _cmd_watchlist(self, args: str) -> str:
        parts = args.split()
        if not parts or parts[0].lower() == "list":
            rows = self.db.list_watchlist()
            if not rows:
                return "Watchlist is empty. Use `/watchlist add developer <user>`."
            lines = [f"Watchlist ({len(rows)}):"]
            for r in rows[:25]:
                lines.append(
                    f"- [{r['entry_type']}] {r['target']} (releases={'on' if r.get('notify_releases') else 'off'})"
                )
            return "\n".join(lines)
        action = parts[0].lower()
        if action in {"add", "remove"} and len(parts) >= 3:
            from repoflux.watchlist import WatchlistError, normalize_watchlist_entry

            try:
                etype, target = normalize_watchlist_entry(parts[1], " ".join(parts[2:]))
            except WatchlistError as exc:
                return str(exc)
            if action == "add":
                self.db.add_watchlist_entry(etype, target)
                return f"Added {etype}:{target} to watchlist."
            removed = self.db.remove_watchlist_entry(etype, target)
            return (
                f"Removed {etype}:{target} from watchlist."
                if removed
                else f"Not found: {etype}:{target}."
            )
        return "Usage: /watchlist [list | add <type> <target> | remove <type> <target>]"

    def _cmd_favorites(self, _args: str) -> str:
        rows = self.db.list_favorites(limit=25)
        if not rows:
            return "No favorite repositories saved yet."
        lines = [f"Favorites ({len(rows)}):"]
        for r in rows:
            vs = f" | VS {float(r['viral_score']):.1f}" if r.get("viral_score") is not None else ""
            lines.append(f"- {r['full_name']}{vs}\n  {r['url']}")
        return "\n".join(lines)

    def _cmd_blocklist(self, args: str) -> str:
        parts = args.split()
        if not parts or parts[0].lower() == "list":
            rows = self.db.list_blocklist(list_kind="block")
            if not rows:
                return "Blocklist is empty."
            lines = [f"Blocklist ({len(rows)}):"]
            for r in rows[:25]:
                lines.append(f"- [{r['entry_type']}] {r['value']}")
            return "\n".join(lines)
        action = parts[0].lower()
        valid_types = {
            "username",
            "owner",
            "organization",
            "repository",
            "github_id",
            "topic",
            "keyword",
            "language",
        }
        if action in {"add", "remove"} and len(parts) >= 3:
            etype = parts[1].lower()
            val = " ".join(parts[2:]).strip()
            if etype not in valid_types:
                return f"Unsupported blocklist type. Choose from: {', '.join(sorted(valid_types))}."
            if action == "add":
                self.db.add_blocklist_entry(etype, val, list_kind="block", reason="telegram_cmd")
                return f"Added {etype}:{val} to blocklist."
            removed = self.db.remove_blocklist_entry(etype, val, list_kind="block")
            return (
                f"Removed {etype}:{val} from blocklist."
                if removed
                else f"Not found: {etype}:{val}."
            )
        return "Usage: /blocklist [list | add <type> <value> | remove <type> <value>]"

    def _cmd_report(self, _args: str) -> str:
        from repoflux.exports import build_daily_report

        return build_daily_report(
            self.db,
            mode=str(self.config.discovery.get("mode", "balanced")),
            storage_usage=self.storage.get_usage(),
        )

    def _cmd_status(self, _args: str) -> str:
        paused = self.db.get_state("paused", "false") == "true"
        last_scan = format_local_time(self.db.get_state("last_scan_at"), self._tz())
        next_scan = format_local_time(self.db.get_state("next_scan_at"), self._tz())
        interval = format_duration(self.config.discovery["scan_interval_seconds"])
        limit = self.config.discovery["max_repositories_per_scan"]
        extra = ""
        if self._status_provider is not None:
            snap = self._status_provider()
            svc = snap.get("service", {})
            state = "paused" if paused else ("running" if svc.get("running") else "stopped")
            uptime = format_duration(svc.get("uptime_seconds"))
            extra = f"\nState: {state}\nUptime: {uptime}"
        else:
            extra = f"\nState: {'paused' if paused else 'active'}"
        mode = str(self.config.discovery.get("mode", "balanced"))
        return (
            f"{APP_NAME} v{get_version()}{extra}\n"
            f"Mode: {mode} | Interval: {interval} | Limit: {limit}/scan\n"
            f"Last scan: {last_scan}\n"
            f"Next scan: {next_scan}"
        )

    def _cmd_scan(self, _args: str) -> str:
        self.db.set_state("pending_scan_request", "telegram")
        if self._on_scan_requested is not None:
            self._on_scan_requested()
        return "Immediate repository scan requested."

    def _cmd_pause(self, _args: str) -> str:
        self.db.set_state("paused", "true")
        return "Scheduled repository discovery paused. Pending deliveries can still be inspected via /queue."

    def _cmd_resume(self, _args: str) -> str:
        self.db.set_state("paused", "false")
        return "Scheduled repository discovery resumed."

    def _cmd_stats(self, _args: str) -> str:
        s = self.db.get_stats()
        return "\n".join(
            [
                f"{APP_NAME} Statistics:",
                f"Discovered today: {s['discovered_today']}",
                f"Discovered overall: {s['discovered_overall']}",
                f"Screenshots captured: {s['screenshots_captured']}",
                f"Messages delivered: {s['messages_delivered']} (today: {s['delivered_today']})",
                f"Duplicates skipped: {s['duplicates_skipped']}",
                f"Failed operations: {s['failed_operations']}",
                f"Uncertain deliveries: {s['uncertain_deliveries']}",
                f"Total scans: {s['total_scans']}",
            ]
        )

    def _cmd_latest(self, _args: str) -> str:
        row = self.db.get_latest_delivered()
        if row is None:
            return "No repository has been delivered yet."
        when = format_local_time(row.get("delivered_at"), self._tz())
        return (
            f"Latest delivered repository:\n"
            f"{row['full_name']}\n"
            f"{row['url']}\n"
            f"Delivered at: {when}\n"
            f"Message ID: {row.get('telegram_message_id') or 'N/A'}"
        )

    def _cmd_categories(self, _args: str) -> str:
        enabled = self.config.categories_registry.load_enabled()
        if not enabled:
            return "No discovery categories are currently enabled."
        lines = [f"Enabled categories ({len(enabled)}):"]
        for cat in enabled:
            lines.append(f"- {cat.name} ({cat.id})")
        return "\n".join(lines)

    def _cmd_interval(self, args: str) -> str:
        current = int(self.config.discovery["scan_interval_seconds"])
        if not args:
            return f"Current scan interval: {current}s ({format_duration(current)})."
        try:
            seconds = parse_duration_seconds(args)
        except ValueError as exc:
            return str(exc)
        if seconds < 300 or seconds > 7 * 86400:
            return "Interval must be between 300s (5m) and 604800s (7d)."
        try:
            self.config_manager.set_value("discovery.scan_interval_seconds", str(seconds))
            new_cfg = self.config_manager.load()
            self.config = new_cfg
            if self._on_config_changed is not None:
                self._on_config_changed(new_cfg)
        except ConfigError as exc:
            return str(exc)
        return f"Scan interval updated to {seconds}s ({format_duration(seconds)})."

    def _cmd_limit(self, args: str) -> str:
        current = int(self.config.discovery["max_repositories_per_scan"])
        if not args:
            return f"Current limit: {current} repositories per scan."
        if not args.isdigit():
            return "Limit must be an integer between 1 and 50."
        value = int(args)
        if value < 1 or value > 50:
            return "Limit must be between 1 and 50."
        try:
            self.config_manager.set_value("discovery.max_repositories_per_scan", str(value))
            new_cfg = self.config_manager.load()
            self.config = new_cfg
            if self._on_config_changed is not None:
                self._on_config_changed(new_cfg)
        except ConfigError as exc:
            return str(exc)
        return f"Max repositories per scan updated to {value}."

    def _cmd_queue(self, _args: str) -> str:
        s = self.db.get_stats()
        return "\n".join(
            [
                "Queue Summary:",
                f"Pending screenshots: {s['pending_screenshots']}",
                f"Pending deliveries: {s['pending_deliveries']}",
                f"Failed tasks: {s['failed_operations']}",
                f"Uncertain deliveries: {s['uncertain_deliveries']}",
            ]
        )

    def _cmd_health(self, _args: str) -> str:
        if self._health_provider is not None:
            report = self._health_provider()
            lines = [f"Overall health: {report.get('overall', 'unknown').upper()}"]
            for check in report.get("checks", []):
                lines.append(f"[{check['status'].upper()}] {check['name']}: {check['message']}")
            return "\n".join(lines)
        ok, detail = self.db.check_integrity()
        disk_ok, free_b = self.storage.has_sufficient_disk_space()
        return (
            f"Database integrity: {'OK' if ok else 'FAIL'} ({detail})\n"
            f"Disk space: {'OK' if disk_ok else 'LOW'} ({format_bytes(free_b)} free)"
        )

    def _cmd_storage(self, _args: str) -> str:
        usage = self.storage.get_usage()
        return "\n".join(
            [
                "Storage Usage:",
                f"Total RepoFlux data: {format_bytes(usage['total_bytes'])}",
                f"Repositories: {format_bytes(usage['repositories_bytes'])} ({usage['repository_folders']} folders, {usage['screenshots_on_disk']} screenshots)",
                f"Packages: {format_bytes(usage.get('packages_bytes', 0))} ({usage.get('packages_zip_count', 0)} ZIPs)",
                f"Database: {format_bytes(usage['database_bytes'])}",
                f"Logs: {format_bytes(usage['logs_bytes'])}",
                f"Backups: {format_bytes(usage['backups_bytes'])} ({usage['backups_count']} files)",
                f"Disk free: {format_bytes(usage['disk_free_bytes'])}",
            ]
        )

    def _cmd_version(self, _args: str) -> str:
        channel = self.config.updates.get("channel", "stable")
        return f"{APP_NAME} v{get_version()} (channel: {channel})"

    def _cmd_checkupdate(self, _args: str) -> str:
        if self._update_checker is None:
            cached = self.db.get_state_json("last_update_check")
            if cached and cached.get("update_available"):
                return f"Update available: v{cached.get('latest_version')} (installed: v{get_version()})."
            return f"Installed version: v{get_version()}. Run `repoflux check-update` in CLI for a live check."
        info = self._update_checker()
        if info.get("error"):
            return f"Update check failed: {info['error']}"
        if info.get("update_available"):
            return (
                f"Update available: v{info['latest_version']} (installed: v{info['current_version']})\n"
                f"Channel: {info['channel']}\n"
                "Run `repoflux update` locally to verify and install."
            )
        return f"{APP_NAME} v{info['current_version']} is up to date ({info['channel']} channel)."

    def _cmd_capturemode(self, args: str) -> str:
        from repoflux.config import VALID_CAPTURE_MODES

        cur = str(self.config.screenshot.get("capture_mode", "combined"))
        if not args:
            return (
                f"Current capture mode: {cur}\nAvailable: {', '.join(sorted(VALID_CAPTURE_MODES))}"
            )
        mode = args.strip().lower()
        if mode not in VALID_CAPTURE_MODES:
            return f"Invalid capture mode. Choose from: {', '.join(sorted(VALID_CAPTURE_MODES))}."
        new_cfg = self.config_manager.set_capture_mode(mode)
        self.config = new_cfg
        if self._on_config_changed is not None:
            self._on_config_changed(new_cfg)
        return f"Capture mode updated to: {mode}"

    def _cmd_deliverymode(self, args: str) -> str:
        from repoflux.config import VALID_DELIVERY_MODES

        cur = str(self.config.telegram.get("delivery_mode", "folder"))
        if not args:
            return (
                f"Current delivery mode: {cur}\n"
                f"Available: {', '.join(sorted(VALID_DELIVERY_MODES))}"
            )
        mode = args.strip().lower()
        if mode not in VALID_DELIVERY_MODES:
            return f"Invalid delivery mode. Choose from: {', '.join(sorted(VALID_DELIVERY_MODES))}."
        new_cfg = self.config_manager.set_delivery_mode(mode)
        self.config = new_cfg
        if self._on_config_changed is not None:
            self._on_config_changed(new_cfg)
        return f"Delivery mode updated to: {mode}"

    def _cmd_screenshots(self, _args: str) -> str:
        jobs = self.db.list_capture_jobs(limit=8) if hasattr(self.db, "list_capture_jobs") else []
        usage = self.storage.get_usage()
        lines = [
            f"Screenshots on disk: {usage['screenshots_on_disk']} "
            f"(full: {usage.get('full_screenshots_on_disk', 0)}, "
            f"vertical: {usage.get('vertical_screenshots_on_disk', 0)})",
        ]
        if jobs:
            lines.append("Recent capture jobs:")
            for j in jobs:
                lines.append(
                    f"- #{j['id']} repo={j['github_id']} mode={j['capture_mode']} "
                    f"status={j['status']} slices={j.get('captured_screenshots', 0)}"
                )
        else:
            lines.append("No capture jobs recorded yet.")
        return "\n".join(lines)

    def _cmd_packages(self, _args: str) -> str:
        pkgs = self.db.list_packages(limit=8) if hasattr(self.db, "list_packages") else []
        if not pkgs:
            return "No repository ZIP packages recorded yet."
        lines = [f"Recent packages ({len(pkgs)}):"]
        for p in pkgs:
            lines.append(
                f"- #{p['id']} repo={p['github_id']} {format_bytes(int(p.get('total_size_bytes', 0)))} "
                f"parts={p.get('part_count', 1)} files={p.get('file_count', 0)} status={p['status']}"
            )
        return "\n".join(lines)

    def _cmd_failed(self, _args: str) -> str:
        from repoflux.delivery.delivery_queue import DeliveryQueueManager

        items = DeliveryQueueManager(self.config, self.db).list_failed(limit=10)
        if not items:
            return "No failed or uncertain capture/delivery items."
        lines = [f"Failed / uncertain items ({len(items)}):"]
        for it in items:
            err = str(it.get("last_error") or "unknown")[:80]
            lines.append(
                f"- {it['github_id']} {it['full_name']} [{it.get('pipeline_stage') or it.get('delivery_status')}]: {err}"
            )
        lines.append("Use /retry <github_id> or /retry all to requeue failed items.")
        return "\n".join(lines)

    def _cmd_retry(self, args: str) -> str:
        from repoflux.delivery.delivery_queue import DeliveryQueueManager

        tok = args.strip().lower()
        if not tok:
            return "Usage: /retry <github_id> | /retry all"
        qm = DeliveryQueueManager(self.config, self.db)
        if tok == "all":
            cnt = qm.requeue_failed(include_uncertain=False)
            return f"Requeued {cnt} failed item(s). Uncertain deliveries require local review."
        if not tok.isdigit():
            return "Invalid argument. Pass a numeric GitHub repository ID or 'all'."
        gid = int(tok)
        cnt = qm.requeue_failed(github_id=gid, include_uncertain=False)
        if cnt == 0:
            return (
                f"Repository {gid} was not requeued (not found, already delivered, or uncertain)."
            )
        return f"Requeued repository {gid} for retry."
