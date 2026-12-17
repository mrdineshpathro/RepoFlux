"""Telegram Smart Folder Delivery V3 orchestrator (link -> ZIP document -> optional preview)."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from repoflux.config import RepoFluxConfig
from repoflux.database import Database
from repoflux.delivery.delivery_tracker import (
    COMPONENT_ARCHIVE,
    COMPONENT_FULL_IMAGE,
    COMPONENT_LINK,
    COMPONENT_PREVIEW_GROUP,
    COMPONENT_SCREENSHOT,
    DeliveryComponentSpec,
    DeliveryTracker,
)
from repoflux.delivery.upload_resume import build_delivery_plan, compute_resume_plan
from repoflux.logger import get_logger
from repoflux.packaging.archive_splitter import ArchivePart
from repoflux.packaging.folder_manager import RepositoryFolder
from repoflux.security import validate_github_repo_url
from repoflux.telegram_bot import TelegramDeliveryResult

log = get_logger("delivery.telegram_sender")

ProgressCallback = Callable[[str, int, int, int, int], None]


@dataclass
class SmartDeliveryResult:
    """End-to-end outcome of delivering one repository's folder/archive/screenshots via Telegram."""

    success: bool
    delivery_mode: str
    link_message_id: int | None = None
    archive_message_id: int | None = None
    message_ids: dict[str, int | list[int]] = field(default_factory=dict)
    sent_components: list[str] = field(default_factory=list)
    skipped_already_sent: list[str] = field(default_factory=list)
    failed_components: list[str] = field(default_factory=list)
    uncertain_components: list[str] = field(default_factory=list)
    bytes_sent: int = 0
    bytes_total: int = 0
    delivery_uncertain: bool = False
    retryable: bool = False
    retry_after: int | None = None
    error: str | None = None

    @property
    def primary_message_id(self) -> int | None:
        return self.link_message_id or self.archive_message_id

    def to_dict(self) -> dict[str, Any]:
        return {
            "success": self.success,
            "delivery_mode": self.delivery_mode,
            "link_message_id": self.link_message_id,
            "archive_message_id": self.archive_message_id,
            "sent_components": list(self.sent_components),
            "skipped_already_sent": list(self.skipped_already_sent),
            "failed_components": list(self.failed_components),
            "uncertain_components": list(self.uncertain_components),
            "bytes_sent": self.bytes_sent,
            "bytes_total": self.bytes_total,
            "delivery_uncertain": self.delivery_uncertain,
            "retryable": self.retryable,
            "retry_after": self.retry_after,
            "error": self.error,
        }


