"""Lightweight PNG image helpers with Pillow fast path and pure-Python stdlib fallback.

Guarantees that FluxCapture V3, FluxSlice, and FluxQuality work on Android Termux even
when Pillow is not installed, while transparently accelerating cropping, stitching,
and lossless optimization whenever Pillow is available.
"""

from __future__ import annotations

import os
import struct
import tempfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_DEFAULT_MAX_DECODE_PIXELS = 90_000_000


def has_pillow() -> bool:
    """Return True when Pillow (PIL) is importable."""
    try:
        from PIL import Image  # noqa: F401  # type: ignore[import-not-found]

        return True
    except ImportError:
        return False


def _pil_image_mod() -> Any | None:
    try:
        from PIL import Image  # type: ignore[import-not-found]

        Image.MAX_IMAGE_PIXELS = _DEFAULT_MAX_DECODE_PIXELS
        return Image
    except ImportError:
        return None


def read_png_dimensions(path: Path | str) -> tuple[int, int]:
    """Read ``(width, height)`` from a PNG IHDR chunk without decoding pixels."""
    with Path(path).open("rb") as fh:
        head = fh.read(24)
    if len(head) < 24 or not head.startswith(PNG_SIGNATURE) or head[12:16] != b"IHDR":
        raise ValueError(f"Not a valid PNG file: {path}")
    width, height = struct.unpack(">II", head[16:24])
    return int(width), int(height)


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _make_chunk(ctype: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(ctype + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + ctype + payload + struct.pack(">I", crc)


@dataclass
class RGBImage:
    """Simple 8-bit RGB raster container (row-major ``width * height * 3`` bytes)."""

    width: int
    height: int
    data: bytes | bytearray


def decode_png_rgb(path: Path | str, *, max_pixels: int = _DEFAULT_MAX_DECODE_PIXELS) -> RGBImage:
    """Decode a PNG file into an 8-bit ``RGBImage`` using Pillow or pure-Python stdlib."""
    fp = Path(path)
    w, h = read_png_dimensions(fp)
    if w <= 0 or h <= 0:
        raise ValueError(f"Invalid PNG dimensions: {w}x{h}")
    if w * h > max_pixels:
        raise MemoryError(f"PNG {w}x{h} exceeds safe pixel decode limit ({max_pixels}).")

    pil = _pil_image_mod()
    if pil is not None:
        with pil.open(fp) as im:
            rgb = im.convert("RGB")
            return RGBImage(width=rgb.width, height=rgb.height, data=rgb.tobytes())

    raw_bytes = fp.read_bytes()
    pos = 8
    bit_depth = color_type = interlace = 0
    idat = bytearray()
    palette: bytes | None = None
    while pos + 12 <= len(raw_bytes):
        length = struct.unpack(">I", raw_bytes[pos : pos + 4])[0]
        ctype = raw_bytes[pos + 4 : pos + 8]
        cdata = raw_bytes[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            w, h, bit_depth, color_type, _c, _f, interlace = struct.unpack(">IIBBBBB", cdata)
        elif ctype == b"PLTE":
            palette = cdata
        elif ctype == b"IDAT":
            idat.extend(cdata)
        elif ctype == b"IEND":
            break

    if interlace != 0:
        raise ValueError("Interlaced PNG decoding requires Pillow.")
    if bit_depth != 8:
        raise ValueError(f"Unsupported PNG bit depth {bit_depth} without Pillow.")
    channels_map = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
    if color_type not in channels_map:
        raise ValueError(f"Unsupported PNG color type {color_type}.")
    bpp = channels_map[color_type]
    stride = w * bpp
    expected = (stride + 1) * h
    dobj = zlib.decompressobj()
    decomp = dobj.decompress(bytes(idat), expected + 1024)
    if dobj.unconsumed_tail:
        raise ValueError("PNG IDAT stream exceeded expected uncompressed size (possible zip bomb).")
    if len(decomp) < expected:
        raise ValueError("Truncated PNG IDAT stream.")

    out = bytearray(w * h * 3)
    prev = bytearray(stride)
    offset = 0
    for y in range(h):
        ftype = decomp[offset]
        offset += 1
        src = decomp[offset : offset + stride]
        offset += stride
        cur = bytearray(stride)
        if ftype == 0:
            cur[:] = src
        elif ftype == 1:
            for i in range(stride):
                cur[i] = (src[i] + (cur[i - bpp] if i >= bpp else 0)) & 0xFF
        elif ftype == 2:
            for i in range(stride):
                cur[i] = (src[i] + prev[i]) & 0xFF
        elif ftype == 3:
            for i in range(stride):
                left = cur[i - bpp] if i >= bpp else 0
                cur[i] = (src[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(stride):
                left = cur[i - bpp] if i >= bpp else 0
                up = prev[i]
                up_left = prev[i - bpp] if i >= bpp else 0
                cur[i] = (src[i] + _paeth(left, up, up_left)) & 0xFF
        else:
            raise ValueError(f"Unknown PNG filter type {ftype}.")

        row_base = y * w * 3
        if color_type == 2:
            out[row_base : row_base + w * 3] = cur
        elif color_type == 6:
            for x in range(w):
                si = x * 4
                di = row_base + x * 3
                out[di] = cur[si]
                out[di + 1] = cur[si + 1]
                out[di + 2] = cur[si + 2]
        elif color_type == 0:
            for x in range(w):
                v = cur[x]
                di = row_base + x * 3
                out[di] = out[di + 1] = out[di + 2] = v
        elif color_type == 4:
            for x in range(w):
                v = cur[x * 2]
                di = row_base + x * 3
                out[di] = out[di + 1] = out[di + 2] = v
        elif color_type == 3:
            if palette is None:
                raise ValueError("Indexed PNG missing PLTE chunk.")
            for x in range(w):
                pi = cur[x] * 3
                di = row_base + x * 3
                out[di : di + 3] = palette[pi : pi + 3]
        prev = cur
    return RGBImage(width=w, height=h, data=out)


def encode_png_rgb_atomic(
    path: Path | str,
    width: int,
    height: int,
    rgb_data: bytes | bytearray,
    *,
    optimize: bool = False,
    compress_level: int = 6,
) -> int:
    """Atomically write an 8-bit RGB PNG file with mode ``0o600`` and return its byte size."""
    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    expected = int(width) * int(height) * 3
    if len(rgb_data) != expected:
        raise ValueError(f"RGB buffer size mismatch: got {len(rgb_data)}, expected {expected}.")

    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", dir=str(dest.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        pil = _pil_image_mod()
        if pil is not None:
            im = pil.frombytes("RGB", (int(width), int(height)), bytes(rgb_data))
            im.save(
                tmp_path,
                format="PNG",
                optimize=bool(optimize),
                compress_level=max(0, min(9, int(compress_level))),
            )
        else:
            stride = int(width) * 3
            raw = bytearray((stride + 1) * int(height))
            mv = memoryview(rgb_data)
            for y in range(int(height)):
                raw[y * (stride + 1)] = 0
                raw[y * (stride + 1) + 1 : (y + 1) * (stride + 1)] = mv[
                    y * stride : (y + 1) * stride
                ]
            ihdr = struct.pack(">IIBBBBB", int(width), int(height), 8, 2, 0, 0, 0)
            compressed = zlib.compress(bytes(raw), level=max(0, min(9, int(compress_level))))
            payload = (
                PNG_SIGNATURE
                + _make_chunk(b"IHDR", ihdr)
                + _make_chunk(b"IDAT", compressed)
                + _make_chunk(b"IEND", b"")
            )
            tmp_path.write_bytes(payload)
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, dest)
        return int(dest.stat().st_size)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def save_pil_atomic(
    path: Path | str,
    image: Any,
    *,
    optimize: bool = False,
    compress_level: int = 6,
) -> int:
    """Atomically save a Pillow ``Image`` as PNG (mode ``0o600``) and return its byte size."""
    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", dir=str(dest.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        image.save(
            tmp_path,
            format="PNG",
            optimize=bool(optimize),
            compress_level=max(0, min(9, int(compress_level))),
        )
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, dest)
        return int(dest.stat().st_size)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def get_pil_pixels(image: Any) -> list[Any]:
    """Read Pillow image pixels without triggering the Pillow 13/14 ``getdata`` deprecation."""
    fn = getattr(image, "get_flattened_data", image.getdata)
    return list(fn())


def row_variance_rgb(rgb_data: bytes | bytearray | memoryview, width: int, y: int) -> float:
    """Compute sampled horizontal luminance variance for row *y* (low = blank gap/divider)."""
    stride = width * 3
    base = y * stride
    step = max(1, width // 120)
    vals: list[float] = []
    for x in range(0, width, step):
        i = base + x * 3
        vals.append(0.299 * rgb_data[i] + 0.587 * rgb_data[i + 1] + 0.114 * rgb_data[i + 2])
    if not vals:
        return 0.0
    mean = sum(vals) / len(vals)
    return sum((v - mean) ** 2 for v in vals) / len(vals)


def compute_dhash_from_file(path: Path | str) -> str:
    """Compute a 64-bit horizontal difference hash (16 hex chars) for a PNG image."""
    pil = _pil_image_mod()
    if pil is not None:
        with pil.open(path) as im:
            resampling = getattr(getattr(pil, "Resampling", pil), "BILINEAR", 2)
            small = im.convert("L").resize((9, 8), resample=resampling)
            px = get_pil_pixels(small)
            bits = 0
            for r in range(8):
                for c in range(8):
                    bits = (bits << 1) | (1 if px[r * 9 + c] < px[r * 9 + c + 1] else 0)
            return f"{bits:016x}"

    img = decode_png_rgb(path)
    grid: list[float] = []
    for r in range(8):
        y = min(img.height - 1, int((r + 0.5) * img.height / 8))
        for c in range(9):
            x = min(img.width - 1, int((c + 0.5) * img.width / 9))
            i = (y * img.width + x) * 3
            grid.append(0.299 * img.data[i] + 0.587 * img.data[i + 1] + 0.114 * img.data[i + 2])
    bits = 0
    for r in range(8):
        for c in range(8):
            bits = (bits << 1) | (1 if grid[r * 9 + c] < grid[r * 9 + c + 1] else 0)
    return f"{bits:016x}"


def dhash_similarity(hash_a: str | None, hash_b: str | None) -> float | None:
    """Return normalized similarity in ``[0.0, 1.0]`` between two 64-bit hex dHashes."""
    if not hash_a or not hash_b or len(hash_a) != 16 or len(hash_b) != 16:
        return None
    try:
        dist = (int(hash_a, 16) ^ int(hash_b, 16)).bit_count()
    except ValueError:
        return None
    return round(1.0 - (dist / 64.0), 4)


def theme_padding_color(theme: str | None = "dark") -> tuple[int, int, int]:
    """Return the neutral GitHub canvas background RGB color for padding the final slice."""
    return (255, 255, 255) if str(theme or "dark").lower() == "light" else (13, 17, 23)
