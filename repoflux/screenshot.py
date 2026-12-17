"""Genuine 9:16 GitHub repository screenshot engine using headless Chromium.

Uses native Chromium via Chrome DevTools Protocol (CDP) or headless CLI flags, plus
optional remote Chromium CDP backends, avoiding glibc-only Playwright browser binaries
that are incompatible with Android Termux ARM64.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import signal
import socket
import ssl
import struct
import subprocess
import tempfile
import threading
import time
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

import requests

from repoflux import get_version
from repoflux.config import RepoFluxConfig
from repoflux.logger import get_logger
from repoflux.security import (
    SecurityError,
    ensure_private_dir,
    validate_github_repo_url,
    validate_remote_browser_url,
)
from repoflux.utils import backoff_delay, is_container, is_termux

log = get_logger("screenshot")

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_DEVTOOLS_WS_RE = re.compile(r"DevTools listening on (wss?://\S+)")

_BLOCKED_URL_FRAGMENTS = (
    "chrome-error://",
    "about:blank",
    "github.com/login",
    "github.com/session",
    "github.com/signup",
    "github.com/join",
)

_BLOCKED_PAGE_PHRASES = (
    "sign in to github",
    "verify you are human",
    "verify your account",
    "please verify you're a human",
    "whoa there!",
    "you have triggered an abuse detection",
    "secondary rate limit",
    "this site can’t be reached",
    "this site can't be reached",
    "err_name_not_resolved",
    "err_connection_refused",
    "err_connection_timed_out",
    "err_internet_disconnected",
    "err_ssl_protocol_error",
    "err_tunnel_connection_failed",
    "this is not the web page you are looking for",
    "404 “this is not the web page",
    "hcaptcha",
    "arkoselabs",
    "just a moment...",
    "checking your browser before accessing",
    "access denied",
    "502 bad gateway",
    "503 service temporarily unavailable",
    "unicorn!",
)


class ScreenshotError(RuntimeError):
    """Raised when capturing or validating a repository screenshot fails."""

    def __init__(self, message: str, *, retryable: bool = True) -> None:
        super().__init__(message)
        self.retryable = retryable


@dataclass(frozen=True)
class BrowserInfo:
    """Detected local Chromium browser metadata."""

    found: bool
    executable: str | None = None
    version: str | None = None
    compatible: bool = False
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class PNGValidationResult:
    """Outcome of PNG format, dimension, integrity, and non-blank inspection."""

    valid: bool
    width: int = 0
    height: int = 0
    size_bytes: int = 0
    stddev: float = 0.0
    unique_samples: int = 0
    reason: str = ""


@dataclass(frozen=True)
class ScreenshotResult:
    """Outcome of one repository screenshot capture."""

    success: bool
    path: Path | None = None
    backend: str = ""
    width: int = 0
    height: int = 0
    size_bytes: int = 0
    has_readme: bool = False
    error: str | None = None
    retryable: bool = True


def detect_browser(configured_executable: str | None = None) -> BrowserInfo:
    """Detect a compatible Chromium-based executable and verify Termux compatibility."""
    import platform

    arch = platform.machine().lower()
    termux = is_termux()
    warnings: list[str] = []
    if termux and arch in {"i386", "i686"}:
        warnings.append(
            "Termux Chromium excludes i686 architectures; use a remote Chromium backend."
        )

    candidates: list[str] = []
    if configured_executable:
        candidates.append(str(Path(configured_executable).expanduser()))
    if termux:
        prefix = os.environ.get("PREFIX", "/data/data/com.termux/files/usr")
        candidates.append(str(Path(prefix) / "bin" / "chromium"))
        candidates.append(str(Path(prefix) / "bin" / "chromium-browser"))
    for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable"):
        resolved = shutil.which(name)
        if resolved:
            candidates.append(resolved)

    seen: set[str] = set()
    for candidate in candidates:
        if not candidate or candidate in seen:
            continue
        seen.add(candidate)
        p = Path(candidate)
        if not p.is_file() or not os.access(p, os.X_OK):
            continue
        if termux and "ms-playwright" in str(p):
            warnings.append(
                f"Detected desktop Playwright binary ({p}), which is typically incompatible with Android Termux bionic libc."
            )
        try:
            proc = subprocess.run(
                [str(p), "--version"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            version_out = (proc.stdout or proc.stderr or "").strip().splitlines()
            version = version_out[0] if version_out else "unknown"
            compatible = proc.returncode == 0 and not (termux and arch in {"i386", "i686"})
            if not compatible and proc.returncode != 0:
                warnings.append(f"Browser {p} exited with code {proc.returncode} on --version.")
            return BrowserInfo(
                found=True,
                executable=str(p),
                version=version,
                compatible=compatible,
                warnings=tuple(warnings),
            )
        except OSError as exc:
            warnings.append(f"Cannot execute browser {p}: {exc}")
        except subprocess.TimeoutExpired:
            warnings.append(f"Timed out checking browser version for {p}.")

    return BrowserInfo(found=False, compatible=False, warnings=tuple(warnings))


def validate_page_content(
    *,
    final_url: str,
    title: str,
    body_text: str,
    http_status: int | None,
    repo_name: str,
    owner: str,
) -> tuple[bool, str, bool]:
    """Validate that a rendered page is the genuine public GitHub repository page.

    Returns ``(ok, reason, retryable)``.
    """
    if http_status is not None and http_status >= 400:
        if http_status in {404, 410}:
            return False, f"GitHub returned HTTP {http_status} for repository page.", False
        if http_status == 429 or http_status >= 500:
            return False, f"GitHub returned HTTP {http_status}.", True
        return False, f"GitHub returned HTTP {http_status}.", True

    low_url = (final_url or "").lower()
    if any(frag in low_url for frag in _BLOCKED_URL_FRAGMENTS):
        return False, f"Redirected to non-repository or error URL: {final_url}", True

    combined = f"{title or ''}\n{body_text or ''}".lower()
    for phrase in _BLOCKED_PAGE_PHRASES:
        if phrase in combined:
            retryable = phrase not in {"this is not the web page you are looking for"}
            return False, f"Blocked/error page detected (matched {phrase!r}).", retryable

    if not body_text or len(body_text.strip()) < 40:
        return False, "Rendered page appears empty or incomplete.", True

    if repo_name.lower() not in combined and owner.lower() not in combined:
        return (
            False,
            f"Repository identifier '{owner}/{repo_name}' not visible on rendered page.",
            True,
        )

    return True, "ok", False


def _paeth_predictor(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _sample_png_luminance_stats(
    data: bytes,
    width: int,
    height: int,
    bit_depth: int,
    color_type: int,
    interlace: int,
    idat_chunks: list[bytes],
    path: Path,
) -> tuple[float, int]:
    """Compute sampled pixel luminance standard deviation and distinct color count."""
    try:
        from PIL import Image  # type: ignore[import-not-found]

        with Image.open(path) as img:
            img.load()
            thumb = img.convert("RGB").resize((min(120, width), min(180, height)))
            get_pixels = getattr(thumb, "get_flattened_data", thumb.getdata)
            pixels = list(get_pixels())
            lums = [0.299 * r + 0.587 * g + 0.114 * b for r, g, b in pixels]
            if not lums:
                return 0.0, 0
            mean = sum(lums) / len(lums)
            var = sum((x - mean) ** 2 for x in lums) / len(lums)
            return math.sqrt(var), len({(r // 4, g // 4, b // 4) for r, g, b in pixels})
    except ImportError:
        pass
    except Exception:
        # Fall back to strict pure-Python path if Pillow errors on load.
        return -1.0, 0

    if bit_depth != 8 or interlace != 0 or color_type not in {0, 2, 4, 6}:
        # Valid non-8-bit or indexed PNG: verify zlib stream decompresses cleanly and check entropy.
        raw = zlib.decompress(b"".join(idat_chunks), max_length=64 * 1024 * 1024)
        if not raw:
            return 0.0, 0
        step = max(1, len(raw) // 4000)
        vals = list(raw[::step])
        mean = sum(vals) / len(vals)
        var = sum((v - mean) ** 2 for v in vals) / len(vals)
        return math.sqrt(var), len(set(vals))

    channels = {0: 1, 2: 3, 4: 2, 6: 4}[color_type]
    bpp = channels
    stride = width * bpp
    expected_len = (stride + 1) * height
    if expected_len > 64 * 1024 * 1024:
        return 10.0, 10
    raw = zlib.decompress(b"".join(idat_chunks))
    if len(raw) < expected_len:
        return -1.0, 0

    row_step = max(1, height // 120)
    col_step = max(1, width // 60)
    prev = bytearray(stride)
    lums: list[float] = []
    buckets: set[tuple[int, int, int]] = set()
    offset = 0
    for y in range(height):
        ftype = raw[offset]
        offset += 1
        src = raw[offset : offset + stride]
        offset += stride
        cur = bytearray(stride)
        if ftype == 0:
            cur[:] = src
        elif ftype == 1:
            for i in range(stride):
                left = cur[i - bpp] if i >= bpp else 0
                cur[i] = (src[i] + left) & 0xFF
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
                cur[i] = (src[i] + _paeth_predictor(left, up, up_left)) & 0xFF
        else:
            return -1.0, 0

        if y % row_step == 0:
            for x in range(0, width, col_step):
                idx = x * bpp
                if channels == 1 or channels == 2:
                    r = g = b = cur[idx]
                else:
                    r, g, b = cur[idx], cur[idx + 1], cur[idx + 2]
                lums.append(0.299 * r + 0.587 * g + 0.114 * b)
                buckets.add((r // 4, g // 4, b // 4))
        prev = cur

    if not lums:
        return 0.0, 0
    mean = sum(lums) / len(lums)
    var = sum((v - mean) ** 2 for v in lums) / len(lums)
    return math.sqrt(var), len(buckets)


def validate_screenshot_png(
    path: Path | str,
    *,
    expected_width: int = 1080,
    expected_height: int = 1920,
    min_bytes: int = 5000,
    min_stddev: float = 2.0,
    min_unique_colors: int = 4,
) -> PNGValidationResult:
    """Verify a PNG screenshot's signature, CRC, dimensions, and visual non-blankness."""
    fp = Path(path)
    if not fp.is_file():
        return PNGValidationResult(False, reason="Screenshot file does not exist.")
    size = fp.stat().st_size
    if size < min_bytes:
        return PNGValidationResult(
            False, size_bytes=size, reason=f"Screenshot too small ({size} bytes < {min_bytes})."
        )
    data = fp.read_bytes()
    if not data.startswith(PNG_SIGNATURE):
        return PNGValidationResult(False, size_bytes=size, reason="Invalid PNG signature.")

    pos = 8
    width = height = bit_depth = color_type = interlace = 0
    saw_ihdr = False
    saw_iend = False
    idat_chunks: list[bytes] = []

    while pos + 12 <= len(data):
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        ctype = data[pos + 4 : pos + 8]
        cdata_start = pos + 8
        cdata_end = cdata_start + length
        if cdata_end + 4 > len(data):
            return PNGValidationResult(False, size_bytes=size, reason="Truncated PNG chunk.")
        cdata = data[cdata_start:cdata_end]
        expected_crc = struct.unpack(">I", data[cdata_end : cdata_end + 4])[0]
        if ctype in {b"IHDR", b"IEND"}:
            actual_crc = zlib.crc32(ctype + cdata) & 0xFFFFFFFF
            if actual_crc != expected_crc:
                return PNGValidationResult(
                    False, size_bytes=size, reason=f"Corrupt PNG {ctype!r} CRC."
                )
        if ctype == b"IHDR":
            if length != 13:
                return PNGValidationResult(
                    False, size_bytes=size, reason="Invalid PNG IHDR length."
                )
            width, height, bit_depth, color_type, _comp, _filt, interlace = struct.unpack(
                ">IIBBBBB", cdata
            )
            saw_ihdr = True
        elif ctype == b"IDAT":
            idat_chunks.append(cdata)
        elif ctype == b"IEND":
            saw_iend = True
            break
        pos = cdata_end + 4

    if not saw_ihdr or not saw_iend or not idat_chunks:
        return PNGValidationResult(
            False, width=width, height=height, size_bytes=size, reason="Incomplete PNG structure."
        )
    if width != expected_width or height != expected_height:
        return PNGValidationResult(
            False,
            width=width,
            height=height,
            size_bytes=size,
            reason=f"Unexpected PNG dimensions {width}x{height} (expected {expected_width}x{expected_height}).",
        )

    try:
        stddev, unique = _sample_png_luminance_stats(
            data, width, height, bit_depth, color_type, interlace, idat_chunks, fp
        )
    except Exception as exc:
        return PNGValidationResult(
            False,
            width=width,
            height=height,
            size_bytes=size,
            reason=f"Failed to decode PNG: {exc}",
        )

    if stddev < 0:
        return PNGValidationResult(
            False, width=width, height=height, size_bytes=size, reason="Corrupt PNG image payload."
        )
    if stddev < min_stddev or unique < min_unique_colors:
        return PNGValidationResult(
            False,
            width=width,
            height=height,
            size_bytes=size,
            stddev=round(stddev, 3),
            unique_samples=unique,
            reason=f"Screenshot appears blank or uniform (stddev={stddev:.2f}, colors={unique}).",
        )

    return PNGValidationResult(
        True,
        width=width,
        height=height,
        size_bytes=size,
        stddev=round(stddev, 3),
        unique_samples=unique,
        reason="ok",
    )


