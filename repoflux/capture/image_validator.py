"""FluxQuality — Screenshot integrity, blank/black/white, dHash, and sequence validation."""

from __future__ import annotations

import math
import os
import re
import struct
import tempfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from repoflux.capture._png import (
    PNG_SIGNATURE,
    _pil_image_mod,
    compute_dhash_from_file,
    decode_png_rgb,
    dhash_similarity,
    get_pil_pixels,
)
from repoflux.screenshot import validate_page_content, validate_screenshot_png
from repoflux.security import compute_sha256

_SLICE_NAME_RE = re.compile(r"screenshot_(\d{3,})\.png$")


@dataclass(frozen=True)
class ImageCheckResult:
    """Validation outcome for a single screenshot PNG."""

    valid: bool
    path: Path
    width: int = 0
    height: int = 0
    size_bytes: int = 0
    stddev: float = 0.0
    mean_luminance: float | None = None
    unique_colors: int = 0
    sha256: str | None = None
    dhash: str | None = None
    similarity_prev: float | None = None
    reason: str = "ok"
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "path": str(self.path),
            "width": self.width,
            "height": self.height,
            "size_bytes": self.size_bytes,
            "stddev": self.stddev,
            "mean_luminance": self.mean_luminance,
            "unique_colors": self.unique_colors,
            "sha256": self.sha256,
            "dhash": self.dhash,
            "similarity_prev": self.similarity_prev,
            "reason": self.reason,
            "warnings": list(self.warnings),
        }


@dataclass(frozen=True)
class SequenceCheckResult:
    """Validation outcome for an ordered set of sequential vertical screenshots."""

    valid: bool
    total: int
    passed: int
    failed: int
    checks: tuple[ImageCheckResult, ...] = ()
    errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    complete: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "complete": self.complete,
            "total": self.total,
            "passed": self.passed,
            "failed": self.failed,
            "errors": list(self.errors),
            "warnings": list(self.warnings),
            "checks": [c.to_dict() for c in self.checks],
        }


@dataclass(frozen=True)
class OptimizationResult:
    """Result of attempting lossless PNG re-compression."""

    optimized: bool
    original_bytes: int
    final_bytes: int
    reason: str = "ok"