class SmartTelegramSender:
    """Executes Telegram Smart Folder Delivery V3 for a single repository with resume & idempotency.

    Guarantees:
      - Message 1 contains strictly the canonical GitHub repository URL (no generated captions).
      - Message 2+ sends each verified ZIP archive as an uncompressed Telegram document, replying
        to Message 1 when ``telegram.reply_archive_to_link`` is enabled and the link message ID is known.
      - Never resends already-confirmed link or archive parts on retry.
      - Marks ``delivery_uncertain`` on ambiguous post-send failures rather than blindly duplicating.
    """

    def __init__(
        self,
        config: RepoFluxConfig,
        bot: Any,
        *,
        db: Database | None = None,
        sleep_fn: Any = time.sleep,
    ) -> None:
        self.config = config
        self.bot = bot
        self.db = db
        self.tracker = DeliveryTracker(db)
        self.sleep = sleep_fn

    def _chat_id_for_log(self, chat_id: str | None) -> str:
        return str(chat_id or getattr(self.bot, "chat_id", "") or "")

    def _set_stage(self, github_id: int, stage: str, **kwargs: Any) -> None:
        if self.db is not None and int(github_id) > 0:
            self.db.set_pipeline_stage(int(github_id), stage, **kwargs)

    def _send_one(
        self,
        spec: DeliveryComponentSpec,
        *,
        chat_id: str | None,
        reply_to_message_id: int | None,
        send_as_document: bool,
        disable_preview: bool,
        protect_content: bool,
    ) -> TelegramDeliveryResult:
        if spec.component_type == COMPONENT_LINK:
            text = str(spec.payload_text or "").strip()
            if hasattr(self.bot, "send_repository_link"):
                return self.bot.send_repository_link(
                    text,
                    chat_id=chat_id,
                    disable_web_page_preview=disable_preview,
                    protect_content=protect_content,
                )
            res = self.bot.send_text(str(chat_id or ""), text)
            if isinstance(res, TelegramDeliveryResult):
                return res
            mid = res.get("message_id") if isinstance(res, dict) else None
            return TelegramDeliveryResult(
                outcome="delivered",
                message_id=int(mid) if mid is not None else None,
                bytes_sent=len(text.encode("utf-8")),
            )

        if spec.component_type in {COMPONENT_ARCHIVE, COMPONENT_FULL_IMAGE} and spec.file_path:
            return self.bot.send_document(
                spec.file_path,
                chat_id=chat_id,
                reply_to_message_id=reply_to_message_id,
                protect_content=protect_content,
                mime_type="application/zip"
                if spec.component_type == COMPONENT_ARCHIVE
                else "image/png",
            )

        if spec.component_type == COMPONENT_SCREENSHOT and spec.file_path:
            if send_as_document or not hasattr(self.bot, "send_photo"):
                return self.bot.send_document(
                    spec.file_path,
                    chat_id=chat_id,
                    reply_to_message_id=reply_to_message_id,
                    protect_content=protect_content,
                    mime_type="image/png",
                )
            return self.bot.send_photo(
                spec.file_path,
                chat_id=chat_id,
                reply_to_message_id=reply_to_message_id,
            )

        if spec.component_type == COMPONENT_PREVIEW_GROUP and spec.media_paths:
            media_kind = "document" if send_as_document else "photo"
            if len(spec.media_paths) == 1:
                return self.bot.send_document(
                    spec.media_paths[0],
                    chat_id=chat_id,
                    reply_to_message_id=reply_to_message_id,
                    protect_content=protect_content,
                    mime_type="image/png",
                )
            return self.bot.send_media_group(
                list(spec.media_paths),
                media_type=media_kind,
                chat_id=chat_id,
                reply_to_message_id=reply_to_message_id,
                protect_content=protect_content,
            )

        return TelegramDeliveryResult(
            outcome="failed",
            error=f"Unsupported delivery component: {spec.component_key}",
            retryable=False,
        )

    def deliver_repository(
        self,
        *,
        github_id: int,
        repo_url: str,
        folder: RepositoryFolder | None = None,
        parts: list[ArchivePart] | None = None,
        package_id: int | None = None,
        delivery_mode: str | None = None,
        chat_id: str | None = None,
        force_resend: bool = False,
        on_progress: ProgressCallback | None = None,
    ) -> SmartDeliveryResult:
        """Deliver (or resume delivering) a repository according to *delivery_mode*."""
        tg_cfg = self.config.telegram
        mode = str(delivery_mode or tg_cfg.get("delivery_mode", "folder")).strip().lower()
        clean_url = validate_github_repo_url(repo_url)
        max_upload_bytes = int(tg_cfg.get("max_upload_mb", 48)) * 1024 * 1024
        reply_to_link = bool(tg_cfg.get("reply_archive_to_link", True))
        send_preview = bool(tg_cfg.get("send_preview_media", False))
        send_as_doc = bool(tg_cfg.get("send_as_document", True))
        disable_preview = bool(tg_cfg.get("disable_web_page_preview", True))
        protect_content = bool(tg_cfg.get("protect_content", False))
        group_size = int(tg_cfg.get("media_group_size", 10))
        min_gap_s = max(0.0, float(tg_cfg.get("min_delay_between_messages_seconds", 1.5)))

        if mode in {"folder", "complete"} and not parts:
            return SmartDeliveryResult(
                False,
                mode,
                error="Cannot deliver in folder/complete mode without a verified ZIP archive.",
                retryable=False,
            )

        specs = build_delivery_plan(
            canonical_url=clean_url,
            delivery_mode=mode,
            folder=folder,
            parts=parts,
            package_id=package_id,
            send_preview_media=send_preview,
            media_group_size=group_size,
        )

        if force_resend and int(github_id) > 0:
            self.tracker.reset_for_resend(int(github_id), include_sent=True)

        existing_rows = self.tracker.register_plan(int(github_id), specs, package_id=package_id)
        confirmed_link_id = (
            None if force_resend else self.tracker.get_confirmed_link_message_id(int(github_id))
        )
        plan = compute_resume_plan(
            specs,
            existing_rows,
            max_upload_bytes=max_upload_bytes,
            confirmed_link_message_id=confirmed_link_id,
            expected_top_folder=folder.folder_name if folder else None,
        )

        bytes_total = sum(s.size_bytes for s in specs)
        result = SmartDeliveryResult(
            success=False,
            delivery_mode=mode,
            link_message_id=plan.confirmed_link_message_id,
            skipped_already_sent=list(plan.already_sent_keys),
            uncertain_components=list(plan.uncertain_keys),
            bytes_total=bytes_total,
        )
        if plan.confirmed_link_message_id:
            result.message_ids["link"] = plan.confirmed_link_message_id

        # Populate any already-sent archive message ID from DB rows.
        for key in plan.already_sent_keys:
            row = existing_rows.get(key) or {}
            if row.get("telegram_message_id"):
                mid = int(row["telegram_message_id"])
                result.message_ids[key] = mid
                if key.startswith("archive") and result.archive_message_id is None:
                    result.archive_message_id = mid

        if plan.validation_errors:
            result.error = "; ".join(plan.validation_errors)
            result.retryable = False
            self._set_stage(github_id, "failed")
            return result

        if plan.uncertain_keys:
            result.delivery_uncertain = True
            result.retryable = False
            result.error = (
                "Previous delivery component(s) are in uncertain state "
                f"({', '.join(plan.uncertain_keys)}). Verify in Telegram before retrying."
            )
            self._set_stage(github_id, "delivery_uncertain")
            return result

        if plan.is_complete:
            result.success = True
            self._set_stage(
                github_id,
                "fully_delivered",
                link_message_id=result.link_message_id,
                archive_message_id=result.archive_message_id,
            )
            return result

        target_chat = self._chat_id_for_log(chat_id)
        total_steps = len(plan.pending_components)
        for idx, spec in enumerate(plan.pending_components, start=1):
            if spec.component_type == COMPONENT_LINK:
                self._set_stage(github_id, "link_delivery_pending")
            elif spec.component_type == COMPONENT_ARCHIVE:
                self._set_stage(github_id, "archive_delivery_pending")
            else:
                self._set_stage(github_id, "preview_delivery_pending")

            row = existing_rows.get(spec.component_key) or {}
            comp_id = int(row.get("id", 0))
            reply_id = (
                result.link_message_id
                if (
                    reply_to_link
                    and spec.component_type != COMPONENT_LINK
                    and result.link_message_id
                )
                else None
            )

            resp = self._send_one(
                spec,
                chat_id=chat_id,
                reply_to_message_id=reply_id,
                send_as_document=send_as_doc,
                disable_preview=disable_preview,
                protect_content=protect_content,
            )

            if resp.success:
                sent_bytes = int(resp.bytes_sent or spec.size_bytes)
                result.bytes_sent += sent_bytes
                result.sent_components.append(spec.component_key)
                if resp.message_ids:
                    result.message_ids[spec.component_key] = list(resp.message_ids)
                elif resp.message_id is not None:
                    result.message_ids[spec.component_key] = int(resp.message_id)

                self.tracker.mark_sent(
                    github_id,
                    spec,
                    chat_id=target_chat,
                    message_id=resp.message_id,
                    component_id=comp_id,
                    reply_to_message_id=reply_id,
                    bytes_sent=sent_bytes,
                    file_path=spec.file_path,
                )

                if spec.component_type == COMPONENT_LINK:
                    result.link_message_id = resp.message_id
                    self._set_stage(github_id, "link_delivered", link_message_id=resp.message_id)
                elif spec.component_type == COMPONENT_ARCHIVE:
                    if result.archive_message_id is None:
                        result.archive_message_id = resp.message_id
                    self._set_stage(
                        github_id, "archive_delivered", archive_message_id=result.archive_message_id
                    )

                if on_progress is not None:
                    on_progress(
                        spec.component_key, idx, total_steps, result.bytes_sent, bytes_total
                    )
                if idx < total_steps and min_gap_s > 0:
                    self.sleep(min_gap_s)
                continue

            # Failure path for this component (stop immediately so subsequent parts can resume later).
            self.tracker.mark_failed(
                github_id,
                spec,
                error=resp.error or "Telegram send failed.",
                uncertain=bool(resp.delivery_uncertain),
                component_id=comp_id,
                bytes_sent=int(resp.bytes_sent or 0),
                http_status=resp.http_status,
                file_path=spec.file_path,
                chat_id=target_chat,
            )

            if resp.delivery_uncertain:
                result.uncertain_components.append(spec.component_key)
                result.delivery_uncertain = True
                result.retryable = False
                self._set_stage(github_id, "delivery_uncertain")
            else:
                result.failed_components.append(spec.component_key)
                result.retryable = bool(resp.retryable)
                result.retry_after = resp.retry_after
                self._set_stage(github_id, "retry_scheduled" if resp.retryable else "failed")

            result.error = resp.error or f"Failed to send {spec.component_key}."
            return result

        # All planned components confirmed delivered!
        result.success = True
        self._set_stage(
            github_id,
            "fully_delivered",
            link_message_id=result.link_message_id,
            archive_message_id=result.archive_message_id,
        )
        return result
