"""Configuration loading, validation, migrations, and private credential handling."""

from __future__ import annotations

import os
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml

from repoflux import APP_NAME, DEFAULT_BOT_USERNAME, GITHUB_REPO_SLUG
from repoflux.categories import CategoryRegistry
from repoflux.security import (
    GLOBAL_REDACTOR,
    SecurityError,
    ensure_private_dir,
    is_loopback_host,
    parse_env_file,
    sanitize_profile_name,
    validate_github_repo_slug,
    validate_remote_browser_url,
    write_env_file,
    write_private_file,
)
from repoflux.utils import deep_merge, is_valid_timezone

CURRENT_CONFIG_VERSION = 4

SCHEDULER_MODE_INTERVALS: dict[str, int] = {
    "eco": 43200,
    "balanced": 21600,
    "active": 10800,
    "turbo": 3600,
}
VALID_SCHEDULER_MODES = frozenset({*SCHEDULER_MODE_INTERVALS.keys(), "custom"})
VALID_DISCOVERY_WINDOWS = frozenset({"6h", "12h", "24h", "48h", "7d", "30d"})
VALID_SCREENSHOT_PRESETS = frozenset(
    {"default", "dark", "light", "repository-header", "readme-focused"}
)
VALID_CAPTURE_MODES = frozenset({"full", "vertical", "combined", "readme", "extended"})
VALID_DELIVERY_MODES = frozenset({"folder", "screenshots", "full", "complete", "preview"})
VALID_EXTRA_PAGES = frozenset({"releases", "contributors", "license", "wiki", "docs"})

VALID_DISCOVERY_MODES = frozenset(
    {
        "daily_trending",
        "weekly_trending",
        "monthly_trending",
        "recently_created",
        "recently_updated",
        "fast_growing",
        "most_starred",
        "newly_released",
        "category",
        "trending",
        "hidden_gems",
        "high_potential",
        "popular_cybersecurity",
        "emerging_security",
        "new_bug_bounty",
        "ethical_hacking_pentest",
        "osint_repos",
        "defensive_security",
        "developer_automation",
        "ai_tools",
    }
)
VALID_THEMES = frozenset({"dark", "light"})
VALID_BACKENDS = frozenset({"auto", "cdp", "cli", "remote"})
VALID_NO_SANDBOX = frozenset({"auto", "true", "false"})
VALID_CHANNELS = frozenset({"stable", "beta"})
VALID_LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})
VALID_SIG_BACKENDS = frozenset({"auto", "openssl", "gpg", "minisign"})

