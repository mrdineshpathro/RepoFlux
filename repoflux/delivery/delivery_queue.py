"""Delivery queue coordination, retry/resume scheduling, and operator queue inspection."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from repoflux.config import RepoFluxConfig
from repoflux.database import Database
from repoflux.delivery.telegram_sender import SmartDeliveryResult, SmartTelegramSender
from repoflux.packaging.archive_splitter import ArchivePart
from repoflux.packaging.folder_manager import FolderManager
from repoflux.utils import utc_now_iso


class DeliveryQueueManager:
    """Manages pending, partial, retryable, and failed repository deliveries in SQLite."""

    def __init__(self, config: RepoFluxConfig, db: Database) -> None:
        self.config = config
        self.db = db
        self.folders = FolderManager(
            config.paths.repositories_dir,
            date_wise=bool(config.storage.get("date_wise_folders", True)),
        )

    def list_resumable(self, *, limit: int = 50) -> list[dict[str, Any]]:
        """List repositories with partial or retryable delivery components waiting to resume."""
        with self.db.transaction(immediate=False) as conn:
            rows = conn.execute(
                """
                SELECT r.github_id, r.full_name, r.url, r.pipeline_stage, r.delivery_status,
                       r.package_path, r.link_message_id, r.archive_message_id,
                       r.last_error, r.last_seen_at
                FROM repositories r
                WHERE r.delivery_status IN ('pending', 'retry_scheduled', 'failed')
                   OR r.pipeline_stage IN (
                        'link_delivery_pending', 'link_delivered',
                        'archive_delivery_pending', 'archive_delivered',
                        'preview_delivery_pending', 'retry_scheduled'
                   )
                ORDER BY r.last_seen_at ASC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        return [dict(r) for r in rows]

    def list_failed(self, *, limit: int = 50) -> list[dict[str, Any]]:
        """List repositories in failed, uncertain, or retry-scheduled capture/delivery states."""
        with self.db.transaction(immediate=False) as conn:
            rows = conn.execute(
                """
                SELECT github_id, full_name, url, pipeline_stage, screenshot_status,
                       delivery_status, last_error, last_seen_at
                FROM repositories
                WHERE pipeline_stage IN ('failed', 'delivery_uncertain', 'retry_scheduled')
                   OR delivery_status IN ('failed', 'uncertain', 'retry_scheduled')
                   OR screenshot_status IN ('failed')
                ORDER BY last_seen_at DESC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        return [dict(r) for r in rows]

    def _load_package_parts(self, github_id: int) -> tuple[list[ArchivePart], int | None]:
        pkg = self.db.get_latest_package(int(github_id))
        if not pkg or not pkg.get("parts"):
            return [], None
        pkg_id = int(pkg["id"]) if pkg.get("id") is not None else None
        raw_parts = list(pkg["parts"])
        total = len(raw_parts)
        parts: list[ArchivePart] = []
        for rp in raw_parts:
            pnum = int(rp["part_number"])
            fpath = str(rp.get("file_path") or rp.get("part_path") or "")
            parts.append(
                ArchivePart(
                    part_number=pnum,
                    total_parts=total,
                    path=Path(fpath),
                    size_bytes=int(rp.get("size_bytes", 0)),
                    sha256=str(rp.get("sha256") or ""),
                    file_count=int(rp.get("file_count", 0)),
                    members=(),
                )
            )
        return parts, pkg_id

    def resume_one(
        self,
        github_id: int,
        bot: Any,
        *,
        chat_id: str | None = None,
        force_resend: bool = False,
        sleep_fn: Any | None = None,
    ) -> SmartDeliveryResult:
        """Resume delivering the remaining components of one repository."""
        repo = self.db.get_repository(int(github_id))
        if not repo:
            return SmartDeliveryResult(
                False,
                str(self.config.telegram.get("delivery_mode", "folder")),
                error=f"Repository {github_id} not found.",
            )
        owner = str(repo.get("owner") or repo["full_name"].split("/")[0])
        name = str(repo.get("name") or repo["full_name"].split("/")[-1])
        folder = self.folders.find_existing_folder(owner, name, int(github_id))
        parts, pkg_id = self._load_package_parts(int(github_id))

        sender_kwargs: dict[str, Any] = {"db": self.db}
        if sleep_fn is not None:
            sender_kwargs["sleep_fn"] = sleep_fn
        sender = SmartTelegramSender(self.config, bot, **sender_kwargs)
        res = sender.deliver_repository(
            github_id=int(github_id),
            repo_url=str(repo["url"]),
            folder=folder,
            parts=parts,
            package_id=pkg_id,
            chat_id=chat_id,
            force_resend=force_resend,
        )
        self.apply_result_to_repo(
            int(github_id), res, chat_id=chat_id or getattr(bot, "chat_id", "")
        )
        return res

    def apply_result_to_repo(
        self,
        github_id: int,
        res: SmartDeliveryResult,
        *,
        chat_id: str = "",
        task_id: int | None = None,
    ) -> None:
        """Synchronize the v1.1.0 ``repositories`` delivery columns with a v1.2.0 outcome."""
        gid = int(github_id)
        now = utc_now_iso()
        if res.success:
            if task_id is not None:
                self.db.complete_delivery_task(
                    int(task_id), gid, message_id=res.primary_message_id, chat_id=str(chat_id)
                )
            else:
                with self.db.transaction() as conn:
                    conn.execute(
                        """
                        UPDATE repositories SET
                            delivery_status = 'delivered',
                            telegram_message_id = ?,
                            telegram_chat_id = ?,
                            delivered_at = ?,
                            last_error = NULL
                        WHERE github_id = ?
                        """,
                        (res.primary_message_id, str(chat_id), now, gid),
                    )
                    conn.execute(
                        """
                        UPDATE task_queue SET status='completed', lifecycle_state='delivered',
                            locked_at=NULL, worker_id=NULL, last_error=NULL, updated_at=?
                        WHERE github_id=? AND task_type='delivery' AND status!='completed'
                        """,
                        (now, gid),
                    )
                    row = conn.execute(
                        "SELECT full_name, url FROM repositories WHERE github_id = ?", (gid,)
                    ).fetchone()
                    conn.execute(
                        """
                        INSERT INTO delivery_history (
                            github_id, full_name, url, telegram_chat_id, telegram_message_id,
                            outcome, source, delivered_at, recorded_at
                        ) VALUES (?, ?, ?, ?, ?, 'delivered', 'resume', ?, ?)
                        """,
                        (
                            gid,
                            row["full_name"] if row else str(gid),
                            row["url"] if row else "",
                            str(chat_id),
                            res.primary_message_id,
                            now,
                            now,
                        ),
                    )
        elif res.delivery_uncertain:
            if task_id is not None:
                self.db.mark_delivery_uncertain(
                    int(task_id), gid, res.error or "Ambiguous Telegram delivery outcome."
                )
            else:
                with self.db.transaction() as conn:
                    conn.execute(
                        "UPDATE repositories SET delivery_status='uncertain', last_error=? WHERE github_id=?",
                        ((res.error or "Ambiguous Telegram delivery outcome.")[:1000], gid),
                    )
        else:
            delay = float(max(60, int(res.retry_after or 300)))
            if task_id is not None:
                self.db.fail_task(
                    int(task_id),
                    gid,
                    "delivery",
                    error=res.error or "Delivery failed.",
                    retryable=res.retryable,
                    retry_delay_seconds=delay,
                )
            else:
                st = "retry_scheduled" if res.retryable else "failed"
                with self.db.transaction() as conn:
                    conn.execute(
                        "UPDATE repositories SET delivery_status=?, last_error=? WHERE github_id=?",
                        (st, (res.error or "Delivery failed.")[:1000], gid),
                    )

    def requeue_failed(
        self, *, github_id: int | None = None, include_uncertain: bool = False
    ) -> int:
        """Reset failed delivery (and optionally capture) items back to pending for retry."""
        targets = (
            [int(github_id)]
            if github_id is not None
            else [int(r["github_id"]) for r in self.list_failed(limit=500)]
        )
        count = 0
        for gid in targets:
            repo = self.db.get_repository(gid)
            if not repo:
                continue
            if repo.get("delivery_status") == "uncertain" and not include_uncertain:
                continue
            if repo.get("delivery_status") == "delivered":
                continue
            from repoflux.delivery.delivery_tracker import DeliveryTracker

            DeliveryTracker(self.db).reset_for_resend(
                gid, include_sent=False, include_uncertain=include_uncertain
            )
            with self.db.transaction() as conn:
                if repo.get("screenshot_status") == "failed":
                    conn.execute(
                        "UPDATE repositories SET screenshot_status='pending', pipeline_stage='discovered', last_error=NULL WHERE github_id=?",
                        (gid,),
                    )
                else:
                    conn.execute(
                        "UPDATE repositories SET delivery_status='pending', pipeline_stage='link_delivery_pending', last_error=NULL WHERE github_id=?",
                        (gid,),
                    )
            if repo.get("screenshot_status") == "failed":
                self.db.enqueue_task(gid, "screenshot")
            else:
                self.db.enqueue_task(gid, "delivery")
            count += 1
        return count

    def resume_all(
        self, bot: Any, *, limit: int = 20, chat_id: str | None = None
    ) -> list[dict[str, Any]]:
        """Attempt to resume all resumable deliveries up to *limit* sequentially."""
        items = self.list_resumable(limit=limit)
        outcomes: list[dict[str, Any]] = []
        for item in items:
            gid = int(item["github_id"])
            res = self.resume_one(gid, bot, chat_id=chat_id)
            outcomes.append({"github_id": gid, "full_name": item["full_name"], **res.to_dict()})
        return outcomes
