"""Vertical tile stitching for ultra-long GitHub repository pages."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from repoflux.capture._png import (
    _pil_image_mod,
    decode_png_rgb,
    encode_png_rgb_atomic,
    read_png_dimensions,
    save_pil_atomic,
)


class StitchError(RuntimeError):
    """Raised when vertical tile stitching cannot be completed safely."""


@dataclass(frozen=True)
class TileSpec:
    """One captured viewport tile participating in a vertical stitch."""

    path: Path
    y_offset: int
    height: int = 0
    trim_top: int = 0
    trim_bottom: int = 0


@dataclass(frozen=True)
class StitchResult:
    """Outcome of stitching ordered vertical PNG tiles into a single full-page PNG."""

    success: bool
    path: Path | None = None
    width: int = 0
    height: int = 0
    size_bytes: int = 0
    tiles_used: int = 0
    reason: str = "ok"


def stitch_vertical_tiles(
    tiles: list[TileSpec],
    output_path: Path | str,
    *,
    max_height: int = 60_000,
    max_pixels: int = 65_000_000,
    optimize: bool = False,
    compress_level: int = 6,
) -> StitchResult:
    """Stitch ordered PNG tiles vertically, trimming overlaps and enforcing memory bounds.

    Opens each tile one at a time when Pillow is available so peak RAM stays bounded on
    Android Termux instead of holding all raw decoded tile buffers simultaneously.
    """
    if not tiles:
        return StitchResult(False, reason="No tiles supplied for stitching.")

    plan: list[tuple[Path, int, int, int, int]] = []  # (path, w, h, top, bottom)
    base_width: int | None = None
    total_height = 0

    for idx, tile in enumerate(tiles):
        fp = Path(tile.path)
        if not fp.is_file():
            return StitchResult(False, reason=f"Missing tile #{idx + 1}: {fp}")
        try:
            tw, th = read_png_dimensions(fp)
        except Exception as exc:
            return StitchResult(False, reason=f"Invalid tile #{idx + 1} PNG header: {exc}")
        if tw <= 0 or th <= 0:
            return StitchResult(False, reason=f"Tile #{idx + 1} has zero dimension ({tw}x{th}).")
        if base_width is None:
            base_width = tw
        elif tw != base_width:
            return StitchResult(
                False,
                reason=f"Tile #{idx + 1} width mismatch: {tw} != {base_width}.",
            )
        top = max(0, int(tile.trim_top))
        bottom = max(0, th - max(0, int(tile.trim_bottom)))
        if bottom <= top:
            continue
        plan.append((fp, tw, th, top, bottom))
        total_height += bottom - top

    if not plan or base_width is None or total_height <= 0:
        return StitchResult(False, reason="All tile regions were trimmed away.")

    if total_height > int(max_height):
        return StitchResult(
            False,
            width=base_width,
            height=total_height,
            reason=f"Stitched height {total_height}px exceeds max_height {max_height}px; keeping ordered tiles.",
        )
    if base_width * total_height > int(max_pixels):
        return StitchResult(
            False,
            width=base_width,
            height=total_height,
            reason=f"Stitched image ({base_width}x{total_height}) exceeds max_pixels {max_pixels}; keeping ordered tiles.",
        )

    dest = Path(output_path)
    pil = _pil_image_mod()
    if pil is not None:
        try:
            canvas: Any = pil.new("RGB", (base_width, total_height))
            cursor_y = 0
            for fp, tw, _th, top, bottom in plan:
                with pil.open(fp) as im:
                    crop = im.convert("RGB").crop((0, top, tw, bottom))
                    canvas.paste(crop, (0, cursor_y))
                    cursor_y += bottom - top
            size = save_pil_atomic(dest, canvas, optimize=optimize, compress_level=compress_level)
            canvas.close()
            return StitchResult(True, dest, base_width, total_height, size, len(plan), "ok")
        except MemoryError:
            return StitchResult(
                False,
                width=base_width,
                height=total_height,
                reason="Insufficient memory while stitching full-page PNG; keeping ordered tiles.",
            )
        except Exception as exc:
            return StitchResult(
                False,
                width=base_width,
                height=total_height,
                reason=f"Stitch failed: {exc}",
            )

    # Pure-Python fallback (streaming RGB byte buffer).
    try:
        stride = base_width * 3
        buf = bytearray(stride * total_height)
        cursor_y = 0
        for fp, _tw, _th, top, bottom in plan:
            img = decode_png_rgb(fp, max_pixels=max_pixels)
            span = (bottom - top) * stride
            src_start = top * stride
            dst_start = cursor_y * stride
            buf[dst_start : dst_start + span] = img.data[src_start : src_start + span]
            cursor_y += bottom - top
        size = encode_png_rgb_atomic(
            dest, base_width, total_height, buf, optimize=optimize, compress_level=compress_level
        )
        return StitchResult(True, dest, base_width, total_height, size, len(plan), "ok")
    except MemoryError:
        return StitchResult(
            False,
            width=base_width,
            height=total_height,
            reason="Insufficient memory while stitching full-page PNG; keeping ordered tiles.",
        )
    except Exception as exc:
        return StitchResult(
            False, width=base_width, height=total_height, reason=f"Stitch failed: {exc}"
        )


def compute_overlap_trims(y_offsets: list[int], heights: list[int]) -> list[int]:
    """Compute ``trim_top`` values for tiles positioned at ``y_offsets`` so seams never repeat."""
    if len(y_offsets) != len(heights):
        raise ValueError("y_offsets and heights must have equal length.")
    trims: list[int] = []
    covered_bottom = 0
    for idx, (y, h) in enumerate(zip(y_offsets, heights, strict=True)):
        if idx == 0:
            trims.append(0)
            covered_bottom = y + h
        else:
            overlap = max(0, covered_bottom - y)
            trims.append(min(overlap, h))
            covered_bottom = max(covered_bottom, y + h)
    return trims