DEFAULT_CONFIG: dict[str, Any] = {
    "config_version": CURRENT_CONFIG_VERSION,
    "application": {
        "name": APP_NAME,
        "timezone": "Asia/Kolkata",
    },
    "discovery": {
        "enabled": True,
        "mode": "balanced",
        "scan_interval_seconds": 21600,
        "max_repositories_per_scan": 10,
        "max_daily_deliveries": 40,
        "minimum_stars": 10,
        "exclude_forks": True,
        "exclude_archived": True,
        "exclude_disabled": True,
        "exclude_empty": True,
        "windows": ["6h", "12h", "24h", "48h", "7d", "30d"],
        "modes": [
            "daily_trending",
            "weekly_trending",
            "monthly_trending",
            "recently_created",
            "recently_updated",
            "fast_growing",
            "most_starred",
            "newly_released",
            "category",
            "hidden_gems",
            "high_potential",
            "popular_cybersecurity",
            "emerging_security",
            "new_bug_bounty",
            "ethical_hacking_pentest",
            "osint_repos",
            "defensive_security",
            "developer_automation",
        ],
        "partition_large_queries": True,
        "partition_threshold": 500,
        "languages": [],
        "keywords": [],
        "topics": [],
        "excluded_topics": [],
        "excluded_owners": [],
        "created_after": None,
        "pushed_within_days": None,
        "max_pages_per_query": 2,
        "per_page": 30,
        "release_enrichment_limit": 20,
        "max_per_category_per_scan": 4,
    },
    "ranking": {
        "enabled": True,
        "minimum_viral_score": 50,
        "historical_tracking": True,
        "viral_weights": {
            "star_growth_velocity": 35.0,
            "recent_activity": 15.0,
            "fork_growth": 10.0,
            "repository_freshness": 15.0,
            "documentation_quality": 10.0,
            "release_activity": 10.0,
            "category_relevance": 5.0,
        },
        "viral_thresholds": {
            "extreme": 90.0,
            "high": 75.0,
            "promising": 50.0,
            "moderate": 25.0,
        },
        "weights": {
            "total_stars": 1.0,
            "observed_growth": 2.5,
            "stars_velocity_estimated": 1.8,
            "freshness": 1.5,
            "forks": 0.7,
            "recent_activity": 1.2,
            "release_activity": 1.0,
            "category_relevance": 1.4,
            "repo_quality": 0.6,
        },
    },
    "hidden_gems": {
        "enabled": True,
        "minimum_stars": 5,
        "maximum_stars": 500,
        "max_age_days": 180,
        "pushed_within_days": 30,
        "require_readme": True,
        "require_release": False,
        "require_category_relevance": False,
        "min_observed_growth": None,
        "min_description_length": 15,
        "min_size_kb": 5,
        "minimum_gem_score": 35.0,
    },
    "quality_filter": {
        "enabled": True,
        "exclude_abandoned": True,
        "abandoned_days": 540,
        "detect_mirrors": True,
        "exclude_mirrors": False,
        "exclude_tutorials": False,
        "exclude_spam": True,
        "exclude_missing_docs": False,
        "exclude_misleading": True,
        "require_selected_category": False,
        "allowlist": {
            "usernames": [],
            "organizations": [],
            "repositories": [],
            "repo_ids": [],
            "topics": [],
            "keywords": [],
            "languages": [],
        },
        "blocklist": {
            "usernames": [],
            "organizations": [],
            "repositories": [],
            "repo_ids": [],
            "topics": [],
            "keywords": [],
            "languages": [],
        },
    },
    "watchlist": {
        "enabled": True,
        "scan_with_discovery": True,
        "default_star_growth_threshold": 50,
        "notify_via_telegram": False,
        "max_events_per_scan": 25,
    },
    "screenshot": {
        "enabled": True,
        "capture_mode": "combined",
        "width": 1080,
        "height": 1920,
        "device_scale_factor": 2,
        "format": "png",
        "theme": "dark",
        "preset": "default",
        "page_zoom": 1.0,
        "full_page": True,
        "auto_scroll": True,
        "scroll_step_pixels": 0,
        "scroll_delay_ms": 500,
        "wait_for_images": True,
        "image_wait_timeout_ms": 5000,
        "stabilize_wait_ms": 400,
        "overlap_pixels": 120,
        "smart_boundary_adjustment": True,
        "hide_sticky_elements": True,
        "max_page_height": 60000,
        "max_single_png_height": 16000,
        "max_stitch_pixels": 65_000_000,
        "max_capture_duration_seconds": 180,
        "max_screenshots": 80,
        "validate_images": True,
        "lossless_optimization": True,
        "duplicate_similarity_threshold": 0.995,
        "allow_incomplete_capture": False,
        "extra_pages": [],
        "extra_doc_paths": [],
        "dismiss_cookie_banner": True,
        "reuse_browser": True,
        "max_captures_per_browser": 15,
        "timeout_seconds": 60,
        "settle_seconds": 2.5,
        "concurrency": 1,
        "backend": "auto",
        "browser_executable": None,
        "remote_url": None,
        "no_sandbox": "auto",
        "max_retries": 2,
        "min_file_bytes": 5000,
    },
    "packaging": {
        "enabled": True,
        "format": "zip",
        "separate_repository_folders": True,
        "preserve_folder_structure": True,
        "verify_archive": True,
        "split_large_packages": True,
        "compression_level": 6,
        "store_png_uncompressed": True,
        "max_archive_mb": 48,
        "max_single_file_mb": 48,
        "optimize_oversized_png": True,
        "cleanup_temp_after_pack": True,
    },
    "telegram": {
        "enabled": True,
        "delivery_mode": "folder",
        "send_link_separately": True,
        "send_zip_archive": True,
        "send_individual_screenshots": False,
        "send_full_page_separately": False,
        "send_as_document": True,
        "resume_failed_uploads": True,
        "reply_to_link": True,
        "max_upload_mb": 48,
        "media_group_size": 10,
        "inline_buttons": False,
        "remote_commands": False,
        "health_alerts": False,
        "daily_reports": False,
        "daily_report_hour": 21,
        "bot_username": DEFAULT_BOT_USERNAME,
        "authorized_chat_ids": [],
        "authorized_user_ids": [],
        "polling_interval_seconds": 5,
        "delivery_delay_seconds": 1.5,
        "timeout_seconds": 45,
    },
    "performance": {
        "browser_concurrency": 1,
        "battery_aware": True,
        "low_battery_percent": 25,
        "critical_battery_percent": 15,
        "wifi_only": False,
        "wifi_only_upload": False,
        "charging_only": False,
        "charging_only_capture": False,
        "max_memory_mb": 0,
        "max_concurrent_requests": 2,
    },
    "github": {
        "api_base_url": "https://api.github.com",
        "active_profile": "default",
        "timeout_seconds": 30,
        "cache_ttl_seconds": 1800,
        "max_rate_limit_wait_seconds": 65,
        "max_retries": 3,
    },
    "database": {
        "duplicate_prevention": True,
        "stale_task_seconds": 600,
        "max_queue_attempts": 5,
        "observation_retention_days": 90,
        "history_retention_days": 180,
        "backup_before_migration": True,
    },
    "storage": {
        "repositories_dir": None,
        "packages_dir": None,
        "date_wise_folders": True,
        "retention_days": 30,
        "automatic_cleanup": False,
        "max_screenshot_mb": 0,
        "compress_archived_logs": True,
        "scheduled_backup_enabled": False,
        "scheduled_backup_interval_days": 7,
        "scheduled_backup_keep": 5,
        "min_free_disk_mb": 150,
        "low_storage_alert_mb": 300,
        "temp_max_age_hours": 24,
    },
    "service": {
        "automatic_restart": True,
        "wake_lock": True,
        "immediate_initial_scan": True,
        "max_rapid_restarts": 5,
        "rapid_restart_window_seconds": 300,
        "restart_backoff_base_seconds": 5,
    },
    "health": {
        "enabled": True,
        "automatic_recovery": True,
        "check_interval_seconds": 300,
        "scheduler_stall_seconds": 1800,
        "max_recoveries_per_hour": 5,
    },
    "updates": {
        "repository": GITHUB_REPO_SLUG,
        "channel": "stable",
        "automatic_check": True,
        "automatic_install": False,
        "check_interval_seconds": 86400,
        "require_signature": True,
        "signature_backend": "auto",
        "trusted_key_path": None,
        "expected_fingerprint": None,
    },
    "logging": {
        "level": "INFO",
        "rotation": True,
        "max_bytes": 5 * 1024 * 1024,
        "backup_count": 5,
        "json_format": False,
    },
    "web": {
        "enabled": True,
        "host": "127.0.0.1",
        "port": 8080,
        "authentication_required": True,
        "allow_remote_access": False,
        "allowed_hosts": [],
        "session_timeout_minutes": 60,
        "theme": "dark",
        "live_updates": True,
        "pwa_enabled": True,
        "expose_docs": False,
        "max_request_body_bytes": 2 * 1024 * 1024,
        "preview_cache_mb": 128,
    },
    "monitoring": {
        "enabled": True,
        "refresh_interval_seconds": 15,
        "battery_monitoring": True,
        "memory_monitoring": True,
        "storage_monitoring": True,
    },
    "analytics": {
        "enabled": True,
        "default_date_range": 7,
        "export_enabled": True,
    },
    "scheduler": {
        "preferred_delivery_hours": [],
        "active_days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
        "maintenance_windows": [],
    },
}


class ConfigError(ValueError):
    """Raised when RepoFlux configuration fails parsing or validation."""


def resolve_home_dir(explicit_home: str | Path | None = None) -> Path:
    """Resolve the private RepoFlux runtime directory."""
    if explicit_home is not None:
        return Path(explicit_home).expanduser().resolve()
    env_home = os.environ.get("REPOFLUX_HOME", "").strip()
    if env_home:
        return Path(env_home).expanduser().resolve()
    return (Path.home() / ".local" / "share" / "repoflux").resolve()