class _SimpleWebSocket:
    """Minimal RFC 6455 client WebSocket over stdlib sockets for CDP control."""

    def __init__(self, url: str, timeout: float = 30.0) -> None:
        self.url = url
        self.timeout = timeout
        self._sock: socket.socket | None = None
        self._buf = bytearray()
        self._connect()

    def _connect(self) -> None:
        parsed = urlparse(self.url)
        scheme = parsed.scheme.lower()
        if scheme not in {"ws", "wss"}:
            raise ScreenshotError(f"Unsupported WebSocket scheme: {scheme}")
        host = parsed.hostname
        if not host:
            raise ScreenshotError("WebSocket URL missing host.")
        port = parsed.port or (443 if scheme == "wss" else 80)
        target = parsed.path or "/"
        if parsed.query:
            target = f"{target}?{parsed.query}"

        raw_sock = socket.create_connection((host, port), timeout=self.timeout)
        raw_sock.settimeout(self.timeout)
        if scheme == "wss":
            ctx = ssl.create_default_context()
            sock: socket.socket = ctx.wrap_socket(raw_sock, server_hostname=host)
        else:
            sock = raw_sock
        self._sock = sock

        key = base64.b64encode(secrets.token_bytes(16)).decode("ascii")
        host_header = f"{host}:{port}" if parsed.port else host
        req = (
            f"GET {target} HTTP/1.1\r\n"
            f"Host: {host_header}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        sock.sendall(req.encode("ascii"))

        header_bytes = bytearray()
        while b"\r\n\r\n" not in header_bytes:
            chunk = sock.recv(4096)
            if not chunk:
                raise ScreenshotError("CDP WebSocket closed during handshake.")
            header_bytes.extend(chunk)
            if len(header_bytes) > 65536:
                raise ScreenshotError("CDP WebSocket handshake header too large.")
        sep = header_bytes.index(b"\r\n\r\n")
        head = header_bytes[:sep].decode("iso-8859-1", errors="replace")
        self._buf.extend(header_bytes[sep + 4 :])
        lines = head.split("\r\n")
        if not lines or "101" not in lines[0]:
            raise ScreenshotError(
                f"CDP WebSocket handshake rejected: {lines[0] if lines else 'empty'}"
            )
        hdrs = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                hdrs[k.strip().lower()] = v.strip()
        expected_accept = base64.b64encode(
            hashlib.sha1((key + _WS_GUID).encode("ascii")).digest()  # noqa: S324  # nosec B324
        ).decode("ascii")
        if hdrs.get("sec-websocket-accept") != expected_accept:
            raise ScreenshotError("CDP WebSocket Sec-WebSocket-Accept mismatch.")

    def _recv_exact(self, n: int) -> bytes:
        assert self._sock is not None
        while len(self._buf) < n:
            chunk = self._sock.recv(max(4096, n - len(self._buf)))
            if not chunk:
                raise ScreenshotError("CDP WebSocket closed unexpectedly.")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        assert self._sock is not None
        mask = secrets.token_bytes(4)
        header = bytearray([0x80 | (opcode & 0x0F)])
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack(">H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack(">Q", length))
        header.extend(mask)
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        self._sock.sendall(bytes(header) + masked)

    def send_text(self, text: str) -> None:
        self._send_frame(0x1, text.encode("utf-8"))

    def recv_text(self, timeout: float | None = None) -> str:
        assert self._sock is not None
        if timeout is not None:
            self._sock.settimeout(max(0.1, timeout))
        fragments = bytearray()
        while True:
            b1, b2 = self._recv_exact(2)
            fin = bool(b1 & 0x80)
            opcode = b1 & 0x0F
            masked = bool(b2 & 0x80)
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._recv_exact(8))[0]
            mask = self._recv_exact(4) if masked else b""
            payload = self._recv_exact(length)
            if masked:
                payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
            if opcode == 0x8:  # Close
                raise ScreenshotError("CDP WebSocket closed by browser.")
            if opcode == 0x9:  # Ping
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:  # Pong
                continue
            fragments.extend(payload)
            if fin:
                return fragments.decode("utf-8", errors="replace")

    def close(self) -> None:
        if self._sock is not None:
            with contextlib.suppress(OSError):
                self._send_frame(0x8, b"")
            with contextlib.suppress(OSError):
                self._sock.close()
            self._sock = None


class CDPClient:
    """Lightweight JSON-RPC client over Chrome DevTools Protocol WebSocket."""

    def __init__(self, ws_url: str, timeout: float = 30.0) -> None:
        self.ws = _SimpleWebSocket(ws_url, timeout=timeout)
        self._next_id = 0
        self.events: list[dict[str, Any]] = []

    def close(self) -> None:
        self.ws.close()

    def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        session_id: str | None = None,
        timeout: float = 30.0,
    ) -> dict[str, Any]:
        self._next_id += 1
        call_id = self._next_id
        msg: dict[str, Any] = {"id": call_id, "method": method}
        if params:
            msg["params"] = params
        if session_id:
            msg["sessionId"] = session_id
        self.ws.send_text(json.dumps(msg))
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ScreenshotError(f"Timed out waiting for CDP response to {method}.")
            try:
                raw = self.ws.recv_text(timeout=remaining)
            except TimeoutError as exc:
                raise ScreenshotError(f"Timed out waiting for CDP response to {method}.") from exc
            payload = json.loads(raw)
            if payload.get("id") == call_id:
                if "error" in payload:
                    err = payload["error"]
                    raise ScreenshotError(f"CDP error in {method}: {err.get('message', err)}")
                return payload.get("result", {})
            self.events.append(payload)

    def wait_for_event(
        self, method: str, *, session_id: str | None = None, timeout: float = 30.0
    ) -> dict[str, Any]:
        for idx, ev in enumerate(self.events):
            if ev.get("method") == method and (
                session_id is None or ev.get("sessionId") == session_id
            ):
                return self.events.pop(idx)
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ScreenshotError(f"Timed out waiting for CDP event {method}.")
            try:
                raw = self.ws.recv_text(timeout=remaining)
            except TimeoutError as exc:
                raise ScreenshotError(f"Timed out waiting for CDP event {method}.") from exc
            payload = json.loads(raw)
            if payload.get("method") == method and (
                session_id is None or payload.get("sessionId") == session_id
            ):
                return payload
            self.events.append(payload)


