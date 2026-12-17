"""Resumable capture checkpointing and crash recovery for FluxCapture V3."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from repoflux.capture._png import read_png_dimensions
from repoflux.capture.image_validator import ImageQualityValidator
from repoflux.capture.stitch import TileSpec
from repoflux.database import Database
from repoflux.security import compute_sha256, ensure_private_dir, write_private_file


@dataclass(frozen=True)
class ResumeState:
    """Validated saved tile progress usable to continue an interrupted capture."""

    resumed: bool
    last_y_offset: int = 0
    last_segment_num: int = 0
    tiles: tuple[TileSpec, ...] = ()
    tile_records: tuple[dict[str, Any], ...] = ()
    reason: str = "fresh"


class CaptureResumeManager:
    """Persists and validates capture checkpoints across Termux/Android process restarts.

    Stores checkpoints in SQLite ``capture_checkpoints`` (and mirrors to a private JSON
    file under ``tmp_dir`` when ``db`` is omitted).
    """

    def __init__(
        self,
        db: Database | None = None,
        *,
        checkpoint_dir: Path | None = None,
        min_tile_bytes: int = 1000,
    ) -> None:
        self.db = db
        self.checkpoint_dir = checkpoint_dir
        self.min_tile_bytes = int(min_tile_bytes)

    def _sidecar_path(self, github_id: int, page_kind: str) -> Path | None:
        if self.checkpoint_dir is None:
            return None
        safe_kind = "".join(c if c.isalnum() or c in "_-" else "_" for c in page_kind)
        return self.checkpoint_dir / f"ckpt_{int(github_id)}_{safe_kind}.json"

    def save(
        self,
        *,
        github_id: int,
        page_kind: str,
        url: str,
        content_fingerprint: str,
        last_y_offset: int,
        last_segment_num: int,
        page_height: int,
        viewport_width: int,
        viewport_height: int,
        theme: str,
        capture_mode: str,
        tile_records: list[dict[str, Any]],
        job_id: int | None = None,
    ) -> None:
        state = {"tiles": tile_records}
        if self.db is not None:
            self.db.upsert_capture_checkpoint(
                github_id=github_id,
                page_kind=page_kind,
                url=url,
                content_fingerprint=content_fingerprint,
                last_y_offset=last_y_offset,
                last_segment_num=last_segment_num,
                page_height=page_height,
                viewport_width=viewport_width,
                viewport_height=viewport_height,
                theme=theme,
                capture_mode=capture_mode,
                state=state,
                job_id=job_id,
            )
        sidecar = self._sidecar_path(github_id, page_kind)
        if sidecar is not None:
            ensure_private_dir(sidecar.parent, mode=0o700)
            payload = {
                "github_id": int(github_id),
                "job_id": job_id,
                "page_kind": page_kind,
                "url": url,
                "content_fingerprint": content_fingerprint,
                "last_y_offset": int(last_y_offset),
                "last_segment_num": int(last_segment_num),
                "page_height": int(page_height),
                "viewport_width": int(viewport_width),
                "viewport_height": int(viewport_height),
                "theme": theme,
                "capture_mode": capture_mode,
                "state": state,
            }
            write_private_file(sidecar, json.dumps(payload, indent=2), mode=0o600)

    def load_raw(self, github_id: int, page_kind: str = "landing") -> dict[str, Any] | None:
        if self.db is not None:
            row = self.db.get_capture_checkpoint(github_id, page_kind)
            if row is not None:
                return row
        sidecar = self._sidecar_path(github_id, page_kind)
        if sidecar is not None and sidecar.is_file():
            try:
                data = json.loads(sidecar.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else None
            except (OSError, ValueError):
                return None
        return None

    def clear(self, github_id: int, page_kind: str | None = None) -> None:
        if self.db is not None:
            self.db.delete_capture_checkpoint(github_id, page_kind)
        if self.checkpoint_dir is not None:
            if page_kind is None:
                for p in self.checkpoint_dir.glob(f"ckpt_{int(github_id)}_*.json"):
                    p.unlink(missing_ok=True)
            else:
                sidecar = self._sidecar_path(github_id, page_kind)
                if sidecar is not None:
                    sidecar.unlink(missing_ok=True)

    def try_resume(
        self,
        *,
        github_id: int,
        page_kind: str,
        url: str,
        content_fingerprint: str,
        page_height: int,
        viewport_width: int,
        viewport_height: int,
        theme: str,
        capture_mode: str,
    ) -> ResumeState:
        """Load and strictly validate a saved checkpoint.

        Refuses to resume (and instructs caller to recapture from scratch) if the page
        fingerprint, dimensions, theme, or capture mode changed — preventing stitching
        incompatible versions of a webpage.
        """
        raw = self.load_raw(github_id, page_kind)
        if raw is None:
            return ResumeState(False, reason="no checkpoint")

        if str(raw.get("url", "")) != str(url):
            self.clear(github_id, page_kind)
            return ResumeState(False, reason="checkpoint URL mismatch; recapturing")
        if str(raw.get("content_fingerprint") or "") != str(content_fingerprint):
            self.clear(github_id, page_kind)
            return ResumeState(False, reason="page content changed; recapturing")
        if (
            int(raw.get("page_height", 0)) != int(page_height)
            or int(raw.get("viewport_width", 0)) != int(viewport_width)
            or int(raw.get("viewport_height", 0)) != int(viewport_height)
        ):
            self.clear(github_id, page_kind)
            return ResumeState(False, reason="page layout dimensions changed; recapturing")
        if str(raw.get("theme", "")) != str(theme) or str(raw.get("capture_mode", "")) != str(
            capture_mode
        ):
            self.clear(github_id, page_kind)
            return ResumeState(False, reason="theme or capture_mode changed; recapturing")

        state = raw.get("state") or {}
        records = list(state.get("tiles") or [])
        if not records:
            return ResumeState(False, reason="checkpoint contains no saved tiles")

        validator = ImageQualityValidator(
            min_bytes=self.min_tile_bytes, min_stddev=0.0, min_unique_colors=1
        )
        valid_tiles: list[TileSpec] = []
        valid_records: list[dict[str, Any]] = []
        last_y = 0
        for rec in records:
            fp = Path(str(rec.get("path", "")))
            if not fp.is_file():
                break
            expected_sha = rec.get("sha256")
            if expected_sha and compute_sha256(fp) != expected_sha:
                break
            try:
                tw, th = read_png_dimensions(fp)
            except Exception:
                break
            if tw != int(viewport_width):
                break
            chk = validator.validate_image(
                fp,
                expected_width=int(viewport_width),
                expected_height=th,
                min_bytes=self.min_tile_bytes,
                compute_hashes=False,
                allow_sparse_final=True,
            )
            if not chk.valid:
                break
            y_off = int(rec.get("y_offset", 0))
            valid_tiles.append(
                TileSpec(
                    path=fp,
                    y_offset=y_off,
                    height=th,
                    trim_top=int(rec.get("trim_top", 0)),
                    trim_bottom=int(rec.get("trim_bottom", 0)),
                )
            )
            valid_records.append(rec)
            last_y = max(last_y, y_off)

        if not valid_tiles:
            self.clear(github_id, page_kind)
            return ResumeState(
                False, reason="saved checkpoint tiles failed validation; recapturing"
            )

        return ResumeState(
            resumed=True,
            last_y_offset=last_y,
            last_segment_num=len(valid_tiles),
            tiles=tuple(valid_tiles),
            tile_records=tuple(valid_records),
            reason=f"resumed {len(valid_tiles)} validated tile(s)",
        )


def recover_interrupted_captures(db: Database, *, stale_seconds: int = 900) -> dict[str, int]:
    """Mark stale ``in_progress`` capture jobs as ``interrupted`` so they resume on next cycle.

    Preserves all ``capture_checkpoints`` and valid tiles on disk.
    """
    from datetime import timedelta

    from repoflux.utils import to_iso, utc_now, utc_now_iso

    cutoff = to_iso(utc_now() - timedelta(seconds=max(60, int(stale_seconds)))) or utc_now_iso()
    now = utc_now_iso()
    with db.transaction() as conn:
        cur = conn.execute(
            """
            UPDATE capture_jobs
            SET status = 'interrupted',
                stage = 'retry_scheduled',
                last_error = COALESCE(last_error, 'Interrupted by unexpected shutdown; checkpoint preserved.'),
                updated_at = ?
            WHERE status = 'in_progress' AND updated_at < ?
            """,
            (now, cutoff),
        )
        jobs_reset = int(cur.rowcount)
        ckpts = conn.execute("SELECT COUNT(*) FROM capture_checkpoints").fetchone()
        active_ckpts = int(ckpts[0]) if ckpts else 0
    return {"interrupted_jobs_recovered": jobs_reset, "checkpoints_preserved": active_ckpts}