@dataclass
class RuntimePaths:
    """Resolved private runtime directories and files outside the Git source tree."""

    home: Path
    config_dir: Path
    config_file: Path
    env_file: Path
    categories_file: Path
    trusted_keys_dir: Path
    data_dir: Path
    db_file: Path
    repositories_dir: Path
    packages_dir: Path
    logs_dir: Path
    backups_dir: Path
    tmp_dir: Path
    run_dir: Path
    releases_dir: Path
    pid_file: Path
    supervisor_pid_file: Path
    lock_file: Path
    update_lock_file: Path
    web_pid_file: Path
    web_lock_file: Path
    preview_cache_dir: Path

    @classmethod
    def from_home(
        cls,
        home: Path,
        custom_repositories_dir: str | None = None,
        custom_packages_dir: str | None = None,
    ) -> RuntimePaths:
        root = Path(home).expanduser().resolve()
        config_dir = root / "config"
        data_dir = root / "data"
        logs_dir = root / "logs"
        backups_dir = root / "backups"
        tmp_dir = root / "tmp"
        run_dir = root / "run"
        releases_dir = root / "releases"
        repo_dir = (
            Path(custom_repositories_dir).expanduser().resolve()
            if custom_repositories_dir
            else root / "repositories"
        )
        pkg_dir = (
            Path(custom_packages_dir).expanduser().resolve()
            if custom_packages_dir
            else root / "packages"
        )
        return cls(
            home=root,
            config_dir=config_dir,
            config_file=config_dir / "config.yaml",
            env_file=config_dir / ".env",
            categories_file=config_dir / "categories.yaml",
            trusted_keys_dir=config_dir / "trusted-keys",
            data_dir=data_dir,
            db_file=data_dir / "repoflux.db",
            repositories_dir=repo_dir,
            packages_dir=pkg_dir,
            logs_dir=logs_dir,
            backups_dir=backups_dir,
            tmp_dir=tmp_dir,
            run_dir=run_dir,
            releases_dir=releases_dir,
            pid_file=run_dir / "repoflux.pid",
            supervisor_pid_file=run_dir / "supervisor.pid",
            lock_file=run_dir / "repoflux.lock",
            update_lock_file=run_dir / "update.lock",
            web_pid_file=run_dir / "web.pid",
            web_lock_file=run_dir / "web.lock",
            preview_cache_dir=tmp_dir / "previews",
        )

    def ensure_dirs(self) -> None:
        for directory in (
            self.home,
            self.config_dir,
            self.trusted_keys_dir,
            self.data_dir,
            self.repositories_dir,
            self.packages_dir,
            self.logs_dir,
            self.backups_dir,
            self.tmp_dir,
            self.run_dir,
            self.releases_dir,
        ):
            ensure_private_dir(directory, mode=0o700)


@dataclass
class Credentials:
    """Private runtime credentials loaded from ``.env`` or environment variables.

    Supports multiple optional named GitHub token profiles (``GITHUB_TOKEN_<NAME>``)
    for separate authorized configurations. RepoFlux never rotates tokens to evade
    GitHub API rate limits.
    """

    github_token: str = ""
    github_tokens: dict[str, str] = field(default_factory=dict)
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    telegram_bot_username: str = DEFAULT_BOT_USERNAME
    telegram_authorized_user_ids: list[str] = field(default_factory=list)

    def register_for_redaction(self) -> None:
        GLOBAL_REDACTOR.register(self.github_token)
        for tok in self.github_tokens.values():
            GLOBAL_REDACTOR.register(tok)
        GLOBAL_REDACTOR.register(self.telegram_bot_token)

    def get_github_token(self, profile: str = "default") -> str:
        """Return the configured GitHub token for *profile* without fallback rotation."""
        prof = str(profile or "default").strip().lower()
        if prof == "default":
            return self.github_token.strip()
        try:
            key = sanitize_profile_name(prof)
        except SecurityError:
            return ""
        return self.github_tokens.get(key, "").strip()

    def to_env_dict(self) -> dict[str, str]:
        data = {
            "GITHUB_TOKEN": self.github_token.strip(),
            "TELEGRAM_BOT_TOKEN": self.telegram_bot_token.strip(),
            "TELEGRAM_CHAT_ID": self.telegram_chat_id.strip(),
            "TELEGRAM_BOT_USERNAME": self.telegram_bot_username.strip().lstrip("@")
            or DEFAULT_BOT_USERNAME,
        }
        for prof_name, tok in sorted(self.github_tokens.items()):
            clean_name = sanitize_profile_name(prof_name)
            if tok.strip():
                data[f"GITHUB_TOKEN_{clean_name}"] = tok.strip()
        if self.telegram_authorized_user_ids:
            data["TELEGRAM_AUTHORIZED_USER_IDS"] = ",".join(self.telegram_authorized_user_ids)
        return data


@dataclass
class RepoFluxConfig:
    """Validated runtime configuration paired with private paths and credentials."""

    data: dict[str, Any]
    paths: RuntimePaths
    credentials: Credentials

    @property
    def application(self) -> dict[str, Any]:
        return self.data["application"]

    @property
    def discovery(self) -> dict[str, Any]:
        return self.data["discovery"]

    @property
    def ranking(self) -> dict[str, Any]:
        return self.data["ranking"]

    @property
    def hidden_gems(self) -> dict[str, Any]:
        return self.data["hidden_gems"]

    @property
    def quality_filter(self) -> dict[str, Any]:
        return self.data["quality_filter"]

    @property
    def watchlist(self) -> dict[str, Any]:
        return self.data["watchlist"]

    @property
    def performance(self) -> dict[str, Any]:
        return self.data["performance"]

    @property
    def health(self) -> dict[str, Any]:
        return self.data["health"]

    def active_github_token(self) -> str:
        """Return the GitHub token for the explicitly configured active profile."""
        prof = str(self.github.get("active_profile", "default"))
        return self.credentials.get_github_token(prof)

    @property
    def screenshot(self) -> dict[str, Any]:
        return self.data["screenshot"]

    @property
    def packaging(self) -> dict[str, Any]:
        return self.data["packaging"]

    @property
    def telegram(self) -> dict[str, Any]:
        return self.data["telegram"]

    @property
    def github(self) -> dict[str, Any]:
        return self.data["github"]

    @property
    def database(self) -> dict[str, Any]:
        return self.data["database"]

    @property
    def storage(self) -> dict[str, Any]:
        return self.data["storage"]

    @property
    def service(self) -> dict[str, Any]:
        return self.data["service"]

    @property
    def updates(self) -> dict[str, Any]:
        return self.data["updates"]

    @property
    def logging(self) -> dict[str, Any]:
        return self.data["logging"]

    @property
    def web(self) -> dict[str, Any]:
        return self.data["web"]

    @property
    def monitoring(self) -> dict[str, Any]:
        return self.data["monitoring"]

    @property
    def analytics(self) -> dict[str, Any]:
        return self.data["analytics"]

    @property
    def scheduler(self) -> dict[str, Any]:
        return self.data["scheduler"]

    @property
    def categories_registry(self) -> CategoryRegistry:
        return CategoryRegistry(self.paths.categories_file)

    def authorized_chat_ids(self) -> set[str]:
        ids = {
            str(x).strip() for x in self.telegram.get("authorized_chat_ids", []) if str(x).strip()
        }
        if self.credentials.telegram_chat_id.strip():
            ids.add(self.credentials.telegram_chat_id.strip())
        return ids

    def authorized_user_ids(self) -> set[str]:
        ids = {
            str(x).strip() for x in self.telegram.get("authorized_user_ids", []) if str(x).strip()
        }
        ids.update(x.strip() for x in self.credentials.telegram_authorized_user_ids if x.strip())
        return ids

    def to_safe_dict(self) -> dict[str, Any]:
        """Return a deep copy of config excluding all secret credentials."""
        safe = deepcopy(self.data)
        has_github_token = bool(self.active_github_token())
        has_telegram_token = bool(self.credentials.telegram_bot_token)
        has_telegram_chat_id = bool(self.credentials.telegram_chat_id)
        safe["_runtime"] = {
            "home": str(self.paths.home),
            "repositories_dir": str(self.paths.repositories_dir),
            "packages_dir": str(self.paths.packages_dir),
            "config_file": str(self.paths.config_file),
            "env_file_present": self.paths.env_file.is_file(),
            "github_token_configured": has_github_token,
            "github_token_masked": "••••••••" if has_github_token else "",
            "github_active_profile": str(self.github.get("active_profile", "default")),
            "github_token_profiles": sorted(self.credentials.github_tokens.keys()),
            "telegram_bot_token_configured": has_telegram_token,
            "telegram_bot_token_masked": "••••••••" if has_telegram_token else "",
            "telegram_chat_id_configured": has_telegram_chat_id,
            "telegram_chat_id_masked": "••••••••" if has_telegram_chat_id else "",
            "telegram_bot_username": self.credentials.telegram_bot_username,
        }
        return safe


