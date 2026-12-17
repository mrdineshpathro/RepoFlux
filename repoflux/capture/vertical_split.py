"""FluxSlice — Sequential 1080x1920 (9:16) vertical screenshot splitting engine."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from repoflux.capture._png import (
    _pil_image_mod,
    decode_png_rgb,
    encode_png_rgb_atomic,
    read_png_dimensions,
    row_variance_rgb,
    save_pil_atomic,
    theme_padding_color,
)
from repoflux.capture.stitch import TileSpec


@dataclass(frozen=True)
class SliceInfo:
    """Metadata describing one generated vertical screenshot slice."""

    sequence_num: int
    path: Path
    width: int
    height: int
    y_offset: int
    source_height: int
    overlap_px: int
    padded_bottom_px: int
    size_bytes: int


@dataclass(frozen=True)
class SliceResult:
    """Outcome of slicing a full-page image or ordered tile stack into 9:16 PNGs."""

    success: bool
    slices: tuple[SliceInfo, ...] = ()
    expected_count: int = 0
    incomplete: bool = False
    reason: str = "ok"


def estimate_slice_count(
    total_height: int, target_height: int = 1920, overlap_px: int = 120
) -> int:
    """Compute exact unadjusted slice count for a known page height (returns 0 if unknown)."""
    if total_height <= 0 or target_height <= 0:
        return 0
    if total_height <= target_height:
        return 1
    stride = max(1, target_height - max(0, min(overlap_px, target_height - 1)))
    return 1 + math.ceil((total_height - target_height) / stride)


def _find_clean_cut_row_pil(image: Any, proposed_next_y: int, min_y: int, max_y: int) -> int:
    """Pick the row with lowest horizontal luminance variance near *proposed_next_y*."""
    lo = max(min_y, proposed_next_y)
    hi = min(max_y, proposed_next_y)
    if lo >= hi:
        return max(min_y, min(max_y, proposed_next_y))
    return proposed_next_y


def _choose_next_y_from_pil(
    image: Any,
    *,
    current_y: int,
    target_height: int,
    overlap_px: int,
    total_height: int,
    smart_boundary: bool,
) -> int:
    stride = max(1, target_height - overlap_px)
    nominal_next = current_y + stride
    if nominal_next >= total_height:
        return total_height
    if not smart_boundary or overlap_px < 16:
        return nominal_next

    band = min(48, overlap_px // 2)
    # Never advance past current_y + target_height (would skip content) or <= current_y.
    lo = max(current_y + max(1, target_height // 4), nominal_next - band)
    hi = min(current_y + target_height - 1, total_height - 1, nominal_next + band)
    if hi <= lo:
        return nominal_next

    w = image.width
    strip = image.crop((0, lo, w, hi + 1)).convert("RGB")
    raw = strip.tobytes()
    best_y = nominal_next
    best_var = float("inf")
    for offset in range(hi - lo + 1):
        var = row_variance_rgb(raw, w, offset)
        # Prefer closer rows on near-ties so stride remains steady.
        penalty = abs((lo + offset) - nominal_next) * 0.05
        score = var + penalty
        if score < best_var:
            best_var = score
            best_y = lo + offset
    return best_y


def _choose_next_y_from_rgb(
    rgb_data: bytes | bytearray,
    width: int,
    *,
    current_y: int,
    target_height: int,
    overlap_px: int,
    total_height: int,
    smart_boundary: bool,
) -> int:
    stride = max(1, target_height - overlap_px)
    nominal_next = current_y + stride
    if nominal_next >= total_height:
        return total_height
    if not smart_boundary or overlap_px < 16:
        return nominal_next

    band = min(48, overlap_px // 2)
    lo = max(current_y + max(1, target_height // 4), nominal_next - band)
    hi = min(current_y + target_height - 1, total_height - 1, nominal_next + band)
    if hi <= lo:
        return nominal_next

    best_y = nominal_next
    best_var = float("inf")
    for y in range(lo, hi + 1):
        var = row_variance_rgb(rgb_data, width, y)
        score = var + abs(y - nominal_next) * 0.05
        if score < best_var:
            best_var = score
            best_y = y
    return best_y


def slice_image_to_vertical(
    source_path: Path | str,
    output_dir: Path | str,
    *,
    target_width: int = 1080,
    target_height: int = 1920,
    overlap_pixels: int = 120,
    smart_boundary_adjustment: bool = True,
    max_screenshots: int = 80,
    theme: str = "dark",
    pad_color: tuple[int, int, int] | None = None,
    optimize: bool = False,
    compress_level: int = 6,
    filename_prefix: str = "screenshot_",
    clear_existing: bool = True,
) -> SliceResult:
    """Split *source_path* into sequential ``screenshot_001.png`` ... ``target_width x target_height`` PNGs.

    Never stretches images. When the final slice is shorter than ``target_height`` (or the
    source is narrower than ``target_width``), adds neutral background padding.
    """
    src = Path(source_path)
    if not src.is_file():
        return SliceResult(False, reason=f"Source PNG not found: {src}")
    if target_width <= 0 or target_height <= 0:
        return SliceResult(False, reason="Target dimensions must be positive.")
    overlap = max(0, min(int(overlap_pixels), int(target_height) - 1))
    bg = pad_color if pad_color is not None else theme_padding_color(theme)

    try:
        src_w, src_h = read_png_dimensions(src)
    except Exception as exc:
        return SliceResult(False, reason=f"Invalid source PNG: {exc}")
    if src_w <= 0 or src_h <= 0:
        return SliceResult(False, reason=f"Invalid source PNG dimensions: {src_w}x{src_h}")

    expected_count = estimate_slice_count(src_h, target_height, overlap)
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    if clear_existing:
        for old in out_dir.glob(f"{filename_prefix}*.png"):
            old.unlink(missing_ok=True)

    slices: list[SliceInfo] = []
    pil = _pil_image_mod()
    if pil is not None:
        with pil.open(src) as im:
            rgb = im.convert("RGB")
            y = 0
            seq = 0
            prev_bottom = 0
            while y < src_h:
                if seq >= int(max_screenshots):
                    return SliceResult(
                        False,
                        slices=tuple(slices),
                        expected_count=expected_count,
                        incomplete=True,
                        reason=f"Reached max_screenshots limit ({max_screenshots}) before end of page ({y}/{src_h}px).",
                    )
                seq += 1
                crop_bottom = min(src_h, y + target_height)
                actual_h = crop_bottom - y
                padded_h = target_height - actual_h
                actual_overlap = 0 if seq == 1 else max(0, prev_bottom - y)

                canvas = pil.new("RGB", (target_width, target_height), bg)
                if src_w >= target_width:
                    # Center-or-left crop without stretching (consistent x=0 horizontal framing).
                    region = rgb.crop((0, y, target_width, crop_bottom))
                    canvas.paste(region, (0, 0))
                else:
                    region = rgb.crop((0, y, src_w, crop_bottom))
                    pad_x = (target_width - src_w) // 2
                    canvas.paste(region, (pad_x, 0))

                dest = out_dir / f"{filename_prefix}{seq:03d}.png"
                size = save_pil_atomic(
                    dest, canvas, optimize=optimize, compress_level=compress_level
                )
                slices.append(
                    SliceInfo(
                        sequence_num=seq,
                        path=dest,
                        width=target_width,
                        height=target_height,
                        y_offset=y,
                        source_height=actual_h,
                        overlap_px=actual_overlap,
                        padded_bottom_px=padded_h,
                        size_bytes=size,
                    )
                )
                prev_bottom = crop_bottom
                if crop_bottom >= src_h:
                    break
                next_y = _choose_next_y_from_pil(
                    rgb,
                    current_y=y,
                    target_height=target_height,
                    overlap_px=overlap,
                    total_height=src_h,
                    smart_boundary=smart_boundary_adjustment,
                )
                if next_y <= y:
                    next_y = y + max(1, target_height - overlap)
                y = next_y
        return SliceResult(True, tuple(slices), expected_count=len(slices), incomplete=False)

    # Pure-Python fallback.
    img = decode_png_rgb(src)
    src_stride = src_w * 3
    dst_stride = target_width * 3
    copy_w = min(src_w, target_width)
    copy_bytes = copy_w * 3
    pad_x_bytes = ((target_width - src_w) // 2) * 3 if src_w < target_width else 0
    bg_row = bytes(bg) * target_width

    y = 0
    seq = 0
    prev_bottom = 0
    while y < src_h:
        if seq >= int(max_screenshots):
            return SliceResult(
                False,
                slices=tuple(slices),
                expected_count=expected_count,
                incomplete=True,
                reason=f"Reached max_screenshots limit ({max_screenshots}) before end of page ({y}/{src_h}px).",
            )
        seq += 1
        crop_bottom = min(src_h, y + target_height)
        actual_h = crop_bottom - y
        padded_h = target_height - actual_h
        actual_overlap = 0 if seq == 1 else max(0, prev_bottom - y)

        buf = bytearray(bg_row * target_height)
        for row in range(actual_h):
            s_off = (y + row) * src_stride
            d_off = row * dst_stride + pad_x_bytes
            buf[d_off : d_off + copy_bytes] = img.data[s_off : s_off + copy_bytes]

        dest = out_dir / f"{filename_prefix}{seq:03d}.png"
        size = encode_png_rgb_atomic(
            dest, target_width, target_height, buf, optimize=optimize, compress_level=compress_level
        )
        slices.append(
            SliceInfo(
                sequence_num=seq,
                path=dest,
                width=target_width,
                height=target_height,
                y_offset=y,
                source_height=actual_h,
                overlap_px=actual_overlap,
                padded_bottom_px=padded_h,
                size_bytes=size,
            )
        )
        prev_bottom = crop_bottom
        if crop_bottom >= src_h:
            break
        next_y = _choose_next_y_from_rgb(
            img.data,
            src_w,
            current_y=y,
            target_height=target_height,
            overlap_px=overlap,
            total_height=src_h,
            smart_boundary=smart_boundary_adjustment,
        )
        if next_y <= y:
            next_y = y + max(1, target_height - overlap)
        y = next_y
    return SliceResult(True, tuple(slices), expected_count=len(slices), incomplete=False)


def slice_tiles_to_vertical(
    tiles: list[TileSpec],
    output_dir: Path | str,
    *,
    target_width: int = 1080,
    target_height: int = 1920,
    overlap_pixels: int = 120,
    max_screenshots: int = 80,
    theme: str = "dark",
    pad_color: tuple[int, int, int] | None = None,
    optimize: bool = False,
    compress_level: int = 6,
    filename_prefix: str = "screenshot_",
) -> SliceResult:
    """Stream-slice ordered viewport tiles into exact ``target_width x target_height`` PNGs
    without constructing a single gigantic full-page image in memory.
    """
    if not tiles:
        return SliceResult(False, reason="No tiles supplied for slicing.")
    overlap = max(0, min(int(overlap_pixels), int(target_height) - 1))
    stride = max(1, target_height - overlap)
    bg = pad_color if pad_color is not None else theme_padding_color(theme)

    # Map each tile's unique (trimmed) vertical slice into a virtual global y-axis [0, total_h).
    segments: list[
        tuple[Path, int, int, int, int]
    ] = []  # (path, w, tile_top, global_y0, global_y1)
    cursor = 0
    for tile in tiles:
        fp = Path(tile.path)
        tw, th = read_png_dimensions(fp)
        t_top = max(0, int(tile.trim_top))
        t_bot = max(0, th - max(0, int(tile.trim_bottom)))
        if t_bot <= t_top:
            continue
        span = t_bot - t_top
        segments.append((fp, tw, t_top, cursor, cursor + span))
        cursor += span

    total_h = cursor
    if total_h <= 0:
        return SliceResult(False, reason="Tiles contained zero usable vertical pixels.")

    expected_count = estimate_slice_count(total_h, target_height, overlap)
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob(f"{filename_prefix}*.png"):
        old.unlink(missing_ok=True)

    pil = _pil_image_mod()
    slices: list[SliceInfo] = []
    y = 0
    seq = 0
    prev_bottom = 0

    while y < total_h:
        if seq >= int(max_screenshots):
            return SliceResult(
                False,
                slices=tuple(slices),
                expected_count=expected_count,
                incomplete=True,
                reason=f"Reached max_screenshots limit ({max_screenshots}) at {y}/{total_h}px.",
            )
        seq += 1
        y_end = min(total_h, y + target_height)
        actual_h = y_end - y
        padded_h = target_height - actual_h
        actual_overlap = 0 if seq == 1 else max(0, prev_bottom - y)
        dest = out_dir / f"{filename_prefix}{seq:03d}.png"

        if pil is not None:
            canvas = pil.new("RGB", (target_width, target_height), bg)
            for fp, tw, t_top, g0, g1 in segments:
                if g1 <= y or g0 >= y_end:
                    continue
                inter0 = max(y, g0)
                inter1 = min(y_end, g1)
                local_top = t_top + (inter0 - g0)
                local_bot = t_top + (inter1 - g0)
                with pil.open(fp) as im:
                    crop_w = min(tw, target_width)
                    part = im.convert("RGB").crop((0, local_top, crop_w, local_bot))
                    pad_x = (target_width - tw) // 2 if tw < target_width else 0
                    canvas.paste(part, (pad_x, inter0 - y))
            size = save_pil_atomic(dest, canvas, optimize=optimize, compress_level=compress_level)
        else:
            dst_stride = target_width * 3
            buf = bytearray((bytes(bg) * target_width) * target_height)
            for fp, tw, t_top, g0, g1 in segments:
                if g1 <= y or g0 >= y_end:
                    continue
                inter0 = max(y, g0)
                inter1 = min(y_end, g1)
                img = decode_png_rgb(fp)
                copy_bytes = min(tw, target_width) * 3
                pad_x_bytes = ((target_width - tw) // 2) * 3 if tw < target_width else 0
                for gy in range(inter0, inter1):
                    ly = t_top + (gy - g0)
                    s_off = ly * tw * 3
                    d_off = (gy - y) * dst_stride + pad_x_bytes
                    buf[d_off : d_off + copy_bytes] = img.data[s_off : s_off + copy_bytes]
            size = encode_png_rgb_atomic(
                dest,
                target_width,
                target_height,
                buf,
                optimize=optimize,
                compress_level=compress_level,
            )

        slices.append(
            SliceInfo(
                sequence_num=seq,
                path=dest,
                width=target_width,
                height=target_height,
                y_offset=y,
                source_height=actual_h,
                overlap_px=actual_overlap,
                padded_bottom_px=padded_h,
                size_bytes=size,
            )
        )
        prev_bottom = y_end
        if y_end >= total_h:
            break
        y += stride

    return SliceResult(True, tuple(slices), expected_count=len(slices), incomplete=False)