def resolve_remote_cdp_ws_url(remote_url: str, timeout: float = 10.0) -> str:
    """Resolve an ``http(s)://`` remote Chromium endpoint to its ``webSocketDebuggerUrl``."""
    cleaned = validate_remote_browser_url(remote_url)
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() in {"ws", "wss"}:
        return cleaned
    version_url = cleaned.rstrip("/") + "/json/version"
    try:
        resp = requests.get(version_url, timeout=timeout, verify=True)
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        raise ScreenshotError(f"Cannot connect to remote Chromium at {cleaned}: {exc}") from exc
    ws_url = data.get("webSocketDebuggerUrl")
    if not ws_url:
        raise ScreenshotError("Remote Chromium /json/version did not return webSocketDebuggerUrl.")
    return str(ws_url)


def _terminate_process_group(proc: subprocess.Popen[bytes] | None) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is None:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except OSError:
                proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                except OSError:
                    proc.kill()
                proc.wait(timeout=3)
    except OSError:
        pass
    finally:
        for stream in (proc.stdout, proc.stderr, proc.stdin):
            if stream is not None:
                with contextlib.suppress(OSError):
                    stream.close()


SCREENSHOT_PRESETS: dict[str, dict[str, Any]] = {
    "default": {"theme": None, "zoom": 1.0, "scroll_target": "top"},
    "dark": {"theme": "dark", "zoom": 1.0, "scroll_target": "top"},
    "light": {"theme": "light", "zoom": 1.0, "scroll_target": "top"},
    "repository-header": {"theme": None, "zoom": 1.05, "scroll_target": "header"},
    "readme-focused": {"theme": None, "zoom": 1.0, "scroll_target": "readme"},
}


