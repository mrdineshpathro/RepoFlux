"""Resumable component upload planning and pre-upload validation for Telegram Delivery V3."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from repoflux.delivery.delivery_tracker import (
    COMPONENT_ARCHIVE,
    COMPONENT_FULL_IMAGE,
    COMPONENT_LINK,
    COMPONENT_PREVIEW_GROUP,
    COMPONENT_SCREENSHOT,
    DELIVERED_STATUSES,
    DeliveryComponentSpec,
)
from repoflux.packaging.archive_splitter import ArchivePart
from repoflux.packaging.archive_validator import verify_zip_archive
from repoflux.packaging.folder_manager import RepositoryFolder


@dataclass(frozen=True)
class ResumeUploadPlan:
    """Remaining delivery components after skipping already-confirmed messages/parts."""

    all_components: tuple[DeliveryComponentSpec, ...]
    pending_components: tuple[DeliveryComponentSpec, ...]
    already_sent_keys: tuple[str, ...]
    uncertain_keys: tuple[str, ...]
    confirmed_link_message_id: int | None = None
    validation_errors: list[str] = field(default_factory=list)

    @property
    def is_complete(self) -> bool:
        return (
            len(self.all_components) > 0
            and len(self.pending_components) == 0
            and len(self.uncertain_keys) == 0
            and not self.validation_errors
        )


def build_delivery_plan(
    *,
    canonical_url: str,
    delivery_mode: str,
    folder: RepositoryFolder | None = None,
    parts: list[ArchivePart] | None = None,
    package_id: int | None = None,
    send_preview_media: bool = False,
    media_group_size: int = 10,
) -> list[DeliveryComponentSpec]:
    """Build the ordered list of Telegram message components for a given delivery mode.

    Supported modes:
      - ``folder`` (default): Msg 1 canonical URL, Msg 2+ verified ZIP archive part(s),
        optional Msg 3 preview media group (only when ``send_preview_media=True``).
      - ``screenshots``: Msg 1 canonical URL, then 9:16 vertical screenshot PNGs in batches.
      - ``full``: Msg 1 canonical URL, then ``full_repository.png`` as uncompressed document.
      - ``complete``: Msg 1 canonical URL, ZIP archive part(s), ``full_repository.png``, and
        9:16 vertical screenshot batches.
      - ``preview``: Msg 1 canonical URL, plus first 9:16 screenshot as document/preview.

    No captions, marketing copy, or generated metadata are ever added.
    """
    mode = str(delivery_mode or "folder").strip().lower()
    group_size = max(1, min(10, int(media_group_size)))
    specs: list[DeliveryComponentSpec] = [
        DeliveryComponentSpec(
            component_type=COMPONENT_LINK,
            component_key="link",
            payload_text=canonical_url.strip(),
        )
    ]

    archive_parts = list(parts or [])
    full_file = (
        folder.full_screenshot_file if (folder and folder.full_screenshot_file.is_file()) else None
    )
    shots = folder.list_vertical_screenshots() if folder else []

    if mode in {"folder", "complete"}:
        for p in archive_parts:
            key = "archive" if len(archive_parts) == 1 else f"archive_part_{p.part_number:03d}"
            specs.append(
                DeliveryComponentSpec(
                    component_type=COMPONENT_ARCHIVE,
                    component_key=key,
                    file_path=p.path,
                    package_id=package_id,
                    part_number=p.part_number,
                )
            )
        if mode == "folder" and send_preview_media and shots:
            for idx in range(0, len(shots), group_size):
                batch = tuple(shots[idx : idx + group_size])
                bnum = (idx // group_size) + 1
                specs.append(
                    DeliveryComponentSpec(
                        component_type=COMPONENT_PREVIEW_GROUP,
                        component_key=f"preview_group_{bnum:02d}",
                        media_paths=batch,
                    )
                )

    if mode in {"full", "complete"} and full_file is not None:
        specs.append(
            DeliveryComponentSpec(
                component_type=COMPONENT_FULL_IMAGE,
                component_key="full_image",
                file_path=full_file,
            )
        )

    if mode in {"screenshots", "complete"} and shots:
        for idx in range(0, len(shots), group_size):
            batch = tuple(shots[idx : idx + group_size])
            if len(batch) == 1:
                specs.append(
                    DeliveryComponentSpec(
                        component_type=COMPONENT_SCREENSHOT,
                        component_key=f"screenshot_{idx + 1:03d}",
                        file_path=batch[0],
                    )
                )
            else:
                bnum = (idx // group_size) + 1
                specs.append(
                    DeliveryComponentSpec(
                        component_type=COMPONENT_PREVIEW_GROUP,
                        component_key=f"screenshot_group_{bnum:02d}",
                        media_paths=batch,
                    )
                )

    if mode == "preview" and shots:
        specs.append(
            DeliveryComponentSpec(
                component_type=COMPONENT_SCREENSHOT,
                component_key="screenshot_001",
                file_path=shots[0],
            )
        )

    return specs


def compute_resume_plan(
    specs: list[DeliveryComponentSpec],
    existing_rows: dict[str, dict[str, Any]],
    *,
    max_upload_bytes: int,
    confirmed_link_message_id: int | None = None,
    expected_top_folder: str | None = None,
    verify_archives: bool = True,
) -> ResumeUploadPlan:
    """Filter *specs* down to unsent components and verify every pending file before upload.

    Already-``sent`` components are skipped (never duplicated). ``uncertain`` components are
    held back unless an operator explicitly confirms/retries them.
    """
    pending: list[DeliveryComponentSpec] = []
    sent_keys: list[str] = []
    uncertain_keys: list[str] = []
    errors: list[str] = []
    link_msg_id = confirmed_link_message_id

    for spec in specs:
        row = existing_rows.get(spec.component_key) or {}
        st = str(row.get("status", "pending"))
        if st in DELIVERED_STATUSES:
            sent_keys.append(spec.component_key)
            if spec.component_key == "link" and row.get("telegram_message_id"):
                link_msg_id = int(row["telegram_message_id"])
            continue
        if st == "uncertain":
            uncertain_keys.append(spec.component_key)
            continue

        # Validate file presence, integrity, and Telegram upload size limit prior to sending.
        if spec.file_path is not None:
            fp: Path = spec.file_path
            if not fp.is_file():
                errors.append(f"Missing file for component {spec.component_key}: {fp}")
                continue
            fsize = fp.stat().st_size
            if fsize <= 0:
                errors.append(f"Empty file for component {spec.component_key}: {fp}")
                continue
            if fsize > int(max_upload_bytes):
                errors.append(
                    f"Component {spec.component_key} ({fsize} bytes) exceeds Telegram upload limit ({max_upload_bytes} bytes)."
                )
                continue
            if spec.component_type == COMPONENT_ARCHIVE and verify_archives:
                chk = verify_zip_archive(fp, expected_top_folder=expected_top_folder)
                if not chk.valid:
                    errors.append(
                        f"Archive {fp.name} failed pre-upload integrity check: {'; '.join(chk.errors)}"
                    )
                    continue
        elif spec.media_paths:
            if len(spec.media_paths) > 10:
                errors.append(
                    f"Media group {spec.component_key} has {len(spec.media_paths)} items (Telegram max is 10)."
                )
                continue
            for mp in spec.media_paths:
                if not mp.is_file():
                    errors.append(f"Missing media item for {spec.component_key}: {mp}")
                elif mp.stat().st_size > int(max_upload_bytes):
                    errors.append(
                        f"Media item {mp.name} ({mp.stat().st_size} bytes) exceeds Telegram upload limit ({max_upload_bytes} bytes)."
                    )

        pending.append(spec)

    return ResumeUploadPlan(
        all_components=tuple(specs),
        pending_components=tuple(pending),
        already_sent_keys=tuple(sent_keys),
        uncertain_keys=tuple(uncertain_keys),
        confirmed_link_message_id=link_msg_id,
        validation_errors=errors,
    )
