"""Component-level delivery state tracking for Telegram Smart Folder Delivery V3."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from repoflux.database import Database
from repoflux.security import compute_sha256

COMPONENT_LINK = "link"
COMPONENT_ARCHIVE = "archive"
COMPONENT_FULL_IMAGE = "full_image"
COMPONENT_SCREENSHOT = "screenshot"
COMPONENT_PREVIEW_GROUP = "preview_group"

DELIVERED_STATUSES = frozenset({"delivered", "sent"})


@dataclass(frozen=True)
class DeliveryComponentSpec:
    """One atomic unit in a repository's Telegram delivery plan."""

    component_type: str
    component_key: str
    file_path: Path | None = None
    payload_text: str | None = None
    package_id: int | None = None
    part_number: int | None = None
    media_paths: tuple[Path, ...] = ()

    @property
    def size_bytes(self) -> int:
        if self.file_path is not None and self.file_path.is_file():
            return self.file_path.stat().st_size
        if self.media_paths:
            return sum(p.stat().st_size for p in self.media_paths if p.is_file())
        if self.payload_text is not None:
            return len(self.payload_text.encode("utf-8"))
        return 0


class DeliveryTracker:
    """Persists per-component Telegram message IDs, statuses, and upload history in SQLite."""

    def __init__(self, db: Database | None) -> None:
        self.db = db

    def register_plan(
        self, github_id: int, specs: list[DeliveryComponentSpec], *, package_id: int | None = None
    ) -> dict[str, dict[str, Any]]:
        """Ensure DB rows exist for every component in *specs* and return existing/new records."""
        if self.db is None or int(github_id) <= 0:
            return {
                s.component_key: {
                    "id": 0,
                    "github_id": int(github_id),
                    "component_type": s.component_type,
                    "component_key": s.component_key,
                    "status": "pending",
                    "telegram_message_id": None,
                }
                for s in specs
            }
        existing_map = {
            row["component_key"]: row for row in self.db.list_delivery_components(int(github_id))
        }
        for seq, spec in enumerate(specs, start=1):
            if spec.component_key not in existing_map:
                sha = (
                    compute_sha256(spec.file_path)
                    if (spec.file_path is not None and spec.file_path.is_file())
                    else None
                )
                self.db.ensure_delivery_component(
                    github_id=int(github_id),
                    component_type=spec.component_type,
                    component_key=spec.component_key,
                    sequence_num=seq,
                    file_path=str(spec.file_path) if spec.file_path else None,
                    size_bytes=spec.size_bytes,
                    sha256=sha,
                    package_id=spec.package_id or package_id,
                )
        return {
            row["component_key"]: row for row in self.db.list_delivery_components(int(github_id))
        }

    def get_confirmed_link_message_id(self, github_id: int) -> int | None:
        if self.db is None or int(github_id) <= 0:
            return None
        for row in self.db.list_delivery_components(int(github_id)):
            if (
                row["component_key"] == "link"
                and str(row.get("status")) in DELIVERED_STATUSES
                and row.get("telegram_message_id")
            ):
                return int(row["telegram_message_id"])
        repo = self.db.get_repository(int(github_id))
        if repo and repo.get("link_message_id"):
            return int(repo["link_message_id"])
        return None

    def mark_sent(
        self,
        github_id: int,
        spec: DeliveryComponentSpec,
        *,
        chat_id: str,
        message_id: int | None,
        component_id: int = 0,
        reply_to_message_id: int | None = None,
        bytes_sent: int = 0,
        file_path: Path | None = None,
    ) -> None:
        if self.db is None or int(github_id) <= 0:
            return
        if component_id:
            self.db.update_delivery_component(
                int(component_id),
                status="delivered",
                telegram_chat_id=str(chat_id),
                telegram_message_id=message_id,
                reply_to_message_id=reply_to_message_id,
                increment_attempts=True,
                size_bytes=bytes_sent,
                last_error=None,
            )
        if spec.package_id is not None and spec.part_number is not None:
            self.db.update_package_part_status(
                int(spec.package_id),
                int(spec.part_number),
                status="delivered",
                telegram_message_id=message_id,
                increment_attempts=True,
            )
        self.db.record_upload_history(
            github_id=int(github_id),
            component_type=spec.component_type,
            outcome="delivered",
            component_id=int(component_id) if component_id else None,
            component_key=spec.component_key,
            file_path=str(file_path) if file_path else None,
            size_bytes=bytes_sent,
            telegram_chat_id=str(chat_id),
            telegram_message_id=message_id,
        )

    def mark_failed(
        self,
        github_id: int,
        spec: DeliveryComponentSpec,
        *,
        error: str,
        uncertain: bool = False,
        component_id: int = 0,
        bytes_sent: int = 0,
        http_status: int | None = None,
        file_path: Path | None = None,
        chat_id: str | None = None,
    ) -> None:
        if self.db is None or int(github_id) <= 0:
            return
        status = "uncertain" if uncertain else "failed"
        if component_id:
            self.db.update_delivery_component(
                int(component_id),
                status=status,
                increment_attempts=True,
                last_error=error[:1000],
            )
        if spec.package_id is not None and spec.part_number is not None:
            self.db.update_package_part_status(
                int(spec.package_id),
                int(spec.part_number),
                status=status,
                last_error=error[:1000],
                increment_attempts=True,
            )
        self.db.record_upload_history(
            github_id=int(github_id),
            component_type=spec.component_type,
            outcome=status,
            component_id=int(component_id) if component_id else None,
            component_key=spec.component_key,
            file_path=str(file_path) if file_path else None,
            size_bytes=bytes_sent,
            telegram_chat_id=chat_id,
            http_status=http_status,
            error=error[:1000],
        )

    def summarize(self, github_id: int) -> dict[str, Any]:
        if self.db is None or int(github_id) <= 0:
            return {
                "total": 0,
                "delivered": 0,
                "pending": 0,
                "failed": 0,
                "uncertain": 0,
                "components": [],
            }
        rows = self.db.list_delivery_components(int(github_id))
        counts = {"delivered": 0, "pending": 0, "failed": 0, "uncertain": 0}
        for r in rows:
            st = str(r.get("status", "pending"))
            if st in DELIVERED_STATUSES:
                counts["delivered"] += 1
            elif st in counts:
                counts[st] += 1
        return {"total": len(rows), **counts, "components": rows}

    def reset_for_resend(
        self, github_id: int, *, include_sent: bool = False, include_uncertain: bool = False
    ) -> int:
        """Reset component rows so an explicit retry/resend can proceed."""
        if self.db is None or int(github_id) <= 0:
            return 0
        if include_sent:
            return self.db.reset_delivery_components_for_resend(int(github_id))
        with self.db.transaction() as conn:
            if include_uncertain:
                cur = conn.execute(
                    "UPDATE delivery_components SET status='pending', last_error=NULL "
                    "WHERE github_id=? AND status IN ('failed', 'uncertain')",
                    (int(github_id),),
                )
            else:
                cur = conn.execute(
                    "UPDATE delivery_components SET status='pending', last_error=NULL "
                    "WHERE github_id=? AND status = 'failed'",
                    (int(github_id),),
                )
            return int(cur.rowcount)
