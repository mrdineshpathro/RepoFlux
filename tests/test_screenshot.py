"""Tests for PNG validation, page-content checks, browser detection, and CDP capture."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import socket
import struct
import threading
from pathlib import Path
from typing import Any

from repoflux.config import RepoFluxConfig
from repoflux.screenshot import (
    ScreenshotEngine,
    detect_browser,
    validate_page_content,
    validate_screenshot_png,
)

from tests.conftest import make_test_png

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class MockCDPServer:
    """Minimal RFC 6455 WebSocket server speaking a subset of Chrome DevTools Protocol."""

    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(5)
        self._sock.settimeout(0.5)
        self.port = self._sock.getsockname()[1]
        self.url = f"ws://127.0.0.1:{self.port}/devtools/browser/mock"
        self._stop = threading.Event()
        self.methods_seen: list[str] = []
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        with contextlib.suppress(OSError):
            self._sock.close()
        self._thread.join(timeout=2)

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except OSError:
                continue
            threading.Thread(target=self._handle_conn, args=(conn,), daemon=True).start()

    @staticmethod
    def _recv_exact(conn: socket.socket, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = conn.recv(n - len(buf))
            if not chunk:
                raise EOFError
            buf.extend(chunk)
        return bytes(buf)

    @staticmethod
    def _send_text(conn: socket.socket, text: str) -> None:
        payload = text.encode("utf-8")
        hdr = bytearray([0x81])
        if len(payload) < 126:
            hdr.append(len(payload))
        elif len(payload) < 65536:
            hdr.append(126)
            hdr.extend(struct.pack(">H", len(payload)))
        else:
            hdr.append(127)
            hdr.extend(struct.pack(">Q", len(payload)))
        conn.sendall(bytes(hdr) + payload)

    def _handle_conn(self, conn: socket.socket) -> None:
        conn.settimeout(5.0)
        try:
            req = bytearray()
            while b"\r\n\r\n" not in req:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                req.extend(chunk)
            headers: dict[str, str] = {}
            for line in req.decode("iso-8859-1").split("\r\n")[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()
            key = headers["sec-websocket-key"]
            accept = base64.b64encode(
                hashlib.sha1((key + _WS_GUID).encode("ascii"), usedforsecurity=False).digest()
            ).decode("ascii")
            conn.sendall(
                (
                    "HTTP/1.1 101 Switching Protocols\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                ).encode("ascii")
            )
            while not self._stop.is_set():
                b1, b2 = self._recv_exact(conn, 2)
                opcode = b1 & 0x0F
                if opcode == 0x8:
                    return
                masked = bool(b2 & 0x80)
                length = b2 & 0x7F
                if length == 126:
                    length = struct.unpack(">H", self._recv_exact(conn, 2))[0]
                elif length == 127:
                    length = struct.unpack(">Q", self._recv_exact(conn, 8))[0]
                mask = self._recv_exact(conn, 4) if masked else b""
                payload = self._recv_exact(conn, length)
                if masked:
                    payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
                msg = json.loads(payload.decode("utf-8"))
                self.methods_seen.append(msg["method"])
                reply, events = self._handler(msg)
                self._send_text(conn, json.dumps({"id": msg["id"], "result": reply}))
                for ev in events:
                    self._send_text(conn, json.dumps(ev))
        except OSError:
            return
        finally:
            conn.close()


def test_png_validation_checks_dimensions_blank_and_crc(tmp_path: Path) -> None:
    good = tmp_path / "good.png"
    good.write_bytes(make_test_png(1080, 1920, pad_bytes=2000))
    res = validate_screenshot_png(good, expected_width=1080, expected_height=1920, min_bytes=5000)
    assert res.valid is True
    assert res.width == 1080 and res.height == 1920

    wrong_dim = tmp_path / "wrong.png"
    wrong_dim.write_bytes(make_test_png(800, 600, pad_bytes=2000))
    assert (
        validate_screenshot_png(
            wrong_dim, expected_width=1080, expected_height=1920, min_bytes=100
        ).valid
        is False
    )

    blank = tmp_path / "blank.png"
    blank.write_bytes(make_test_png(1080, 1920, blank=True, pad_bytes=5000))
    res_blank = validate_screenshot_png(
        blank, expected_width=1080, expected_height=1920, min_bytes=100
    )
    assert res_blank.valid is False
    assert "blank" in res_blank.reason.lower()

    corrupt = tmp_path / "corrupt.png"
    raw = bytearray(good.read_bytes())
    raw[29] ^= 0xFF  # Flip a bit inside IHDR CRC.
    corrupt.write_bytes(bytes(raw))
    assert (
        validate_screenshot_png(
            corrupt, expected_width=1080, expected_height=1920, min_bytes=100
        ).valid
        is False
    )


def test_validate_page_content_blocks_errors_login_and_captcha() -> None:
    ok, _, _ = validate_page_content(
        final_url="https://github.com/alice/scanner",
        title="GitHub - alice/scanner: Security tool",
        body_text="alice / scanner Public Star 200 README This is a real security scanner repository.",
        http_status=200,
        repo_name="scanner",
        owner="alice",
    )
    assert ok is True

    ok_login, reason, retryable = validate_page_content(
        final_url="https://github.com/login?return_to=%2Falice%2Fscanner",
        title="Sign in to GitHub",
        body_text="Sign in to GitHub username password" * 5,
        http_status=200,
        repo_name="scanner",
        owner="alice",
    )
    assert not ok_login and retryable and "login" in reason.lower()

    ok_404, _, retry_404 = validate_page_content(
        final_url="https://github.com/alice/missing",
        title="Page not found",
        body_text="404 Not found" * 10,
        http_status=404,
        repo_name="missing",
        owner="alice",
    )
    assert not ok_404 and retry_404 is False

    ok_cap, _, _ = validate_page_content(
        final_url="https://github.com/alice/scanner",
        title="Verification",
        body_text="Please verify you are human before continuing to scanner" * 5,
        http_status=200,
        repo_name="scanner",
        owner="alice",
    )
    assert not ok_cap


def test_cdp_remote_capture_and_retry_recovery(config: RepoFluxConfig, tmp_path: Path) -> None:
    good_b64 = base64.b64encode(make_test_png(1080, 1920, pad_bytes=2000)).decode("ascii")
    blank_b64 = base64.b64encode(make_test_png(1080, 1920, blank=True, pad_bytes=5000)).decode(
        "ascii"
    )
    capture_calls = 0

    def handler(msg: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        nonlocal capture_calls
        m = msg["method"]
        sid = msg.get("sessionId")
        if m == "Target.createBrowserContext":
            return {"browserContextId": "ctx-1"}, []
        if m == "Target.createTarget":
            return {"targetId": "tgt-1"}, []
        if m == "Target.attachToTarget":
            return {"sessionId": "sess-1"}, []
        if m == "Page.navigate":
            return {"frameId": "f1"}, [
                {
                    "method": "Network.responseReceived",
                    "sessionId": sid,
                    "params": {"type": "Document", "frameId": "f1", "response": {"status": 200}},
                },
                {"method": "Page.loadEventFired", "sessionId": sid, "params": {}},
            ]
        if m == "Runtime.evaluate":
            info = {
                "href": "https://github.com/alice/sec-tool",
                "title": "GitHub - alice/sec-tool",
                "readyState": "complete",
                "hasReadme": True,
                "bodyText": "alice/sec-tool Public repository README documentation contents here.",
            }
            return {"result": {"value": json.dumps(info)}}, []
        if m == "Page.captureScreenshot":
            capture_calls += 1
            # First attempt returns blank PNG to verify automatic retry recovery.
            return {"data": blank_b64 if capture_calls == 1 else good_b64}, []
        return {}, []

    server = MockCDPServer(handler)
    try:
        config.screenshot["backend"] = "remote"
        config.screenshot["remote_url"] = server.url
        config.screenshot["settle_seconds"] = 0
        config.screenshot["max_retries"] = 2
        engine = ScreenshotEngine(config, sleep_fn=lambda _: None)
        out = tmp_path / "shot.png"
        res = engine.capture("https://github.com/alice/sec-tool", out)
        assert res.success is True, res.error
        assert res.width == 1080 and res.height == 1920
        assert res.has_readme is True
        assert out.is_file()
        assert capture_calls == 2
        assert "Emulation.setEmulatedMedia" in server.methods_seen
        assert "Network.setCookie" in server.methods_seen
        assert "Target.disposeBrowserContext" in server.methods_seen
    finally:
        server.close()


def test_detect_browser_handles_missing_and_rejects_bad_url(
    config: RepoFluxConfig, tmp_path: Path
) -> None:
    info = detect_browser(str(tmp_path / "nonexistent-chromium"))
    # Even if PATH happens not to have chromium, configured missing path shouldn't crash.
    assert isinstance(info.found, bool)

    engine = ScreenshotEngine(config)
    res = engine.capture("http://evil.example/a/b", tmp_path / "out.png")
    assert res.success is False
    assert res.retryable is False