def resolve_screenshot_preset(
    preset: str | None, *, fallback_theme: str = "dark", fallback_zoom: float = 1.0
) -> dict[str, Any]:
    """Resolve effective ``(preset, theme, zoom, scroll_target)`` for Screenshot Engine V2."""
    name = str(preset or "default").strip().lower()
    spec = SCREENSHOT_PRESETS.get(name, SCREENSHOT_PRESETS["default"])
    if name not in SCREENSHOT_PRESETS:
        name = "default"
    theme = str(spec["theme"] or fallback_theme or "dark").lower()
    if theme not in {"dark", "light"}:
        theme = "dark"
    zoom = float(fallback_zoom if fallback_zoom != 1.0 else spec["zoom"])
    zoom = max(0.5, min(2.0, zoom))
    return {
        "preset": name,
        "theme": theme,
        "zoom": zoom,
        "scroll_target": spec["scroll_target"],
    }


class ScreenshotEngine:
    """Isolated, validated vertical PNG screenshot engine for GitHub repository pages."""

    def __init__(self, config: RepoFluxConfig, *, sleep_fn: Any = time.sleep) -> None:
        self.config = config
        self._sleep = sleep_fn
        conc = max(1, int(config.screenshot.get("concurrency", 1)))
        self._semaphore = threading.Semaphore(conc)
        self._pool_lock = threading.Lock()
        self._pooled_proc: subprocess.Popen[bytes] | None = None
        self._pooled_ws_url: str | None = None
        self._pooled_exec: str | None = None
        self._pooled_dir: Path | None = None
        self._pooled_uses: int = 0

    def reset_browser(self) -> None:
        """Terminate any pooled local Chromium instance and remove its temporary profile."""
        with self._pool_lock:
            _terminate_process_group(self._pooled_proc)
            self._pooled_proc = None
            self._pooled_ws_url = None
            self._pooled_exec = None
            self._pooled_uses = 0
            if self._pooled_dir is not None:
                shutil.rmtree(self._pooled_dir, ignore_errors=True)
                self._pooled_dir = None

    def close(self) -> None:
        """Cleanly shut down any reused Chromium browser instance."""
        self.reset_browser()

    def _should_use_no_sandbox(self) -> bool:
        setting = str(self.config.screenshot.get("no_sandbox", "auto")).lower()
        if setting == "true":
            return True
        if setting == "false":
            return False
        return is_termux() or is_container() or (hasattr(os, "geteuid") and os.geteuid() == 0)

    def _viewport_dimensions(self) -> tuple[int, int, int, int, int]:
        shot = self.config.screenshot
        width = int(shot.get("width", 1080))
        height = int(shot.get("height", 1920))
        dsf = max(1, int(shot.get("device_scale_factor", 2)))
        if width % dsf != 0 or height % dsf != 0:
            dsf = 1
        return width, height, width // dsf, height // dsf, dsf

    def capture(
        self,
        url: str,
        output_path: Path | str,
        *,
        owner: str | None = None,
        repo_name: str | None = None,
        theme: str | None = None,
        preset: str | None = None,
        zoom: float | None = None,
        timeout_seconds: int | None = None,
    ) -> ScreenshotResult:
        """Capture and verify a genuine repository screenshot with bounded concurrency and retries."""
        try:
            canonical_url = validate_github_repo_url(url)
        except SecurityError as exc:
            return ScreenshotResult(False, error=str(exc), retryable=False)

        parts = [p for p in urlparse(canonical_url).path.split("/") if p]
        eff_owner = owner or parts[0]
        eff_repo = repo_name or parts[1]
        cfg_theme = str(self.config.screenshot.get("theme", "dark")).lower()
        cfg_preset = (
            preset if preset is not None else str(self.config.screenshot.get("preset", "default"))
        )
        cfg_zoom = float(zoom if zoom is not None else self.config.screenshot.get("page_zoom", 1.0))
        resolved = resolve_screenshot_preset(
            cfg_preset,
            fallback_theme=(theme or cfg_theme),
            fallback_zoom=cfg_zoom,
        )
        eff_theme = str(
            theme.lower() if theme and theme.lower() in {"dark", "light"} else resolved["theme"]
        )
        self._active_preset = resolved
        timeout = int(timeout_seconds or self.config.screenshot.get("timeout_seconds", 60))
        max_retries = max(0, int(self.config.screenshot.get("max_retries", 2)))
        dest = Path(output_path)
        ensure_private_dir(dest.parent, mode=0o700)
        ensure_private_dir(self.config.paths.tmp_dir, mode=0o700)

        last_err = "Screenshot capture failed."
        last_retryable = True
        backend_used = str(self.config.screenshot.get("backend", "auto")).lower()

        with self._semaphore:
            for attempt in range(1, max_retries + 2):
                tmp_dir = Path(
                    tempfile.mkdtemp(prefix="repoflux-shot-", dir=str(self.config.paths.tmp_dir))
                )
                try:
                    result = self._capture_once(
                        canonical_url=canonical_url,
                        owner=eff_owner,
                        repo_name=eff_repo,
                        theme=eff_theme,
                        timeout=timeout,
                        tmp_dir=tmp_dir,
                        dest=dest,
                    )
                    if result.success:
                        return result
                    last_err = result.error or last_err
                    last_retryable = result.retryable
                    backend_used = result.backend or backend_used
                except ScreenshotError as exc:
                    last_err = str(exc)
                    last_retryable = exc.retryable
                except Exception as exc:
                    last_err = f"Unexpected screenshot error: {exc}"
                    last_retryable = True
                finally:
                    shutil.rmtree(tmp_dir, ignore_errors=True)

                if not last_retryable or attempt > max_retries:
                    break
                delay = backoff_delay(attempt, base=2.0, max_delay=20.0)
                log.warning(
                    "Screenshot attempt %d/%d failed for %s (%s); retrying in %.1fs.",
                    attempt,
                    max_retries + 1,
                    canonical_url,
                    last_err,
                    delay,
                )
                self._sleep(delay)

        return ScreenshotResult(
            False,
            backend=backend_used,
            error=last_err,
            retryable=last_retryable,
        )

    def _capture_once(
        self,
        *,
        canonical_url: str,
        owner: str,
        repo_name: str,
        theme: str,
        timeout: int,
        tmp_dir: Path,
        dest: Path,
    ) -> ScreenshotResult:
        backend = str(self.config.screenshot.get("backend", "auto")).lower()
        remote_url = self.config.screenshot.get("remote_url")

        if backend == "remote" or (
            backend == "auto"
            and remote_url
            and not detect_browser(self.config.screenshot.get("browser_executable")).found
        ):
            if not remote_url:
                raise ScreenshotError("No remote Chromium URL configured.", retryable=False)
            ws_url = resolve_remote_cdp_ws_url(str(remote_url), timeout=min(15.0, float(timeout)))
            return self._capture_via_cdp(
                ws_url=ws_url,
                canonical_url=canonical_url,
                owner=owner,
                repo_name=repo_name,
                theme=theme,
                timeout=timeout,
                tmp_dir=tmp_dir,
                dest=dest,
                backend_label="remote",
                isolated_context=True,
            )

        info = detect_browser(self.config.screenshot.get("browser_executable"))
        if not info.found or not info.executable:
            raise ScreenshotError(
                "No compatible Chromium browser found. Install Chromium (Termux: `pkg install x11-repo && pkg install chromium`; Kali/Debian: `sudo apt install chromium`) or configure screenshot.remote_url.",
                retryable=False,
            )
        if not info.compatible:
            detail = "; ".join(info.warnings) or "incompatible executable"
            raise ScreenshotError(
                f"Browser {info.executable} is incompatible: {detail}", retryable=False
            )

        if backend == "cli":
            return self._capture_via_cli(
                executable=info.executable,
                canonical_url=canonical_url,
                owner=owner,
                repo_name=repo_name,
                theme=theme,
                timeout=timeout,
                tmp_dir=tmp_dir,
                dest=dest,
            )

        try:
            return self._capture_via_local_cdp(
                executable=info.executable,
                canonical_url=canonical_url,
                owner=owner,
                repo_name=repo_name,
                theme=theme,
                timeout=timeout,
                tmp_dir=tmp_dir,
                dest=dest,
            )
        except ScreenshotError:
            if backend == "cdp":
                raise
            return self._capture_via_cli(
                executable=info.executable,
                canonical_url=canonical_url,
                owner=owner,
                repo_name=repo_name,
                theme=theme,
                timeout=timeout,
                tmp_dir=tmp_dir,
                dest=dest,
            )

    def _acquire_pooled_browser(self, executable: str, timeout: int) -> str:
        """Start or reuse a local Chromium instance safely bounded by max_captures_per_browser."""
        max_uses = max(1, int(self.config.screenshot.get("max_captures_per_browser", 10)))
        with self._pool_lock:
            alive = (
                self._pooled_proc is not None
                and self._pooled_proc.poll() is None
                and self._pooled_ws_url is not None
                and self._pooled_exec == executable
                and self._pooled_uses < max_uses
            )
            if alive and self._pooled_ws_url is not None:
                self._pooled_uses += 1
                return self._pooled_ws_url
            _terminate_process_group(self._pooled_proc)
            if self._pooled_dir is not None:
                shutil.rmtree(self._pooled_dir, ignore_errors=True)
            ensure_private_dir(self.config.paths.tmp_dir, mode=0o700)
            pool_dir = Path(
                tempfile.mkdtemp(prefix="repoflux-pool-", dir=str(self.config.paths.tmp_dir))
            )
            profile_dir = pool_dir / "profile"
            ensure_private_dir(profile_dir, mode=0o700)
            flags = [
                executable,
                "--headless=new",
                "--remote-debugging-port=0",
                "--remote-debugging-address=127.0.0.1",
                f"--user-data-dir={profile_dir}",
                "--disable-gpu",
                "--disable-dev-shm-usage",
                "--disable-extensions",
                "--disable-background-networking",
                "--disable-sync",
                "--disable-translate",
                "--disable-default-apps",
                "--disable-popup-blocking",
                "--hide-scrollbars",
                "--mute-audio",
                "--no-first-run",
                "--no-default-browser-check",
                "--metrics-recording-only",
                "--window-size=1080,1920",
            ]
            if self._should_use_no_sandbox():
                flags.append("--no-sandbox")
            flags.append("about:blank")
            proc = subprocess.Popen(
                flags,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
            try:
                ws_url = self._read_devtools_url(proc, timeout=min(20.0, float(timeout)))
            except Exception:
                _terminate_process_group(proc)
                shutil.rmtree(pool_dir, ignore_errors=True)
                raise
            self._pooled_proc = proc
            self._pooled_ws_url = ws_url
            self._pooled_exec = executable
            self._pooled_dir = pool_dir
            self._pooled_uses = 1
            return ws_url

    def _capture_via_local_cdp(
        self,
        *,
        executable: str,
        canonical_url: str,
        owner: str,
        repo_name: str,
        theme: str,
        timeout: int,
        tmp_dir: Path,
        dest: Path,
    ) -> ScreenshotResult:
        if bool(self.config.screenshot.get("reuse_browser", True)):
            try:
                ws_url = self._acquire_pooled_browser(executable, timeout)
                res = self._capture_via_cdp(
                    ws_url=ws_url,
                    canonical_url=canonical_url,
                    owner=owner,
                    repo_name=repo_name,
                    theme=theme,
                    timeout=timeout,
                    tmp_dir=tmp_dir,
                    dest=dest,
                    backend_label="cdp-pool",
                    isolated_context=True,
                )
                if not res.success and res.retryable:
                    self.reset_browser()
                return res
            except ScreenshotError:
                self.reset_browser()
                raise

        profile_dir = tmp_dir / "profile"
        ensure_private_dir(profile_dir, mode=0o700)
        flags = [
            executable,
            "--headless=new",
            "--remote-debugging-port=0",
            "--remote-debugging-address=127.0.0.1",
            f"--user-data-dir={profile_dir}",
            "--disable-gpu",
            "--disable-dev-shm-usage",
            "--disable-extensions",
            "--disable-background-networking",
            "--disable-sync",
            "--disable-translate",
            "--disable-default-apps",
            "--disable-popup-blocking",
            "--hide-scrollbars",
            "--mute-audio",
            "--no-first-run",
            "--no-default-browser-check",
            "--metrics-recording-only",
            "--window-size=1080,1920",
        ]
        if self._should_use_no_sandbox():
            flags.append("--no-sandbox")
        flags.append("about:blank")

        proc: subprocess.Popen[bytes] | None = None
        try:
            proc = subprocess.Popen(
                flags,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
            ws_url = self._read_devtools_url(proc, timeout=min(20.0, float(timeout)))
            return self._capture_via_cdp(
                ws_url=ws_url,
                canonical_url=canonical_url,
                owner=owner,
                repo_name=repo_name,
                theme=theme,
                timeout=timeout,
                tmp_dir=tmp_dir,
                dest=dest,
                backend_label="cdp",
                isolated_context=False,
            )
        finally:
            _terminate_process_group(proc)

    @staticmethod
    def _read_devtools_url(proc: subprocess.Popen[bytes], timeout: float = 20.0) -> str:
        assert proc.stderr is not None
        found: list[str] = []
        stderr_lines: list[str] = []

        def reader() -> None:
            assert proc.stderr is not None
            for raw in iter(proc.stderr.readline, b""):
                line = raw.decode("utf-8", errors="replace").strip()
                stderr_lines.append(line)
                match = _DEVTOOLS_WS_RE.search(line)
                if match:
                    found.append(match.group(1))
                    return

        thread = threading.Thread(target=reader, daemon=True)
        thread.start()
        thread.join(timeout=timeout)
        if found:
            return found[0]
        if proc.poll() is not None:
            tail = " | ".join(stderr_lines[-3:])
            raise ScreenshotError(f"Chromium exited prematurely (code {proc.returncode}): {tail}")
        raise ScreenshotError("Timed out waiting for Chromium DevTools endpoint.")

    def _capture_via_cdp(
        self,
        *,
        ws_url: str,
        canonical_url: str,
        owner: str,
        repo_name: str,
        theme: str,
        timeout: int,
        tmp_dir: Path,
        dest: Path,
        backend_label: str,
        isolated_context: bool,
    ) -> ScreenshotResult:
        width, height, css_w, css_h, dsf = self._viewport_dimensions()
        settle = float(self.config.screenshot.get("settle_seconds", 2.5))
        min_bytes = int(self.config.screenshot.get("min_file_bytes", 5000))
        deadline = time.monotonic() + timeout
        client = CDPClient(ws_url, timeout=min(15.0, float(timeout)))
        browser_context_id: str | None = None
        target_id: str | None = None
        session_id: str | None = None

        def rem() -> float:
            left = deadline - time.monotonic()
            if left <= 0.5:
                raise ScreenshotError("Screenshot capture timed out.")
            return left

        try:
            if isolated_context:
                ctx_res = client.call(
                    "Target.createBrowserContext", {"disposeOnDetach": True}, timeout=rem()
                )
                browser_context_id = ctx_res.get("browserContextId")
            create_params: dict[str, Any] = {"url": "about:blank"}
            if browser_context_id:
                create_params["browserContextId"] = browser_context_id
            target_res = client.call("Target.createTarget", create_params, timeout=rem())
            target_id = target_res.get("targetId")
            if not target_id:
                raise ScreenshotError("CDP failed to create isolated target.")
            attach_res = client.call(
                "Target.attachToTarget",
                {"targetId": target_id, "flatten": True},
                timeout=rem(),
            )
            session_id = attach_res.get("sessionId")

            client.call("Page.enable", session_id=session_id, timeout=rem())
            client.call("Network.enable", session_id=session_id, timeout=rem())
            client.call("Runtime.enable", session_id=session_id, timeout=rem())
            client.call(
                "Network.setUserAgentOverride",
                {
                    "userAgent": (
                        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                        f"(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36 RepoFlux/{get_version()}"
                    )
                },
                session_id=session_id,
                timeout=rem(),
            )
            color_cookie = quote(json.dumps({"color_mode": theme}, separators=(",", ":")))
            client.call(
                "Network.setCookie",
                {
                    "name": "color_mode",
                    "value": color_cookie,
                    "domain": "github.com",
                    "path": "/",
                    "secure": True,
                },
                session_id=session_id,
                timeout=rem(),
            )
            client.call(
                "Emulation.setEmulatedMedia",
                {"features": [{"name": "prefers-color-scheme", "value": theme}]},
                session_id=session_id,
                timeout=rem(),
            )
            client.call(
                "Emulation.setDeviceMetricsOverride",
                {
                    "width": css_w,
                    "height": css_h,
                    "deviceScaleFactor": dsf,
                    "mobile": False,
                    "screenWidth": css_w,
                    "screenHeight": css_h,
                },
                session_id=session_id,
                timeout=rem(),
            )

            nav = client.call(
                "Page.navigate", {"url": canonical_url}, session_id=session_id, timeout=rem()
            )
            if nav.get("errorText"):
                raise ScreenshotError(f"Navigation failed: {nav['errorText']}")
            frame_id = nav.get("frameId")

            client.wait_for_event("Page.loadEventFired", session_id=session_id, timeout=rem())

            if settle > 0:
                self._sleep(min(settle, max(0.0, rem() - 5.0)))

            # Wait briefly for webfonts, optionally dismiss cookie banners, and apply preset framing.
            active_preset = getattr(self, "_active_preset", None) or resolve_screenshot_preset(
                str(self.config.screenshot.get("preset", "default")),
                fallback_theme=theme,
                fallback_zoom=float(self.config.screenshot.get("page_zoom", 1.0)),
            )
            dismiss_cookies = bool(self.config.screenshot.get("dismiss_cookie_banner", True))
            scroll_target = str(active_preset.get("scroll_target", "top"))
            zoom_val = float(active_preset.get("zoom", 1.0))

            prep_expr = (
                "(async () => {"
                "try { if (document.fonts && document.fonts.ready) { "
                "await Promise.race([document.fonts.ready, new Promise(r => setTimeout(r, 2000))]); } } catch (e) {}"
                + (
                    "try { document.querySelectorAll("
                    "'[data-testid=\"cookie-consent-banner\"], .js-cookie-consent-banner, #wcpConsentBannerCtrl'"
                    ").forEach(el => { el.style.display = 'none'; }); } catch (e) {}"
                    if dismiss_cookies
                    else ""
                )
                + (
                    f"try {{ document.documentElement.style.zoom = '{zoom_val:.2f}'; }} catch (e) {{}}"
                    if abs(zoom_val - 1.0) >= 0.01
                    else ""
                )
                + (
                    "try { const rm = document.querySelector('#readme, article.markdown-body'); "
                    "if (rm) { const y = Math.max(0, rm.getBoundingClientRect().top + window.scrollY - 24); "
                    "window.scrollTo(0, y); } } catch (e) {}"
                    if scroll_target == "readme"
                    else (
                        "try { const hdr = document.querySelector('#repository-container-header, main h1'); "
                        "if (hdr) { const y = Math.max(0, hdr.getBoundingClientRect().top + window.scrollY); "
                        "window.scrollTo(0, y); } else { window.scrollTo(0, 0); } } catch (e) {}"
                        if scroll_target == "header"
                        else "window.scrollTo(0, 0);"
                    )
                )
                + "return true; })()"
            )
            try:
                client.call(
                    "Runtime.evaluate",
                    {"expression": prep_expr, "awaitPromise": True, "returnByValue": True},
                    session_id=session_id,
                    timeout=min(5.0, rem()),
                )
            except Exception as exc:
                log.debug("Ignoring non-fatal CDP layout preparation error: %s", exc)

            http_status: int | None = None
            for ev in client.events:
                if ev.get("method") == "Network.responseReceived":
                    ep = ev.get("params", {})
                    if ep.get("type") == "Document" and (
                        frame_id is None or ep.get("frameId") == frame_id
                    ):
                        http_status = int(ep.get("response", {}).get("status", 0)) or None

            inspect_expr = (
                "(() => {"
                "const readme = document.querySelector('#readme, article.markdown-body');"
                "const header = document.querySelector('#repository-container-header, strong[itemprop=\"name\"]');"
                "const starEl = document.querySelector('#repo-stars-counter-star, a[href$=\"/stargazers\"]');"
                "const body = document.body ? (document.body.innerText || '') : '';"
                "return JSON.stringify({"
                "href: location.href,"
                "title: document.title || '',"
                "readyState: document.readyState || '',"
                "hasReadme: Boolean(readme && (readme.innerText || '').trim().length > 20),"
                "hasHeader: Boolean(header),"
                "hasStarCount: Boolean(starEl),"
                "scrollY: window.scrollY || 0,"
                "bodyText: body.slice(0, 4000)"
                "});"
                "})()"
            )
            eval_res = client.call(
                "Runtime.evaluate",
                {"expression": inspect_expr, "returnByValue": True},
                session_id=session_id,
                timeout=rem(),
            )
            raw_val = eval_res.get("result", {}).get("value", "{}")
            page_info = json.loads(raw_val) if isinstance(raw_val, str) else {}
            ok, reason, retryable = validate_page_content(
                final_url=str(page_info.get("href", "")),
                title=str(page_info.get("title", "")),
                body_text=str(page_info.get("bodyText", "")),
                http_status=http_status,
                repo_name=repo_name,
                owner=owner,
            )
            if not ok:
                return ScreenshotResult(
                    False, backend=backend_label, error=reason, retryable=retryable
                )

            shot_res = client.call(
                "Page.captureScreenshot",
                {
                    "format": "png",
                    "fromSurface": True,
                    "clip": {"x": 0, "y": 0, "width": css_w, "height": css_h, "scale": 1},
                },
                session_id=session_id,
                timeout=rem(),
            )
            b64_data = shot_res.get("data")
            if not b64_data:
                raise ScreenshotError("CDP returned empty screenshot payload.")
            png_bytes = base64.b64decode(b64_data)
            tmp_png = tmp_dir / "capture.png"
            tmp_png.write_bytes(png_bytes)

            check = validate_screenshot_png(
                tmp_png,
                expected_width=width,
                expected_height=height,
                min_bytes=min_bytes,
            )
            if not check.valid:
                return ScreenshotResult(
                    False, backend=backend_label, error=check.reason, retryable=True
                )

            staged = dest.parent / f".{dest.name}.{os.getpid()}.tmp"
            shutil.copyfile(tmp_png, staged)
            os.chmod(staged, 0o600)
            os.replace(staged, dest)
            return ScreenshotResult(
                success=True,
                path=dest,
                backend=backend_label,
                width=check.width,
                height=check.height,
                size_bytes=check.size_bytes,
                has_readme=bool(page_info.get("hasReadme")),
            )
        finally:
            try:
                if target_id:
                    client.call("Target.closeTarget", {"targetId": target_id}, timeout=3.0)
            except Exception as exc:
                log.debug("Ignoring CDP Target.closeTarget cleanup error: %s", exc)
            try:
                if browser_context_id:
                    client.call(
                        "Target.disposeBrowserContext",
                        {"browserContextId": browser_context_id},
                        timeout=3.0,
                    )
            except Exception as exc:
                log.debug("Ignoring CDP Target.disposeBrowserContext cleanup error: %s", exc)
            client.close()

    def _capture_via_cli(
        self,
        *,
        executable: str,
        canonical_url: str,
        owner: str,
        repo_name: str,
        theme: str,
        timeout: int,
        tmp_dir: Path,
        dest: Path,
    ) -> ScreenshotResult:
        width, height, css_w, css_h, dsf = self._viewport_dimensions()
        min_bytes = int(self.config.screenshot.get("min_file_bytes", 5000))
        profile_dir = tmp_dir / "profile-cli"
        ensure_private_dir(profile_dir, mode=0o700)
        tmp_png = tmp_dir / "cli.png"

        # Pre-check HTTP/page HTML with minimal request to avoid saving 404/login pages blindly.
        try:
            resp = requests.get(  # nosec B113
                canonical_url,
                timeout=min(15, timeout),
                verify=True,
                headers={"User-Agent": f"RepoFlux/{get_version()}"},
            )
            ok, reason, retryable = validate_page_content(
                final_url=str(resp.url),
                title="",
                body_text=re.sub(r"<[^>]+>", " ", resp.text[:40000]),
                http_status=resp.status_code,
                repo_name=repo_name,
                owner=owner,
            )
            if not ok:
                return ScreenshotResult(False, backend="cli", error=reason, retryable=retryable)
        except requests.RequestException as exc:
            raise ScreenshotError(
                f"Failed to verify repository page before CLI capture: {exc}"
            ) from exc

        flags = [
            executable,
            "--headless=new",
            f"--user-data-dir={profile_dir}",
            f"--window-size={css_w},{css_h}",
            f"--force-device-scale-factor={dsf}",
            f"--screenshot={tmp_png}",
            "--virtual-time-budget=8000",
            "--disable-gpu",
            "--disable-dev-shm-usage",
            "--disable-extensions",
            "--hide-scrollbars",
            "--mute-audio",
            "--no-first-run",
        ]
        if theme == "dark":
            flags.append("--force-dark-mode")
        if self._should_use_no_sandbox():
            flags.append("--no-sandbox")
        flags.append(canonical_url)

        proc: subprocess.Popen[bytes] | None = None
        try:
            proc = subprocess.Popen(
                flags,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
            try:
                _, stderr = proc.communicate(timeout=timeout)
            except subprocess.TimeoutExpired as exc:
                _terminate_process_group(proc)
                raise ScreenshotError(f"Chromium CLI timed out after {timeout}s.") from exc
            if proc.returncode != 0 and not tmp_png.is_file():
                err_txt = (stderr or b"").decode("utf-8", errors="replace").strip()[-300:]
                raise ScreenshotError(f"Chromium CLI failed (code {proc.returncode}): {err_txt}")
        finally:
            _terminate_process_group(proc)

        check = validate_screenshot_png(
            tmp_png,
            expected_width=width,
            expected_height=height,
            min_bytes=min_bytes,
        )
        if not check.valid:
            return ScreenshotResult(False, backend="cli", error=check.reason, retryable=True)

        staged = dest.parent / f".{dest.name}.{os.getpid()}.tmp"
        shutil.copyfile(tmp_png, staged)
        os.chmod(staged, 0o600)
        os.replace(staged, dest)
        return ScreenshotResult(
            success=True,
            path=dest,
            backend="cli",
            width=check.width,
            height=check.height,
            size_bytes=check.size_bytes,
            has_readme=True,
        )
