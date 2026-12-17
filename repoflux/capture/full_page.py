"""Full-page and tiled checkpointed PNG capture for FluxCapture V3."""

from __future__ import annotations

import contextlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from repoflux.capture._png import read_png_dimensions
from repoflux.capture.auto_scroll import ScrollReport
from repoflux.capture.capture_resume import CaptureResumeManager
from repoflux.capture.stitch import TileSpec, stitch_vertical_tiles
from repoflux.logger import get_logger
from repoflux.screenshot import ScreenshotError
from repoflux.security import compute_sha256, ensure_private_dir

log = get_logger("capture.full_page")


@dataclass(frozen=True)
class FullPageCaptureResult:
    """Outcome of capturing one rendered webpage (single PNG and/or ordered viewport tiles)."""

    success: bool
    method: str  # native | tiled-stitched | tiled-only | failed
    full_path: Path | None = None
    width: int = 0
    height: int = 0
    size_bytes: int = 0
    tiles: tuple[TileSpec, ...] = ()
    full_image_unavailable_reason: str | None = None
    resumed_tiles: int = 0
    incomplete: bool = False
    error: str | None = None


def _write_bytes_atomic(path: Path, data: bytes, *, mode: int = 0o600) -> int:
    ensure_private_dir(path.parent, mode=0o700)
    tmp = path.parent / f".{path.name}.tmp.{os.getpid()}"
    try:
        tmp.write_bytes(data)
        with contextlib.suppress(OSError):
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return len(data)


