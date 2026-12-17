"""Pydantic v2 request and validation schemas for the RepoFlux v1.3.0 REST API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class SetupRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=32)
    password: str = Field(..., min_length=8, max_length=256)


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    password: str = Field(..., min_length=1, max_length=256)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(..., min_length=1, max_length=256)
    new_password: str = Field(..., min_length=8, max_length=256)


class ScanRequest(BaseModel):
    dry_run: bool = False
    capture: bool = True
    deliver: bool = True
    max_repositories: int | None = Field(default=None, ge=1, le=200)


class DiscoveryConfigUpdate(BaseModel):
    mode: str | None = None
    modes: list[str] | None = None
    max_repositories_per_scan: int | None = Field(default=None, ge=1, le=200)
    minimum_stars: int | None = Field(default=None, ge=0, le=1_000_000)
    windows: list[str] | None = None
    languages: list[str] | None = None
    keywords: list[str] | None = None
    minimum_viral_score: float | None = Field(default=None, ge=0, le=100)


class CategoryToggleRequest(BaseModel):
    enabled: bool


class DeliverRepoRequest(BaseModel):
    confirm_resend: bool = False
    delivery_mode: Literal["folder", "screenshots", "full", "complete", "preview"] | None = None


class RecaptureRepoRequest(BaseModel):
    capture_mode: Literal["full", "vertical", "combined", "readme", "extended"] | None = None


class BlockRepoRequest(BaseModel):
    reason: str = Field(default="Blocked via web dashboard", max_length=200)
    list_kind: Literal["block", "allow"] = "block"


class FavoriteCreateRequest(BaseModel):
    github_id: int = Field(..., ge=1)
    note: str | None = Field(default=None, max_length=500)


class ManualCaptureRequest(BaseModel):
    url: str = Field(..., min_length=10, max_length=300)
    capture_mode: Literal["full", "vertical", "combined", "readme", "extended"] = "combined"
    theme: Literal["dark", "light"] | None = None
    extra_pages: list[str] | None = None
    send_to_telegram: bool = False
    confirm_resend: bool = False
    sync: bool = False


class CaptureSettingsUpdate(BaseModel):
    capture_mode: Literal["full", "vertical", "combined", "readme", "extended"] | None = None
    width: int | None = Field(default=None, ge=320, le=3840)
    height: int | None = Field(default=None, ge=320, le=3840)
    theme: Literal["dark", "light"] | None = None
    page_zoom: float | None = Field(default=None, ge=0.5, le=2.0)
    overlap_pixels: int | None = Field(default=None, ge=0, le=600)
    timeout_seconds: int | None = Field(default=None, ge=5, le=300)
    max_page_height: int | None = Field(default=None, ge=1000, le=200_000)
    max_screenshots: int | None = Field(default=None, ge=1, le=500)
    auto_scroll: bool | None = None
    wait_for_images: bool | None = None
    wait_for_lazy_images: bool | None = None
    concurrency: int | None = Field(default=None, ge=1, le=4)


class TelegramConfigUpdate(BaseModel):
    enabled: bool | None = None
    delivery_mode: Literal["folder", "screenshots", "full", "complete", "preview"] | None = None
    bot_username: str | None = Field(default=None, max_length=64)
    send_link_separately: bool | None = None
    send_zip_archive: bool | None = None
    send_individual_screenshots: bool | None = None
    send_full_page_separately: bool | None = None
    reply_to_link: bool | None = None
    max_daily_deliveries: int | None = Field(default=None, ge=1, le=5000)
    bot_token: str | None = Field(default=None, max_length=256)
    chat_id: str | None = Field(default=None, max_length=64)


class TelegramTestRequest(BaseModel):
    send_probe: bool = False


class QueuePriorityRequest(BaseModel):
    priority: int = Field(..., ge=-100, le=1000)


class QueueRetryRequest(BaseModel):
    github_id: int | None = None
    confirm_uncertain: bool = False


class ResolveUncertainRequest(BaseModel):
    resolution: Literal["delivered", "retry"]


class WatchlistCreateRequest(BaseModel):
    entry_type: Literal[
        "developer", "organization", "repository", "topic", "keyword", "user", "org"
    ]
    target: str = Field(..., min_length=1, max_length=150)
    notify_new_repos: bool = True
    notify_releases: bool = False
    notify_star_growth: bool = False
    notify_updates: bool = False
    star_growth_threshold: int = Field(default=50, ge=1, le=1_000_000)
    notes: str | None = Field(default=None, max_length=500)


class SchedulerUpdateRequest(BaseModel):
    mode: Literal["eco", "balanced", "active", "turbo", "custom"] | None = None
    scan_interval_seconds: int | None = Field(default=None, ge=300, le=7 * 86400)
    max_daily_deliveries: int | None = Field(default=None, ge=1, le=5000)
    timezone: str | None = None
    preferred_delivery_hours: list[int] | None = None
    active_days: list[str] | None = None
    maintenance_windows: list[str] | None = None
    wifi_only_upload: bool | None = None
    charging_only_capture: bool | None = None
    battery_aware: bool | None = None


class SettingsUpdateRequest(BaseModel):
    sections: dict[str, dict[str, Any]]
    github_token: str | None = Field(default=None, max_length=256)
    telegram_bot_token: str | None = Field(default=None, max_length=256)
    telegram_chat_id: str | None = Field(default=None, max_length=64)


class BackupCreateRequest(BaseModel):
    database_only: bool = False
    include_screenshots: bool = False
    include_secrets: bool = False
    passphrase: str | None = Field(default=None, max_length=256)


class BackupRestoreRequest(BaseModel):
    filename: str = Field(..., min_length=1, max_length=255)
    confirm: bool = False
    restore_secrets: bool = False
    passphrase: str | None = Field(default=None, max_length=256)
    create_safety_backup: bool = True


class UpdateApplyRequest(BaseModel):
    channel: Literal["stable", "beta"] | None = None
    confirm: bool = False
    allow_unsigned: bool = False
    force: bool = False


class UpdateRollbackRequest(BaseModel):
    confirm: bool = False
    restore_data_backup: bool = False