def migrate_config_dict(raw: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Upgrade a configuration mapping to ``CURRENT_CONFIG_VERSION`` without dropping settings."""
    if not isinstance(raw, dict):
        raise ConfigError("Configuration file root must be a YAML mapping.")
    data = deepcopy(raw)
    changed = False
    version = int(data.get("config_version", 0) or 0)
    if version < CURRENT_CONFIG_VERSION:
        changed = True
    # Fill any newly introduced default keys without overriding existing user values.
    merged = deep_merge(DEFAULT_CONFIG, data)
    # Preserve a v1.0.0 user's custom scan interval by marking mode='custom' if non-default.
    if version == 1 and "mode" not in (raw.get("discovery") or {}):
        user_interval = (raw.get("discovery") or {}).get("scan_interval_seconds")
        if user_interval is not None and int(user_interval) != SCHEDULER_MODE_INTERVALS["balanced"]:
            merged["discovery"]["mode"] = "custom"
    # Carry forward v1.1.0 wifi_only / charging_only into v1.2.0 upload/capture keys when unset.
    raw_perf = raw.get("performance") or {}
    if version < 3:
        if "wifi_only" in raw_perf and "wifi_only_upload" not in raw_perf:
            merged["performance"]["wifi_only_upload"] = bool(raw_perf["wifi_only"])
        if "charging_only" in raw_perf and "charging_only_capture" not in raw_perf:
            merged["performance"]["charging_only_capture"] = bool(raw_perf["charging_only"])
    if merged != data:
        changed = True
    merged["config_version"] = CURRENT_CONFIG_VERSION
    return merged, changed


def _parse_bool_env(value: str) -> bool:
    low = value.strip().lower()
    if low in {"1", "true", "yes", "on"}:
        return True
    if low in {"0", "false", "no", "off"}:
        return False
    raise ConfigError(f"Invalid boolean environment value: {value!r}")


def _apply_env_overrides(data: dict[str, Any], env: dict[str, str]) -> dict[str, Any]:
    updated = deepcopy(data)
    str_map = {
        "REPOFLUX_TIMEZONE": ("application", "timezone"),
        "REPOFLUX_DISCOVERY_MODE": ("discovery", "mode"),
        "REPOFLUX_SCREENSHOT_THEME": ("screenshot", "theme"),
        "REPOFLUX_SCREENSHOT_PRESET": ("screenshot", "preset"),
        "REPOFLUX_SCREENSHOT_BACKEND": ("screenshot", "backend"),
        "REPOFLUX_BROWSER_EXECUTABLE": ("screenshot", "browser_executable"),
        "REPOFLUX_REMOTE_BROWSER_URL": ("screenshot", "remote_url"),
        "REPOFLUX_NO_SANDBOX": ("screenshot", "no_sandbox"),
        "REPOFLUX_REPOSITORIES_DIR": ("storage", "repositories_dir"),
        "REPOFLUX_UPDATE_CHANNEL": ("updates", "channel"),
        "REPOFLUX_TRUSTED_KEY_PATH": ("updates", "trusted_key_path"),
        "REPOFLUX_LOG_LEVEL": ("logging", "level"),
        "REPOFLUX_GITHUB_API_URL": ("github", "api_base_url"),
        "REPOFLUX_GITHUB_PROFILE": ("github", "active_profile"),
        "TELEGRAM_BOT_USERNAME": ("telegram", "bot_username"),
    }
    int_map = {
        "REPOFLUX_SCAN_INTERVAL_SECONDS": ("discovery", "scan_interval_seconds"),
        "REPOFLUX_MAX_REPOS_PER_SCAN": ("discovery", "max_repositories_per_scan"),
        "REPOFLUX_MAX_DAILY_DELIVERIES": ("discovery", "max_daily_deliveries"),
        "REPOFLUX_MINIMUM_STARS": ("discovery", "minimum_stars"),
        "REPOFLUX_MINIMUM_VIRAL_SCORE": ("ranking", "minimum_viral_score"),
        "REPOFLUX_SCREENSHOT_TIMEOUT": ("screenshot", "timeout_seconds"),
        "REPOFLUX_SCREENSHOT_CONCURRENCY": ("screenshot", "concurrency"),
        "REPOFLUX_RETENTION_DAYS": ("storage", "retention_days"),
    }
    bool_map = {
        "REPOFLUX_DISCOVERY_ENABLED": ("discovery", "enabled"),
        "REPOFLUX_EXCLUDE_FORKS": ("discovery", "exclude_forks"),
        "REPOFLUX_SCREENSHOT_ENABLED": ("screenshot", "enabled"),
        "REPOFLUX_PACKAGING_ENABLED": ("packaging", "enabled"),
        "REPOFLUX_TELEGRAM_ENABLED": ("telegram", "enabled"),
        "REPOFLUX_TELEGRAM_INLINE_BUTTONS": ("telegram", "inline_buttons"),
        "REPOFLUX_TELEGRAM_REMOTE_COMMANDS": ("telegram", "remote_commands"),
        "REPOFLUX_TELEGRAM_HEALTH_ALERTS": ("telegram", "health_alerts"),
        "REPOFLUX_TELEGRAM_DAILY_REPORTS": ("telegram", "daily_reports"),
        "REPOFLUX_TELEGRAM_SEND_AS_DOCUMENT": ("telegram", "send_as_document"),
        "REPOFLUX_BATTERY_AWARE": ("performance", "battery_aware"),
        "REPOFLUX_WIFI_ONLY": ("performance", "wifi_only"),
        "REPOFLUX_WIFI_ONLY_UPLOAD": ("performance", "wifi_only_upload"),
        "REPOFLUX_CHARGING_ONLY": ("performance", "charging_only"),
        "REPOFLUX_CHARGING_ONLY_CAPTURE": ("performance", "charging_only_capture"),
        "REPOFLUX_DATE_WISE_FOLDERS": ("storage", "date_wise_folders"),
        "REPOFLUX_AUTOMATIC_CLEANUP": ("storage", "automatic_cleanup"),
        "REPOFLUX_WAKE_LOCK": ("service", "wake_lock"),
        "REPOFLUX_AUTO_UPDATE_CHECK": ("updates", "automatic_check"),
        "REPOFLUX_AUTO_UPDATE_INSTALL": ("updates", "automatic_install"),
        "REPOFLUX_LOG_JSON": ("logging", "json_format"),
    }
    str_map["REPOFLUX_CAPTURE_MODE"] = ("screenshot", "capture_mode")
    str_map["REPOFLUX_DELIVERY_MODE"] = ("telegram", "delivery_mode")
    str_map["REPOFLUX_WEB_HOST"] = ("web", "host")
    str_map["REPOFLUX_WEB_THEME"] = ("web", "theme")
    int_map["REPOFLUX_WEB_PORT"] = ("web", "port")
    int_map["REPOFLUX_WEB_SESSION_TIMEOUT"] = ("web", "session_timeout_minutes")
    int_map["REPOFLUX_MONITOR_INTERVAL"] = ("monitoring", "refresh_interval_seconds")
    bool_map["REPOFLUX_WEB_ENABLED"] = ("web", "enabled")
    bool_map["REPOFLUX_WEB_ALLOW_REMOTE"] = ("web", "allow_remote_access")
    bool_map["REPOFLUX_WEB_LIVE_UPDATES"] = ("web", "live_updates")
    bool_map["REPOFLUX_WEB_PWA_ENABLED"] = ("web", "pwa_enabled")

    for env_key, (section, field_name) in str_map.items():
        val = env.get(env_key)
        if val is not None and val.strip() != "":
            updated[section][field_name] = (
                val.strip().lstrip("@") if env_key == "TELEGRAM_BOT_USERNAME" else val.strip()
            )
    for env_key, (section, field_name) in int_map.items():
        val = env.get(env_key)
        if val is not None and val.strip() != "":
            try:
                updated[section][field_name] = int(val.strip())
            except ValueError as exc:
                raise ConfigError(f"{env_key} must be an integer, got {val!r}.") from exc
    for env_key, (section, field_name) in bool_map.items():
        val = env.get(env_key)
        if val is not None and val.strip() != "":
            updated[section][field_name] = _parse_bool_env(val)
    return updated


def validate_config(data: dict[str, Any]) -> None:
    """Validate all configuration sections and raise ``ConfigError`` on invalid entries."""
    errors: list[str] = []

    tz = str(data.get("application", {}).get("timezone", ""))
    if not is_valid_timezone(tz):
        errors.append(f"application.timezone is invalid: {tz!r}")

    disc = data.get("discovery", {})
    _check_int_range(disc, "scan_interval_seconds", 60, 7 * 86400, "discovery", errors)
    _check_int_range(disc, "max_repositories_per_scan", 1, 100, "discovery", errors)
    _check_int_range(disc, "max_daily_deliveries", 1, 500, "discovery", errors)
    _check_int_range(disc, "minimum_stars", 0, 10_000_000, "discovery", errors)
    _check_int_range(disc, "max_pages_per_query", 1, 10, "discovery", errors)
    _check_int_range(disc, "per_page", 1, 100, "discovery", errors)
    _check_int_range(disc, "release_enrichment_limit", 0, 100, "discovery", errors)
    _check_int_range(disc, "max_per_category_per_scan", 1, 100, "discovery", errors)
    if str(disc.get("mode", "balanced")).lower() not in VALID_SCHEDULER_MODES:
        errors.append(f"discovery.mode must be one of {sorted(VALID_SCHEDULER_MODES)}.")
    windows = disc.get("windows", ["24h"])
    if not isinstance(windows, list) or not windows:
        errors.append("discovery.windows must be a non-empty list.")
    else:
        bad_w = [w for w in windows if w not in VALID_DISCOVERY_WINDOWS]
        if bad_w:
            errors.append(f"discovery.windows contains unsupported windows: {bad_w}")
    modes = disc.get("modes", [])
    if not isinstance(modes, list) or not modes:
        errors.append("discovery.modes must be a non-empty list.")
    else:
        bad = [m for m in modes if m not in VALID_DISCOVERY_MODES]
        if bad:
            errors.append(f"discovery.modes contains unsupported modes: {bad}")

    weights = data.get("ranking", {}).get("weights", {})
    if not isinstance(weights, dict):
        errors.append("ranking.weights must be a mapping.")
    else:
        total_w = 0.0
        for wk, wv in weights.items():
            if not isinstance(wv, (int, float)) or isinstance(wv, bool) or wv < 0:
                errors.append(f"ranking.weights.{wk} must be a non-negative number.")
            else:
                total_w += float(wv)
        if total_w <= 0:
            errors.append("ranking.weights must have a positive sum.")

    shot = data.get("screenshot", {})
    _check_int_range(shot, "width", 320, 4320, "screenshot", errors)
    _check_int_range(shot, "height", 320, 7680, "screenshot", errors)
    _check_int_range(shot, "device_scale_factor", 1, 4, "screenshot", errors)
    _check_int_range(shot, "timeout_seconds", 5, 300, "screenshot", errors)
    _check_int_range(shot, "concurrency", 1, 4, "screenshot", errors)
    _check_int_range(shot, "max_retries", 0, 10, "screenshot", errors)
    _check_int_range(shot, "min_file_bytes", 100, 10_000_000, "screenshot", errors)
    if str(shot.get("format", "")).lower() != "png":
        errors.append("screenshot.format must be 'png'.")
    if str(shot.get("theme", "")).lower() not in VALID_THEMES:
        errors.append(f"screenshot.theme must be one of {sorted(VALID_THEMES)}.")
    if str(shot.get("preset", "default")).lower() not in VALID_SCREENSHOT_PRESETS:
        errors.append(f"screenshot.preset must be one of {sorted(VALID_SCREENSHOT_PRESETS)}.")
    if str(shot.get("capture_mode", "combined")).lower() not in VALID_CAPTURE_MODES:
        errors.append(f"screenshot.capture_mode must be one of {sorted(VALID_CAPTURE_MODES)}.")
    _check_int_range(shot, "scroll_delay_ms", 0, 10_000, "screenshot", errors)
    _check_int_range(shot, "scroll_step_pixels", 0, 10_000, "screenshot", errors)
    _check_int_range(shot, "image_wait_timeout_ms", 0, 60_000, "screenshot", errors)
    _check_int_range(shot, "stabilize_wait_ms", 0, 15_000, "screenshot", errors)
    _check_int_range(shot, "overlap_pixels", 0, 2000, "screenshot", errors)
    _check_int_range(shot, "max_page_height", 640, 250_000, "screenshot", errors)
    _check_int_range(shot, "max_single_png_height", 640, 100_000, "screenshot", errors)
    _check_int_range(shot, "max_capture_duration_seconds", 10, 1800, "screenshot", errors)
    _check_int_range(shot, "max_screenshots", 1, 500, "screenshot", errors)
    if (
        isinstance(shot.get("overlap_pixels"), int)
        and isinstance(shot.get("height"), int)
        and shot["overlap_pixels"] >= shot["height"]
    ):
        errors.append("screenshot.overlap_pixels must be smaller than screenshot.height.")
    extra_pages = shot.get("extra_pages", [])
    if not isinstance(extra_pages, list) or any(
        str(p).lower() not in VALID_EXTRA_PAGES for p in extra_pages
    ):
        errors.append(f"screenshot.extra_pages entries must be in {sorted(VALID_EXTRA_PAGES)}.")
    dup_sim = shot.get("duplicate_similarity_threshold", 0.995)
    if (
        not isinstance(dup_sim, (int, float))
        or isinstance(dup_sim, bool)
        or dup_sim < 0.5
        or dup_sim > 1.0
    ):
        errors.append("screenshot.duplicate_similarity_threshold must be between 0.5 and 1.0.")
    zoom = shot.get("page_zoom", 1.0)
    if not isinstance(zoom, (int, float)) or isinstance(zoom, bool) or zoom < 0.5 or zoom > 2.0:
        errors.append("screenshot.page_zoom must be between 0.5 and 2.0.")
    if str(shot.get("backend", "")).lower() not in VALID_BACKENDS:
        errors.append(f"screenshot.backend must be one of {sorted(VALID_BACKENDS)}.")
    no_sb = str(shot.get("no_sandbox", "auto")).lower()
    if no_sb not in VALID_NO_SANDBOX:
        errors.append("screenshot.no_sandbox must be 'auto', 'true', or 'false'.")
    if shot.get("remote_url"):
        try:
            validate_remote_browser_url(str(shot["remote_url"]))
        except SecurityError as exc:
            errors.append(f"screenshot.remote_url: {exc}")
    if str(shot.get("backend", "")).lower() == "remote" and not shot.get("remote_url"):
        errors.append("screenshot.remote_url is required when screenshot.backend is 'remote'.")

    pkg = data.get("packaging", {})
    if str(pkg.get("format", "zip")).lower() != "zip":
        errors.append("packaging.format must be 'zip'.")
    _check_int_range(pkg, "compression_level", 0, 9, "packaging", errors)
    _check_int_range(pkg, "max_archive_mb", 1, 2000, "packaging", errors)
    _check_int_range(pkg, "max_single_file_mb", 1, 2000, "packaging", errors)

    tg = data.get("telegram", {})
    if str(tg.get("delivery_mode", "folder")).lower() not in VALID_DELIVERY_MODES:
        errors.append(f"telegram.delivery_mode must be one of {sorted(VALID_DELIVERY_MODES)}.")
    _check_int_range(tg, "max_upload_mb", 1, 2000, "telegram", errors)
    _check_int_range(tg, "media_group_size", 1, 10, "telegram", errors)
    _check_int_range(tg, "polling_interval_seconds", 1, 300, "telegram", errors)
    _check_int_range(tg, "timeout_seconds", 5, 180, "telegram", errors)
    delay = tg.get("delivery_delay_seconds", 1.5)
    if not isinstance(delay, (int, float)) or isinstance(delay, bool) or delay < 0 or delay > 60:
        errors.append("telegram.delivery_delay_seconds must be between 0 and 60.")

    gh = data.get("github", {})
    api_url = str(gh.get("api_base_url", ""))
    parsed_api = urlparse(api_url)
    if parsed_api.scheme.lower() != "https" or not parsed_api.hostname:
        errors.append("github.api_base_url must be a valid HTTPS URL.")
    _check_int_range(gh, "timeout_seconds", 5, 180, "github", errors)
    _check_int_range(gh, "cache_ttl_seconds", 0, 86400, "github", errors)
    _check_int_range(gh, "max_rate_limit_wait_seconds", 0, 3600, "github", errors)
    _check_int_range(gh, "max_retries", 0, 10, "github", errors)

    db = data.get("database", {})
    _check_int_range(db, "stale_task_seconds", 30, 86400, "database", errors)
    _check_int_range(db, "max_queue_attempts", 1, 50, "database", errors)

    st = data.get("storage", {})
    _check_int_range(st, "retention_days", 1, 3650, "storage", errors)
    _check_int_range(st, "min_free_disk_mb", 10, 100_000, "storage", errors)
    _check_int_range(st, "temp_max_age_hours", 1, 720, "storage", errors)

    svc = data.get("service", {})
    _check_int_range(svc, "max_rapid_restarts", 1, 50, "service", errors)
    _check_int_range(svc, "rapid_restart_window_seconds", 30, 3600, "service", errors)
    _check_int_range(svc, "restart_backoff_base_seconds", 1, 300, "service", errors)

    upd = data.get("updates", {})
    try:
        validate_github_repo_slug(str(upd.get("repository", "")))
    except SecurityError as exc:
        errors.append(f"updates.repository: {exc}")
    if str(upd.get("channel", "")).lower() not in VALID_CHANNELS:
        errors.append(f"updates.channel must be one of {sorted(VALID_CHANNELS)}.")
    if str(upd.get("signature_backend", "")).lower() not in VALID_SIG_BACKENDS:
        errors.append(f"updates.signature_backend must be one of {sorted(VALID_SIG_BACKENDS)}.")
    _check_int_range(upd, "check_interval_seconds", 3600, 30 * 86400, "updates", errors)

    log_cfg = data.get("logging", {})
    if str(log_cfg.get("level", "")).upper() not in VALID_LOG_LEVELS:
        errors.append(f"logging.level must be one of {sorted(VALID_LOG_LEVELS)}.")
    _check_int_range(log_cfg, "max_bytes", 10240, 100 * 1024 * 1024, "logging", errors)
    _check_int_range(log_cfg, "backup_count", 1, 50, "logging", errors)

    web_cfg = data.get("web", {})
    web_host = str(web_cfg.get("host", "127.0.0.1")).strip()
    if not web_host or any(ch.isspace() for ch in web_host):
        errors.append("web.host must be a non-empty hostname or IP without whitespace.")
    elif not is_loopback_host(web_host) and not bool(web_cfg.get("allow_remote_access", False)):
        errors.append(
            "web.host is non-loopback but web.allow_remote_access is false. "
            "Enable allow_remote_access explicitly to bind outside loopback."
        )
    if bool(web_cfg.get("allow_remote_access", False)) and not bool(
        web_cfg.get("authentication_required", True)
    ):
        errors.append("web.authentication_required must be true when allow_remote_access is true.")
    _check_int_range(web_cfg, "port", 1, 65535, "web", errors)
    _check_int_range(web_cfg, "session_timeout_minutes", 5, 43200, "web", errors)
    _check_int_range(web_cfg, "max_request_body_bytes", 4096, 64 * 1024 * 1024, "web", errors)
    _check_int_range(web_cfg, "preview_cache_mb", 8, 2048, "web", errors)
    if str(web_cfg.get("theme", "dark")).lower() not in VALID_THEMES:
        errors.append(f"web.theme must be one of {sorted(VALID_THEMES)}.")
    if not isinstance(web_cfg.get("allowed_hosts", []), list):
        errors.append("web.allowed_hosts must be a list of hostnames.")

    mon_cfg = data.get("monitoring", {})
    _check_int_range(mon_cfg, "refresh_interval_seconds", 2, 3600, "monitoring", errors)

    ana_cfg = data.get("analytics", {})
    _check_int_range(ana_cfg, "default_date_range", 1, 365, "analytics", errors)

    sch_cfg = data.get("scheduler", {})
    if not isinstance(sch_cfg.get("preferred_delivery_hours", []), list):
        errors.append("scheduler.preferred_delivery_hours must be a list of hours (0-23).")
    else:
        for h in sch_cfg.get("preferred_delivery_hours", []):
            if not isinstance(h, int) or isinstance(h, bool) or h < 0 or h > 23:
                errors.append(f"scheduler.preferred_delivery_hours entry {h!r} must be 0-23.")
    valid_days = {"mon", "tue", "wed", "thu", "fri", "sat", "sun"}
    active_days = sch_cfg.get("active_days", [])
    if not isinstance(active_days, list) or not all(
        str(d).strip().lower() in valid_days for d in active_days
    ):
        errors.append("scheduler.active_days entries must be in mon..sun.")

    if errors:
        raise ConfigError("Invalid configuration:\n- " + "\n- ".join(errors))


def _check_int_range(
    section: dict[str, Any],
    key: str,
    minimum: int,
    maximum: int,
    section_name: str,
    errors: list[str],
) -> None:
    value = section.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        errors.append(f"{section_name}.{key} must be an integer, got {value!r}.")
        return
    if value < minimum or value > maximum:
        errors.append(f"{section_name}.{key} must be between {minimum} and {maximum}, got {value}.")


class ConfigManager:
    """Loads, initializes, updates, and migrates RepoFlux configuration."""

    def __init__(self, home: str | Path | None = None) -> None:
        self.home = resolve_home_dir(home)

    def ensure_initialized(self) -> RepoFluxConfig:
        base_paths = RuntimePaths.from_home(self.home)
        base_paths.ensure_dirs()
        if not base_paths.config_file.is_file():
            self.save_config_dict(deepcopy(DEFAULT_CONFIG), base_paths.config_file)
        if not base_paths.env_file.is_file():
            write_env_file(base_paths.env_file, Credentials().to_env_dict())
        CategoryRegistry(base_paths.categories_file).ensure_initialized()
        return self.load(ensure_dirs=True)

    def load(self, *, ensure_dirs: bool = False, apply_env: bool = True) -> RepoFluxConfig:
        base_paths = RuntimePaths.from_home(self.home)
        raw: dict[str, Any] = {}
        if base_paths.config_file.is_file():
            try:
                loaded = yaml.safe_load(base_paths.config_file.read_text(encoding="utf-8"))
            except yaml.YAMLError as exc:
                raise ConfigError(f"Failed to parse {base_paths.config_file}: {exc}") from exc
            if loaded is not None:
                if not isinstance(loaded, dict):
                    raise ConfigError(f"{base_paths.config_file} must contain a YAML mapping.")
                raw = loaded

        merged, _ = migrate_config_dict(raw)

        file_env = parse_env_file(base_paths.env_file)
        combined_env = dict(file_env)
        if apply_env:
            for k, v in os.environ.items():
                if (
                    k.startswith(("REPOFLUX_", "GITHUB_TOKEN_"))
                    or k
                    in {
                        "GITHUB_TOKEN",
                        "TELEGRAM_BOT_TOKEN",
                        "TELEGRAM_CHAT_ID",
                        "TELEGRAM_BOT_USERNAME",
                        "TELEGRAM_AUTHORIZED_USER_IDS",
                    }
                ) and v != "":
                    combined_env[k] = v

        if apply_env:
            merged = _apply_env_overrides(merged, combined_env)

        # Normalize enum fields to lowercase/uppercase canonical forms.
        merged["discovery"]["mode"] = str(merged["discovery"].get("mode", "balanced")).lower()
        merged["screenshot"]["theme"] = str(merged["screenshot"]["theme"]).lower()
        merged["screenshot"]["preset"] = str(merged["screenshot"].get("preset", "default")).lower()
        merged["screenshot"]["capture_mode"] = str(
            merged["screenshot"].get("capture_mode", "combined")
        ).lower()
        merged["screenshot"]["format"] = str(merged["screenshot"]["format"]).lower()
        merged["screenshot"]["backend"] = str(merged["screenshot"]["backend"]).lower()
        merged["screenshot"]["no_sandbox"] = str(merged["screenshot"]["no_sandbox"]).lower()
        merged["packaging"]["format"] = str(merged["packaging"].get("format", "zip")).lower()
        merged["telegram"]["delivery_mode"] = str(
            merged["telegram"].get("delivery_mode", "folder")
        ).lower()
        merged["updates"]["channel"] = str(merged["updates"]["channel"]).lower()
        merged["updates"]["signature_backend"] = str(merged["updates"]["signature_backend"]).lower()
        merged["logging"]["level"] = str(merged["logging"]["level"]).upper()
        merged["web"]["theme"] = str(merged["web"].get("theme", "dark")).lower()
        merged["web"]["host"] = str(merged["web"].get("host", "127.0.0.1")).strip() or "127.0.0.1"
        if isinstance(merged.get("scheduler", {}).get("active_days"), list):
            merged["scheduler"]["active_days"] = [
                str(d).strip().lower() for d in merged["scheduler"]["active_days"]
            ]

        validate_config(merged)

        extra_tokens: dict[str, str] = {}
        for k, v in combined_env.items():
            if k.startswith("GITHUB_TOKEN_") and v.strip():
                suffix = k[len("GITHUB_TOKEN_") :].strip().upper()
                if suffix and suffix != "DEFAULT":
                    extra_tokens[suffix] = v.strip()

        auth_users_raw = combined_env.get("TELEGRAM_AUTHORIZED_USER_IDS", "")
        auth_users = [u.strip() for u in auth_users_raw.split(",") if u.strip()]
        creds = Credentials(
            github_token=combined_env.get("GITHUB_TOKEN", "").strip(),
            github_tokens=extra_tokens,
            telegram_bot_token=combined_env.get("TELEGRAM_BOT_TOKEN", "").strip(),
            telegram_chat_id=combined_env.get("TELEGRAM_CHAT_ID", "").strip(),
            telegram_bot_username=(
                combined_env.get("TELEGRAM_BOT_USERNAME", "").strip().lstrip("@")
                or str(merged["telegram"].get("bot_username", DEFAULT_BOT_USERNAME)).lstrip("@")
                or DEFAULT_BOT_USERNAME
            ),
            telegram_authorized_user_ids=auth_users,
        )
        creds.register_for_redaction()

        paths = RuntimePaths.from_home(
            self.home,
            custom_repositories_dir=merged["storage"].get("repositories_dir"),
            custom_packages_dir=merged["storage"].get("packages_dir"),
        )
        if ensure_dirs:
            paths.ensure_dirs()
        return RepoFluxConfig(data=merged, paths=paths, credentials=creds)

    def save_config_dict(self, data: dict[str, Any], target: Path | None = None) -> Path:
        validate_config(data)
        dest = target or RuntimePaths.from_home(self.home).config_file
        header = "# RepoFlux runtime configuration (secrets belong in .env, not here)\n"
        content = header + yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
        return write_private_file(dest, content, mode=0o600)

    def save_credentials(self, creds: Credentials) -> Path:
        dest = RuntimePaths.from_home(self.home).env_file
        creds.register_for_redaction()
        return write_env_file(dest, creds.to_env_dict())

    def migrate_on_disk(self) -> bool:
        paths = RuntimePaths.from_home(self.home)
        if not paths.config_file.is_file():
            return False
        raw = yaml.safe_load(paths.config_file.read_text(encoding="utf-8")) or {}
        migrated, changed = migrate_config_dict(raw)
        if changed:
            # Save a timestamped backup of the pre-migration config before overwriting.
            try:
                from repoflux.utils import utc_now

                ensure_private_dir(paths.backups_dir, mode=0o700)
                bak = (
                    paths.backups_dir
                    / f"config-v{raw.get('config_version', 1)}-backup-{utc_now().strftime('%Y%m%dT%H%M%SZ')}.yaml"
                )
                if not bak.exists():
                    write_private_file(
                        bak,
                        paths.config_file.read_text(encoding="utf-8"),
                        mode=0o600,
                    )
            except OSError:
                pass
            self.save_config_dict(migrated, paths.config_file)
        return changed

    def set_capture_mode(self, mode: str) -> RepoFluxConfig:
        """Persist a FluxCapture V3 capture mode (full, vertical, combined, readme, extended)."""
        norm = str(mode or "").strip().lower()
        if norm not in VALID_CAPTURE_MODES:
            raise ConfigError(
                f"Unsupported capture mode {mode!r}. Choose from: {', '.join(sorted(VALID_CAPTURE_MODES))}."
            )
        cfg = self.load(apply_env=False)
        data = deepcopy(cfg.data)
        data["screenshot"]["capture_mode"] = norm
        validate_config(data)
        self.save_config_dict(data)
        return self.load()

    def set_delivery_mode(self, mode: str) -> RepoFluxConfig:
        """Persist a Telegram V3 delivery mode (folder, screenshots, full, complete, preview)."""
        norm = str(mode or "").strip().lower()
        if norm not in VALID_DELIVERY_MODES:
            raise ConfigError(
                f"Unsupported delivery mode {mode!r}. Choose from: {', '.join(sorted(VALID_DELIVERY_MODES))}."
            )
        cfg = self.load(apply_env=False)
        data = deepcopy(cfg.data)
        data["telegram"]["delivery_mode"] = norm
        validate_config(data)
        self.save_config_dict(data)
        return self.load()

    def set_mode(self, mode: str) -> RepoFluxConfig:
        """Apply a named adaptive scheduler mode (``eco``, ``balanced``, ``active``, ``turbo``, ``custom``)."""
        norm = str(mode or "").strip().lower()
        if norm not in VALID_SCHEDULER_MODES:
            raise ConfigError(
                f"Unsupported mode {mode!r}. Choose from: {', '.join(sorted(VALID_SCHEDULER_MODES))}."
            )
        cfg = self.load(apply_env=False)
        data = deepcopy(cfg.data)
        data["discovery"]["mode"] = norm
        if norm in SCHEDULER_MODE_INTERVALS:
            data["discovery"]["scan_interval_seconds"] = SCHEDULER_MODE_INTERVALS[norm]
        validate_config(data)
        self.save_config_dict(data)
        return self.load()

    def update_github_token(
        self, token: str, *, profile: str = "default", activate: bool = False
    ) -> None:
        """Store or replace a GitHub token for *profile* in the private ``.env`` file."""
        cfg = self.load(apply_env=False)
        prof = str(profile or "default").strip().lower()
        if prof == "default":
            cfg.credentials.github_token = token.strip()
        else:
            key = sanitize_profile_name(prof)
            if token.strip():
                cfg.credentials.github_tokens[key] = token.strip()
            else:
                cfg.credentials.github_tokens.pop(key, None)
        self.save_credentials(cfg.credentials)
        if activate:
            data = deepcopy(cfg.data)
            data["github"]["active_profile"] = (
                "default" if prof == "default" else sanitize_profile_name(prof).lower()
            )
            self.save_config_dict(data)

    def get_value(self, dotted_key: str) -> Any:
        cfg = self.load(apply_env=True)
        node: Any = cfg.data
        for part in dotted_key.split("."):
            if isinstance(node, dict) and part in node:
                node = node[part]
            else:
                raise ConfigError(f"Unknown configuration key: {dotted_key!r}")
        return node

    def set_value(self, dotted_key: str, raw_value: str) -> Any:
        cfg = self.load(apply_env=False)
        data = deepcopy(cfg.data)
        parts = dotted_key.split(".")
        if len(parts) < 2:
            raise ConfigError("Configuration key must be dotted (e.g. discovery.minimum_stars).")
        node: Any = data
        for part in parts[:-1]:
            if isinstance(node, dict) and part in node:
                node = node[part]
            else:
                raise ConfigError(f"Unknown configuration key: {dotted_key!r}")
        leaf = parts[-1]
        if not isinstance(node, dict) or leaf not in node:
            raise ConfigError(f"Unknown configuration key: {dotted_key!r}")
        parsed = yaml.safe_load(raw_value)
        node[leaf] = parsed
        validate_config(data)
        self.save_config_dict(data)
        return parsed