def _luminance_metrics(path: Path) -> tuple[float, float, int]:
    """Return ``(mean_luminance, stddev_luminance, unique_color_buckets)``."""
    pil = _pil_image_mod()
    if pil is not None:
        with pil.open(path) as im:
            im.load()
            w, h = im.size
            thumb = im.convert("RGB").resize((max(1, min(160, w)), max(1, min(240, h))))
            pixels = get_pil_pixels(thumb)
            lums = [0.299 * r + 0.587 * g + 0.114 * b for r, g, b in pixels]
            if not lums:
                return 0.0, 0.0, 0
            mean = sum(lums) / len(lums)
            var = sum((v - mean) ** 2 for v in lums) / len(lums)
            buckets = len({(r // 4, g // 4, b // 4) for r, g, b in pixels})
            return mean, math.sqrt(var), buckets

    img = decode_png_rgb(path)
    r_step = max(1, img.height // 120)
    c_step = max(1, img.width // 80)
    lums = []
    buckets_set: set[tuple[int, int, int]] = set()
    for y in range(0, img.height, r_step):
        base = y * img.width * 3
        for x in range(0, img.width, c_step):
            i = base + x * 3
            r, g, b = img.data[i], img.data[i + 1], img.data[i + 2]
            lums.append(0.299 * r + 0.587 * g + 0.114 * b)
            buckets_set.add((r // 4, g // 4, b // 4))
    if not lums:
        return 0.0, 0.0, 0
    mean = sum(lums) / len(lums)
    var = sum((v - mean) ** 2 for v in lums) / len(lums)
    return mean, math.sqrt(var), len(buckets_set)


def _check_png_chunks(path: Path) -> tuple[bool, int, int, str]:
    """Verify PNG signature, IHDR/IEND CRCs, and chunk framing for arbitrarily tall images."""
    size = path.stat().st_size
    with path.open("rb") as fh:
        sig = fh.read(8)
        if sig != PNG_SIGNATURE:
            return False, 0, 0, "Invalid PNG signature."
        width = height = 0
        saw_ihdr = False
        saw_idat = False
        saw_iend = False
        pos = 8
        while pos + 12 <= size:
            hdr = fh.read(8)
            if len(hdr) < 8:
                return False, 0, 0, "Truncated PNG chunk header."
            length = struct.unpack(">I", hdr[:4])[0]
            ctype = hdr[4:8]
            if pos + 12 + length > size:
                return False, 0, 0, f"Truncated PNG {ctype!r} chunk."
            if ctype in {b"IHDR", b"IEND"}:
                cdata = fh.read(length)
                crc_bytes = fh.read(4)
                expected_crc = struct.unpack(">I", crc_bytes)[0]
                if (zlib.crc32(ctype + cdata) & 0xFFFFFFFF) != expected_crc:
                    return False, 0, 0, f"Corrupt PNG {ctype!r} CRC."
                if ctype == b"IHDR":
                    if length != 13:
                        return False, 0, 0, "Invalid PNG IHDR length."
                    width, height = struct.unpack(">II", cdata[:8])
                    saw_ihdr = True
                elif ctype == b"IEND":
                    saw_iend = True
                    break
            else:
                if ctype == b"IDAT":
                    saw_idat = True
                fh.seek(length + 4, os.SEEK_CUR)
            pos += 12 + length
    if not saw_ihdr or not saw_idat or not saw_iend:
        return False, width, height, "Incomplete PNG structure (missing IHDR, IDAT, or IEND)."
    return True, int(width), int(height), "ok"


def lossless_optimize_png(path: Path | str, *, compress_level: int = 9) -> OptimizationResult:
    """Losslessly re-compress a PNG if Pillow is available, keeping the file only if smaller."""
    fp = Path(path)
    if not fp.is_file():
        return OptimizationResult(False, 0, 0, "File does not exist.")
    orig_size = int(fp.stat().st_size)
    pil = _pil_image_mod()
    if pil is None:
        return OptimizationResult(
            False, orig_size, orig_size, "Pillow not installed; skipped optimization."
        )
    fd, tmp_name = tempfile.mkstemp(prefix=f".opt-{fp.name}.", dir=str(fp.parent))
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        with pil.open(fp) as im:
            im.load()
            im.save(
                tmp,
                format="PNG",
                optimize=True,
                compress_level=max(1, min(9, int(compress_level))),
            )
        new_size = int(tmp.stat().st_size)
        if new_size < orig_size and new_size > 0:
            ok, _w, _h, reason = _check_png_chunks(tmp)
            if ok:
                os.chmod(tmp, 0o600)
                os.replace(tmp, fp)
                return OptimizationResult(True, orig_size, new_size, "optimized")
            return OptimizationResult(
                False, orig_size, orig_size, f"Optimized PNG invalid: {reason}"
            )
        return OptimizationResult(False, orig_size, orig_size, "already optimal")
    except Exception as exc:
        return OptimizationResult(False, orig_size, orig_size, f"Optimization failed: {exc}")
    finally:
        tmp.unlink(missing_ok=True)


@dataclass
class ImageQualityValidator:
    """FluxQuality validator for full-page PNGs, vertical slices, and rendered pages."""

    min_bytes: int = 5000
    min_stddev: float = 2.0
    min_unique_colors: int = 4
    black_mean_threshold: float = 2.5
    white_mean_threshold: float = 252.5
    duplicate_similarity_threshold: float = 0.995
    soft_similarity_warning: float = 0.95
    extra_warnings: list[str] = field(default_factory=list)

    @staticmethod
    def validate_page(
        *,
        final_url: str,
        title: str,
        body_text: str,
        http_status: int | None,
        repo_name: str,
        owner: str,
        ready_state: str | None = None,
    ) -> tuple[bool, str, bool]:
        """Validate rendered webpage DOM/URL/status before screenshot capture."""
        if ready_state and ready_state.lower() not in {"complete", "interactive"}:
            return False, f"Incomplete webpage load (readyState={ready_state!r}).", True
        return validate_page_content(
            final_url=final_url,
            title=title,
            body_text=body_text,
            http_status=http_status,
            repo_name=repo_name,
            owner=owner,
        )

    def validate_image(
        self,
        path: Path | str,
        *,
        expected_width: int | None = None,
        expected_height: int | None = None,
        min_height: int = 1,
        max_height: int = 250_000,
        min_bytes: int | None = None,
        compute_hashes: bool = True,
        allow_sparse_final: bool = False,
    ) -> ImageCheckResult:
        """Validate one PNG screenshot (fixed slice or dynamic-height full page)."""
        fp = Path(path)
        if not fp.is_file():
            return ImageCheckResult(False, fp, reason="Screenshot file does not exist.")
        size = int(fp.stat().st_size)
        eff_min_bytes = self.min_bytes if min_bytes is None else int(min_bytes)
        if allow_sparse_final:
            eff_min_bytes = min(eff_min_bytes, 1024)
        if size < eff_min_bytes:
            return ImageCheckResult(
                False,
                fp,
                size_bytes=size,
                reason=f"Screenshot too small ({size} bytes < {eff_min_bytes}).",
            )

        ok, width, height, chunk_reason = _check_png_chunks(fp)
        if not ok:
            return ImageCheckResult(False, fp, size_bytes=size, reason=chunk_reason)

        if expected_width is not None and width != int(expected_width):
            return ImageCheckResult(
                False,
                fp,
                width=width,
                height=height,
                size_bytes=size,
                reason=f"Unexpected width {width} (expected {expected_width}).",
            )
        if expected_height is not None and height != int(expected_height):
            return ImageCheckResult(
                False,
                fp,
                width=width,
                height=height,
                size_bytes=size,
                reason=f"Unexpected height {height} (expected {expected_height}).",
            )
        if height < min_height or height > max_height:
            return ImageCheckResult(
                False,
                fp,
                width=width,
                height=height,
                size_bytes=size,
                reason=f"Height {height} outside allowed bounds [{min_height}, {max_height}].",
            )

        # For standard-size slices, also run existing strict v1.1 validator when non-sparse.
        if expected_width is not None and expected_height is not None and not allow_sparse_final:
            legacy = validate_screenshot_png(
                fp,
                expected_width=int(expected_width),
                expected_height=int(expected_height),
                min_bytes=eff_min_bytes,
                min_stddev=self.min_stddev,
                min_unique_colors=self.min_unique_colors,
            )
            if not legacy.valid:
                return ImageCheckResult(
                    False,
                    fp,
                    width=width,
                    height=height,
                    size_bytes=size,
                    stddev=legacy.stddev,
                    unique_colors=legacy.unique_samples,
                    reason=legacy.reason,
                )

        try:
            mean_lum, stddev, unique = _luminance_metrics(fp)
        except Exception as exc:
            return ImageCheckResult(
                False,
                fp,
                width=width,
                height=height,
                size_bytes=size,
                reason=f"Failed to decode PNG pixels: {exc}",
            )

        eff_min_std = 0.5 if allow_sparse_final else self.min_stddev
        eff_min_colors = 2 if allow_sparse_final else self.min_unique_colors
        if mean_lum <= self.black_mean_threshold and stddev < eff_min_std:
            return ImageCheckResult(
                False,
                fp,
                width=width,
                height=height,
                size_bytes=size,
                stddev=round(stddev, 3),
                mean_luminance=round(mean_lum, 3),
                unique_colors=unique,
                reason=f"Screenshot is completely black (mean={mean_lum:.2f}, stddev={stddev:.2f}).",
            )
        if mean_lum >= self.white_mean_threshold and stddev < eff_min_std:
            return ImageCheckResult(
                False,
                fp,
                width=width,
                height=height,
                size_bytes=size,
                stddev=round(stddev, 3),
                mean_luminance=round(mean_lum, 3),
                unique_colors=unique,
                reason=f"Screenshot is completely white (mean={mean_lum:.2f}, stddev={stddev:.2f}).",
            )
        if stddev < eff_min_std or unique < eff_min_colors:
            return ImageCheckResult(
                False,
                fp,
                width=width,
                height=height,
                size_bytes=size,
                stddev=round(stddev, 3),
                mean_luminance=round(mean_lum, 3),
                unique_colors=unique,
                reason=f"Screenshot appears blank/uniform (stddev={stddev:.2f}, colors={unique}).",
            )

        sha = compute_sha256(fp) if compute_hashes else None
        dh = compute_dhash_from_file(fp) if compute_hashes else None
        return ImageCheckResult(
            True,
            fp,
            width=width,
            height=height,
            size_bytes=size,
            stddev=round(stddev, 3),
            mean_luminance=round(mean_lum, 3),
            unique_colors=unique,
            sha256=sha,
            dhash=dh,
            reason="ok",
        )

    def validate_sequence(
        self,
        paths: list[Path | str],
        *,
        expected_width: int = 1080,
        expected_height: int = 1920,
        expected_count: int | None = None,
        check_numbering: bool = True,
        min_bytes: int | None = None,
        allow_sparse_final: bool = True,
    ) -> SequenceCheckResult:
        """Validate an ordered sequence of vertical screenshots without false-positive rejections."""
        ordered = [Path(p) for p in paths]
        if not ordered:
            return SequenceCheckResult(
                False,
                0,
                0,
                0,
                errors=("Screenshot sequence is empty.",),
                complete=False,
            )

        errors: list[str] = []
        warnings: list[str] = []
        complete = True

        if expected_count is not None and len(ordered) != int(expected_count):
            errors.append(
                f"Incomplete screenshot sequence: found {len(ordered)}, expected {expected_count}."
            )
            complete = False

        if check_numbering:
            seen_nums: list[int] = []
            for p in ordered:
                m = _SLICE_NAME_RE.match(p.name)
                if m:
                    seen_nums.append(int(m.group(1)))
            if seen_nums and seen_nums != list(range(1, len(ordered) + 1)):
                errors.append(
                    f"Non-contiguous screenshot numbering detected: {seen_nums[:10]}"
                    + ("..." if len(seen_nums) > 10 else "")
                )
                complete = False

        results: list[ImageCheckResult] = []
        prev_sha: str | None = None
        prev_dhash: str | None = None
        passed = 0
        failed = 0

        for idx, fp in enumerate(ordered):
            is_last = idx == len(ordered) - 1 and len(ordered) > 1
            chk = self.validate_image(
                fp,
                expected_width=expected_width,
                expected_height=expected_height,
                min_bytes=min_bytes,
                compute_hashes=True,
                allow_sparse_final=(allow_sparse_final and is_last),
            )
            sim = dhash_similarity(prev_dhash, chk.dhash) if prev_dhash and chk.dhash else None
            chk_warnings = list(chk.warnings)

            if chk.valid and prev_sha is not None and chk.sha256 == prev_sha:
                chk = ImageCheckResult(
                    False,
                    chk.path,
                    width=chk.width,
                    height=chk.height,
                    size_bytes=chk.size_bytes,
                    stddev=chk.stddev,
                    mean_luminance=chk.mean_luminance,
                    unique_colors=chk.unique_colors,
                    sha256=chk.sha256,
                    dhash=chk.dhash,
                    similarity_prev=1.0,
                    reason=f"Exact duplicate consecutive screenshot (matches {ordered[idx - 1].name}).",
                )
            elif chk.valid and sim is not None:
                # Near-identical frames above threshold indicate a stuck scroll; mildly similar
                # adjacent sections (e.g. uniform text/code blocks) produce a warning only.
                if sim >= self.duplicate_similarity_threshold and chk.dhash == prev_dhash:
                    if chk.size_bytes == results[-1].size_bytes:
                        chk = ImageCheckResult(
                            False,
                            chk.path,
                            width=chk.width,
                            height=chk.height,
                            size_bytes=chk.size_bytes,
                            stddev=chk.stddev,
                            mean_luminance=chk.mean_luminance,
                            unique_colors=chk.unique_colors,
                            sha256=chk.sha256,
                            dhash=chk.dhash,
                            similarity_prev=sim,
                            reason=f"Near-identical consecutive screenshot (similarity={sim:.4f}).",
                        )
                    else:
                        msg = f"{fp.name} has very high dHash similarity ({sim:.4f}) to {ordered[idx - 1].name} but different byte payload; kept."
                        chk_warnings.append(msg)
                        warnings.append(msg)
                        chk = ImageCheckResult(
                            **{
                                **chk.__dict__,
                                "similarity_prev": sim,
                                "warnings": tuple(chk_warnings),
                            }
                        )
                elif sim >= self.soft_similarity_warning:
                    msg = f"{fp.name} is visually similar to {ordered[idx - 1].name} (similarity={sim:.4f}); kept."
                    chk_warnings.append(msg)
                    warnings.append(msg)
                    chk = ImageCheckResult(
                        **{**chk.__dict__, "similarity_prev": sim, "warnings": tuple(chk_warnings)}
                    )
                else:
                    chk = ImageCheckResult(**{**chk.__dict__, "similarity_prev": sim})

            if chk.valid:
                passed += 1
            else:
                failed += 1
                errors.append(f"{fp.name}: {chk.reason}")
            results.append(chk)
            prev_sha = chk.sha256
            prev_dhash = chk.dhash

        return SequenceCheckResult(
            valid=(failed == 0 and len(errors) == 0),
            total=len(ordered),
            passed=passed,
            failed=failed,
            checks=tuple(results),
            errors=tuple(errors),
            warnings=tuple(warnings),
            complete=complete,
        )