def capture_full_page(
    session: Any,
    scroll_report: ScrollReport,
    *,
    output_path: Path,
    tiles_dir: Path,
    github_id: int,
    url: str,
    page_kind: str = "landing",
    capture_mode: str = "combined",
    max_single_png_height: int = 16_000,
    max_page_height: int = 60_000,
    max_stitch_pixels: int = 65_000_000,
    hide_sticky_elements: bool = True,
    tile_overlap_css: int = 0,
    need_full_png: bool = True,
    clip_rect_css: dict[str, float] | None = None,
    resume_manager: CaptureResumeManager | None = None,
    job_id: int | None = None,
    max_duration_seconds: float = 180.0,
    optimize_png: bool = False,
    on_tile: Any | None = None,
) -> FullPageCaptureResult:
    """Capture an entire page via native CDP full-page capture or resumable viewport tiles.

    1. When the page fits safely inside ``max_single_png_height`` and ``max_stitch_pixels``,
       attempts native ``Page.captureScreenshot(captureBeyondViewport=True)`` first.
    2. Otherwise (or if native capture raises an error / exceeds browser texture caps),
       captures ordered viewport-sized tiles into ``tiles_dir`` with per-tile checkpointing
       and optionally stitches them into ``output_path``.
    3. If a single stitched PNG still exceeds ``max_stitch_pixels`` or ``max_page_height``,
       preserves the ordered tiles intact and records ``full_image_unavailable_reason`` so
       downstream vertical slicing continues without crashing Termux.
    """
    dsf = max(1, int(getattr(session, "device_scale_factor", 1)))
    css_w = int(getattr(session, "css_width", 540))
    css_h = int(getattr(session, "css_height", 960))
    px_w = css_w * dsf
    px_h = css_h * dsf

    # Optional element-scoped capture (e.g. README-only mode).
    if clip_rect_css is not None:
        clip_h_css = max(1.0, float(clip_rect_css["height"]))
        clip_h_px = int(round(clip_h_css * dsf))
        if clip_h_px <= max_single_png_height and (px_w * clip_h_px) <= max_stitch_pixels:
            try:
                raw = session.capture_png(
                    clip={
                        "x": 0.0,
                        "y": max(0.0, float(clip_rect_css["y"])),
                        "width": float(css_w),
                        "height": clip_h_css,
                        "scale": 1.0,
                    },
                    capture_beyond_viewport=True,
                )
                size = _write_bytes_atomic(output_path, raw)
                w, h = read_png_dimensions(output_path)
                return FullPageCaptureResult(
                    success=True,
                    method="native",
                    full_path=output_path,
                    width=w,
                    height=h,
                    size_bytes=size,
                    incomplete=scroll_report.incomplete,
                )
            except ScreenshotError as exc:
                log.warning("README native clip capture failed, falling back to full page: %s", exc)

    total_h_css = max(css_h, int(scroll_report.final_height_css))
    total_h_px = total_h_css * dsf

    # 1. Try native captureBeyondViewport when safely within single-texture caps.
    if (
        total_h_px <= int(max_single_png_height)
        and (px_w * total_h_px) <= int(max_stitch_pixels)
        and not scroll_report.incomplete
    ):
        try:
            session.scroll_to(0)
            session.set_sticky_elements_hidden(False)
            raw = session.capture_png(
                clip={
                    "x": 0.0,
                    "y": 0.0,
                    "width": float(css_w),
                    "height": float(total_h_css),
                    "scale": 1.0,
                },
                capture_beyond_viewport=True,
                timeout=min(120.0, max(30.0, max_duration_seconds)),
            )
            size = _write_bytes_atomic(output_path, raw)
            w, h = read_png_dimensions(output_path)
            if w > 0 and h > 0 and abs(h - total_h_px) <= max(64, dsf * 16):
                if resume_manager is not None:
                    resume_manager.clear(github_id, page_kind)
                return FullPageCaptureResult(
                    success=True,
                    method="native",
                    full_path=output_path,
                    width=w,
                    height=h,
                    size_bytes=size,
                    incomplete=scroll_report.incomplete,
                )
            log.warning(
                "Native capture returned unexpected dimensions %dx%d (expected ~%dx%d); using tiled capture.",
                w,
                h,
                px_w,
                total_h_px,
            )
        except Exception as exc:
            log.warning("Native full-page capture failed (%s); falling back to tiled capture.", exc)

    # 2. Tiled viewport-by-viewport capture with checkpoint resume.
    ensure_private_dir(tiles_dir, mode=0o700)
    capped_h_css = min(total_h_css, max(css_h, int(max_page_height) // dsf))
    incomplete = bool(scroll_report.incomplete or total_h_css > capped_h_css)

    tiles: list[TileSpec] = []
    tile_records: list[dict[str, Any]] = []
    resumed_count = 0
    covered_bottom_px = 0
    next_y_css = 0
    seq = 0

    if resume_manager is not None:
        rstate = resume_manager.try_resume(
            github_id=github_id,
            page_kind=page_kind,
            url=url,
            content_fingerprint=scroll_report.content_fingerprint,
            page_height=total_h_px,
            viewport_width=px_w,
            viewport_height=px_h,
            theme=str(getattr(session, "theme", "dark")),
            capture_mode=capture_mode,
        )
        if rstate.resumed:
            tiles = list(rstate.tiles)
            tile_records = list(rstate.tile_records)
            resumed_count = len(tiles)
            seq = rstate.last_segment_num
            last_tile = tiles[-1]
            covered_bottom_px = last_tile.y_offset + last_tile.height
            next_y_css = max(0, (covered_bottom_px // dsf) - int(tile_overlap_css))
            log.info(
                "Resumed %d tile(s) for github_id=%d page=%s at y=%dpx.",
                resumed_count,
                github_id,
                page_kind,
                covered_bottom_px,
            )

    step_css = max(1, css_h - max(0, int(tile_overlap_css)))
    try:
        while covered_bottom_px < capped_h_css * dsf:
            seq += 1
            if seq > 250:
                incomplete = True
                break
            max_scroll_css = max(0, capped_h_css - css_h)
            target_y_css = min(max_scroll_css, next_y_css)
            actual_y_css = session.scroll_to(target_y_css)
            actual_y_px = actual_y_css * dsf

            if hide_sticky_elements and seq > 1:
                session.set_sticky_elements_hidden(True)
            else:
                session.set_sticky_elements_hidden(False)

            raw = session.capture_png(
                clip={
                    "x": 0.0,
                    "y": 0.0,
                    "width": float(css_w),
                    "height": float(css_h),
                    "scale": 1.0,
                },
                capture_beyond_viewport=False,
            )
            tile_path = tiles_dir / f"tile_{seq:04d}.png"
            _write_bytes_atomic(tile_path, raw)
            tw, th = read_png_dimensions(tile_path)

            trim_top = 0 if seq == 1 else min(th, max(0, covered_bottom_px - actual_y_px))

            tile = TileSpec(path=tile_path, y_offset=actual_y_px, height=th, trim_top=trim_top)
            tiles.append(tile)
            tile_records.append(
                {
                    "seq": seq,
                    "path": str(tile_path),
                    "y_offset": actual_y_px,
                    "width": tw,
                    "height": th,
                    "trim_top": trim_top,
                    "trim_bottom": 0,
                    "sha256": compute_sha256(tile_path),
                }
            )
            if on_tile is not None:
                on_tile(seq, tile_path, actual_y_px, tw, th, covered_bottom_px, capped_h_css * dsf)

            new_covered = max(covered_bottom_px, actual_y_px + th)
            if resume_manager is not None:
                resume_manager.save(
                    github_id=github_id,
                    page_kind=page_kind,
                    url=url,
                    content_fingerprint=scroll_report.content_fingerprint,
                    last_y_offset=actual_y_px,
                    last_segment_num=seq,
                    page_height=total_h_px,
                    viewport_width=px_w,
                    viewport_height=px_h,
                    theme=str(getattr(session, "theme", "dark")),
                    capture_mode=capture_mode,
                    tile_records=tile_records,
                    job_id=job_id,
                )

            if new_covered <= covered_bottom_px and seq > 1:
                # Could not advance further (end of scrollable area).
                break
            covered_bottom_px = new_covered
            if actual_y_css >= max_scroll_css:
                break
            next_y_css = actual_y_css + step_css
    finally:
        session.set_sticky_elements_hidden(False)
        session.scroll_to(0)

    if not tiles:
        return FullPageCaptureResult(
            success=False, method="failed", error="No viewport tiles could be captured."
        )

    if not need_full_png:
        if resume_manager is not None and not incomplete:
            resume_manager.clear(github_id, page_kind)
        return FullPageCaptureResult(
            success=True,
            method="tiled-only",
            full_path=None,
            width=px_w,
            height=covered_bottom_px,
            tiles=tuple(tiles),
            full_image_unavailable_reason="Single full-page PNG not requested in vertical mode.",
            resumed_tiles=resumed_count,
            incomplete=incomplete,
        )

    stitched = stitch_vertical_tiles(
        tiles,
        output_path,
        max_height=int(max_page_height),
        max_pixels=int(max_stitch_pixels),
        optimize=optimize_png,
    )
    if stitched.success and stitched.path is not None:
        if resume_manager is not None and not incomplete:
            resume_manager.clear(github_id, page_kind)
        return FullPageCaptureResult(
            success=True,
            method="tiled-stitched",
            full_path=stitched.path,
            width=stitched.width,
            height=stitched.height,
            size_bytes=stitched.size_bytes,
            tiles=tuple(tiles),
            resumed_tiles=resumed_count,
            incomplete=incomplete,
        )

    # Graceful Termux/memory degradation: keep ordered tiles and record unavailability.
    return FullPageCaptureResult(
        success=True,
        method="tiled-only",
        full_path=None,
        width=px_w,
        height=covered_bottom_px,
        tiles=tuple(tiles),
        full_image_unavailable_reason=stitched.reason,
        resumed_tiles=resumed_count,
        incomplete=incomplete,
    )
