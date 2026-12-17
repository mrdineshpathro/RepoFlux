"""Isolated headless Chromium CDP browser session controller for FluxCapture V3."""

from __future__ import annotations

import base64
import contextlib
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

from repoflux import get_version
from repoflux.capture._png import has_pillow
from repoflux.config import RepoFluxConfig
from repoflux.logger import get_logger
from repoflux.screenshot import (
    BrowserInfo,
    CDPClient,
    ScreenshotEngine,
    ScreenshotError,
    _terminate_process_group,
    detect_browser,
    resolve_remote_cdp_ws_url,
)
from repoflux.security import SecurityError, ensure_private_dir, validate_redirect_target
from repoflux.utils import is_container, is_termux

log = get_logger("capture.browser")

_METRICS_JS = (
    "(() => {"
    "const de = document.documentElement || {}; const bd = document.body || {};"
    "return JSON.stringify({"
    "sw: Math.max(de.scrollWidth||0, bd.scrollWidth||0, window.innerWidth||0),"
    "sh: Math.max(de.scrollHeight||0, bd.scrollHeight||0, window.innerHeight||0),"
    "vw: window.innerWidth||de.clientWidth||0, vh: window.innerHeight||de.clientHeight||0,"
    "sx: Math.round(window.scrollX||0), sy: Math.round(window.scrollY||0),"
    "dpr: window.devicePixelRatio||1});})()"
)

_IMAGES_JS = (
    "(() => {"
    "const imgs = Array.from(document.querySelectorAll('img'));"
    "let l=0, b=0;"
    "for (const i of imgs) {"
    "  if (i.loading === 'lazy') { try { i.loading = 'eager'; } catch (e) {} }"
    "  if (i.complete) { if ((i.naturalWidth||0) > 0) l++; else b++; }"
    "}"
    "return JSON.stringify({t: imgs.length, l, b});})()"
)

_INSPECT_JS = (
    "(() => {"
    "const rm = document.querySelector('#readme, article.markdown-body');"
    "const hdr = document.querySelector('#repository-container-header, strong[itemprop=\"name\"]');"
    "const star = document.querySelector('#repo-stars-counter-star, a[href$=\"/stargazers\"]');"
    "const files = document.querySelector('[aria-labelledby=\"files\"], .react-directory-row, table.files');"
    "const body = document.body ? (document.body.innerText || '') : '';"
    "const hs = Array.from(document.querySelectorAll('h1,h2,h3')).slice(0,20)"
    "  .map(e => (e.innerText||'').trim().slice(0,80)).filter(Boolean);"
    "const imgs = Array.from(document.querySelectorAll('img'));"
    "let l=0, b=0;"
    "for (const i of imgs) { if (i.complete) { if ((i.naturalWidth||0)>0) l++; else b++; } }"
    "let rect = null;"
    "if (rm) { const r = rm.getBoundingClientRect();"
    "  if (r.height > 20 && r.width > 20) {"
    "    rect = {x: r.left+window.scrollX, y: r.top+window.scrollY, width: r.width, height: r.height};"
    "  }"
    "}"
    "const de = document.documentElement||{}; const bd = document.body||{};"
    "return JSON.stringify({href: location.href, title: document.title||'',"
    "  readyState: document.readyState||'',"
    "  hasReadme: Boolean(rm && (rm.innerText||'').trim().length > 10),"
    "  hasHeader: Boolean(hdr), hasStarCount: Boolean(star), hasFiles: Boolean(files),"
    "  bodyText: body.slice(0,6000), headings: hs,"
    "  scrollHeight: Math.max(de.scrollHeight||0, bd.scrollHeight||0),"
    "  totalImages: imgs.length, loadedImages: l, brokenImages: b, readmeRect: rect});})()"
)

_HIDE_STICKY_JS = (
    "(() => {"
    "let n = 0;"
    "for (const el of document.querySelectorAll('*')) {"
    "  const cs = getComputedStyle(el);"
    "  if ((cs.position==='fixed'||cs.position==='sticky') && el.offsetHeight>0 && el.offsetHeight<300) {"
    "    el.setAttribute('data-rf-prev-vis', el.style.visibility||'');"
    "    el.style.visibility = 'hidden'; n++;"
    "  }"
    "}"
    "return n;})()"
)

_RESTORE_STICKY_JS = (
    "(() => {"
    "const els = document.querySelectorAll('[data-rf-prev-vis]');"
    "for (const el of els) {"
    "  el.style.visibility = el.getAttribute('data-rf-prev-vis')||'';"
    "  el.removeAttribute('data-rf-prev-vis');"
    "}"
    "return els.length;})()"
)


@dataclass(frozen=True)
class PageMetrics:
    """Layout dimensions reported by the rendered page (CSS pixels)."""

    scroll_width: int
    scroll_height: int
    viewport_width: int
    viewport_height: int
    scroll_x: int
    scroll_y: int
    device_scale_factor: float = 1.0


@dataclass(frozen=True)
class PageInspection:
    """DOM snapshot used for content validation, fingerprinting, and section detection."""

    href: str
    title: str
    ready_state: str
    http_status: int | None
    has_readme: bool
    has_header: bool
    has_star_count: bool
    has_files: bool
    body_text: str
    headings: tuple[str, ...] = ()
    scroll_height: int = 0
    total_images: int = 0
    loaded_images: int = 0
    broken_images: int = 0
    readme_rect: dict[str, float] | None = None


class BrowserPageSession:
    """One isolated CDP page session bound to a single navigation/capture lifecycle."""

    def __init__(
        self,
        client: CDPClient,
        *,
        session_id: str | None,
        target_id: str | None,
        browser_context_id: str | None,
        css_width: int,
        css_height: int,
        device_scale_factor: int,
        theme: str,
        backend_label: str,
        allow_local_test_urls: bool = False,
        timeout: float = 60.0,
        sleep_fn: Any = time.sleep,
    ) -> None:
        self.client = client
        self.session_id = session_id
        self.target_id = target_id
        self.browser_context_id = browser_context_id
        self.css_width = int(css_width)
        self.css_height = int(css_height)
        self.device_scale_factor = int(device_scale_factor)
        self.pixel_width = self.css_width * self.device_scale_factor
        self.pixel_height = self.css_height * self.device_scale_factor
        self.theme = theme
        self.backend_label = backend_label
        self.allow_local_test_urls = allow_local_test_urls
        self.timeout = float(timeout)
        self.sleep = sleep_fn
        self._frame_id: str | None = None
        self._closed = False
        self._sticky_hidden = False
        self._zoom = 1.0

    def _call(
        self, method: str, params: dict[str, Any] | None = None, *, timeout: float | None = None
    ) -> dict[str, Any]:
        return self.client.call(
            method, params, session_id=self.session_id, timeout=timeout or self.timeout
        )

    def evaluate(
        self, expression: str, *, await_promise: bool = False, timeout: float = 15.0
    ) -> Any:
        res = self._call(
            "Runtime.evaluate",
            {
                "expression": expression,
                "awaitPromise": bool(await_promise),
                "returnByValue": True,
            },
            timeout=timeout,
        )
        if "exceptionDetails" in res:
            desc = (
                res["exceptionDetails"].get("exception", {}).get("description")
                or res["exceptionDetails"].get("text")
                or "JS exception"
            )
            raise ScreenshotError(f"Page evaluation failed: {desc}")
        return (res.get("result") or {}).get("value")

    def configure_environment(self, *, zoom: float = 1.0) -> None:
        self._call("Page.enable", timeout=15.0)
        self._call("Network.enable", timeout=15.0)
        self._call("Runtime.enable", timeout=15.0)
        self._call(
            "Network.setUserAgentOverride",
            {
                "userAgent": (
                    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                    f"(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36 RepoFlux/{get_version()}"
                )
            },
            timeout=10.0,
        )
        color_cookie = quote(json.dumps({"color_mode": self.theme}, separators=(",", ":")))
        with contextlib.suppress(ScreenshotError):
            self._call(
                "Network.setCookie",
                {
                    "name": "color_mode",
                    "value": color_cookie,
                    "domain": "github.com",
                    "path": "/",
                    "secure": True,
                },
                timeout=10.0,
            )
        self._call(
            "Emulation.setEmulatedMedia",
            {"features": [{"name": "prefers-color-scheme", "value": self.theme}]},
            timeout=10.0,
        )
        self._call(
            "Emulation.setDeviceMetricsOverride",
            {
                "width": self.css_width,
                "height": self.css_height,
                "deviceScaleFactor": self.device_scale_factor,
                "mobile": False,
                "screenWidth": self.css_width,
                "screenHeight": self.css_height,
            },
            timeout=10.0,
        )
        self._zoom = max(0.5, min(2.0, float(zoom)))

    def navigate(
        self,
        url: str,
        *,
        settle_seconds: float = 2.0,
        dismiss_cookies: bool = True,
        timeout: float | None = None,
    ) -> int | None:
        self.client.events.clear()
        self._sticky_hidden = False
        nav = self._call("Page.navigate", {"url": url}, timeout=timeout or self.timeout)
        if nav.get("errorText"):
            raise ScreenshotError(f"Navigation failed: {nav['errorText']}")
        self._frame_id = nav.get("frameId")
        self.client.wait_for_event(
            "Page.loadEventFired", session_id=self.session_id, timeout=timeout or self.timeout
        )
        if settle_seconds > 0:
            self.sleep(min(float(settle_seconds), 15.0))

        http_status: int | None = None
        for ev in list(self.client.events):
            if ev.get("method") == "Network.responseReceived":
                ep = ev.get("params") or {}
                if ep.get("type") == "Document" and (
                    self._frame_id is None or ep.get("frameId") == self._frame_id
                ):
                    resp = ep.get("response") or {}
                    resp_url = str(resp.get("url") or "")
                    if resp_url:
                        try:
                            validate_redirect_target(
                                resp_url, allow_local=self.allow_local_test_urls
                            )
                        except SecurityError as exc:
                            raise ScreenshotError(str(exc), retryable=False) from exc
                    http_status = int(resp.get("status", 0)) or None

        cookie_js = (
            "try{document.querySelectorAll("
            "'[data-testid=\"cookie-consent-banner\"],.js-cookie-consent-banner,#wcpConsentBannerCtrl'"
            ").forEach(e=>{e.style.display='none';});}catch(e){}"
            if dismiss_cookies
            else ""
        )
        zoom_js = (
            f"try{{document.documentElement.style.zoom='{self._zoom:.2f}';}}catch(e){{}}"
            if abs(self._zoom - 1.0) >= 0.01
            else ""
        )
        prep_js = (
            "(async()=>{"
            "try{if(document.fonts&&document.fonts.ready){"
            "await Promise.race([document.fonts.ready,new Promise(r=>setTimeout(r,2500))]);}}catch(e){}"
            f"{cookie_js}{zoom_js}return location.href;}})()"
        )
        try:
            final_href = self.evaluate(prep_js, await_promise=True, timeout=8.0)
            if isinstance(final_href, str) and final_href:
                validate_redirect_target(final_href, allow_local=self.allow_local_test_urls)
        except SecurityError as exc:
            raise ScreenshotError(str(exc), retryable=False) from exc
        except ScreenshotError:
            pass
        return http_status

    def get_metrics(self) -> PageMetrics:
        raw = self.evaluate(_METRICS_JS, timeout=10.0)
        data = json.loads(raw) if isinstance(raw, str) else {}
        return PageMetrics(
            scroll_width=int(data.get("sw", self.css_width)),
            scroll_height=int(data.get("sh", self.css_height)),
            viewport_width=int(data.get("vw", self.css_width)) or self.css_width,
            viewport_height=int(data.get("vh", self.css_height)) or self.css_height,
            scroll_x=int(data.get("sx", 0)),
            scroll_y=int(data.get("sy", 0)),
            device_scale_factor=float(data.get("dpr", self.device_scale_factor)),
        )

    def scroll_to(self, y_css: int) -> int:
        target = max(0, int(y_css))
        val = self.evaluate(
            f"(()=>{{window.scrollTo({{top:{target},left:0,behavior:'instant'}});"
            "return Math.round(window.scrollY||document.documentElement.scrollTop||0);})()",
            timeout=10.0,
        )
        return int(val or 0)

    def trigger_and_check_images(self) -> tuple[int, int, int]:
        raw = self.evaluate(_IMAGES_JS, timeout=10.0)
        data = json.loads(raw) if isinstance(raw, str) else {}
        return int(data.get("t", 0)), int(data.get("l", 0)), int(data.get("b", 0))

    def set_sticky_elements_hidden(self, hidden: bool) -> None:
        if hidden == self._sticky_hidden:
            return
        with contextlib.suppress(ScreenshotError):
            self.evaluate(_HIDE_STICKY_JS if hidden else _RESTORE_STICKY_JS, timeout=10.0)
            self._sticky_hidden = hidden

    def inspect_page(self, *, http_status: int | None = None) -> PageInspection:
        raw = self.evaluate(_INSPECT_JS, timeout=15.0)
        data = json.loads(raw) if isinstance(raw, str) else {}
        return PageInspection(
            href=str(data.get("href", "")),
            title=str(data.get("title", "")),
            ready_state=str(data.get("readyState", "")),
            http_status=http_status,
            has_readme=bool(data.get("hasReadme")),
            has_header=bool(data.get("hasHeader")),
            has_star_count=bool(data.get("hasStarCount")),
            has_files=bool(data.get("hasFiles")),
            body_text=str(data.get("bodyText", "")),
            headings=tuple(str(h) for h in (data.get("headings") or [])),
            scroll_height=int(data.get("scrollHeight", 0)),
            total_images=int(data.get("totalImages", 0)),
            loaded_images=int(data.get("loadedImages", 0)),
            broken_images=int(data.get("brokenImages", 0)),
            readme_rect=data.get("readmeRect")
            if isinstance(data.get("readmeRect"), dict)
            else None,
        )

    def capture_png(
        self,
        *,
        clip: dict[str, float] | None = None,
        capture_beyond_viewport: bool = False,
        timeout: float | None = None,
    ) -> bytes:
        box = clip or {
            "x": 0.0,
            "y": 0.0,
            "width": float(self.css_width),
            "height": float(self.css_height),
            "scale": 1.0,
        }
        params: dict[str, Any] = {
            "format": "png",
            "fromSurface": True,
            "clip": {
                "x": float(box["x"]),
                "y": float(box["y"]),
                "width": float(box["width"]),
                "height": float(box["height"]),
                "scale": float(box.get("scale", 1.0)),
            },
        }
        if capture_beyond_viewport:
            params["captureBeyondViewport"] = True
        res = self._call(
            "Page.captureScreenshot", params, timeout=timeout or max(self.timeout, 90.0)
        )
        b64 = res.get("data")
        if not b64:
            raise ScreenshotError("CDP returned empty PNG payload.")
        return base64.b64decode(b64)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self.target_id:
            with contextlib.suppress(Exception):
                self.client.call("Target.closeTarget", {"targetId": self.target_id}, timeout=3.0)
        if self.browser_context_id:
            with contextlib.suppress(Exception):
                self.client.call(
                    "Target.disposeBrowserContext",
                    {"browserContextId": self.browser_context_id},
                    timeout=3.0,
                )
        with contextlib.suppress(Exception):
            self.client.close()


class BrowserController:
    """Manages local pooled or remote Chromium CDP connections for FluxCapture V3."""

    def __init__(
        self,
        config: RepoFluxConfig,
        *,
        sleep_fn: Any = time.sleep,
        allow_local_test_urls: bool = False,
    ) -> None:
        self.config = config
        self._sleep = sleep_fn
        self.allow_local_test_urls = allow_local_test_urls
        conc = max(
            1,
            int(
                config.performance.get("browser_concurrency")
                or config.screenshot.get("concurrency", 1)
            ),
        )
        self._semaphore = threading.Semaphore(conc)
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._ws_url: str | None = None
        self._exec: str | None = None
        self._pool_dir: Path | None = None
        self._uses = 0

    def viewport_dimensions(self) -> tuple[int, int, int, int, int]:
        shot = self.config.screenshot
        width = int(shot.get("width", 1080))
        height = int(shot.get("height", 1920))
        dsf = max(1, int(shot.get("device_scale_factor", 2)))
        if width % dsf != 0 or height % dsf != 0:
            dsf = 1
        return width, height, width // dsf, height // dsf, dsf

    def _should_use_no_sandbox(self) -> bool:
        setting = str(self.config.screenshot.get("no_sandbox", "auto")).lower()
        if setting == "true":
            return True
        if setting == "false":
            return False
        return is_termux() or is_container() or (hasattr(os, "geteuid") and os.geteuid() == 0)

    def reset_browser(self) -> None:
        with self._lock:
            _terminate_process_group(self._proc)
            self._proc = None
            self._ws_url = None
            self._exec = None
            self._uses = 0
            if self._pool_dir is not None:
                shutil.rmtree(self._pool_dir, ignore_errors=True)
                self._pool_dir = None

    def close(self) -> None:
        self.reset_browser()

    def _acquire_local_ws(self, executable: str, timeout: float) -> str:
        max_uses = max(1, int(self.config.screenshot.get("max_captures_per_browser", 15)))
        reuse = bool(self.config.screenshot.get("reuse_browser", True))
        with self._lock:
            if (
                reuse
                and self._proc is not None
                and self._proc.poll() is None
                and self._ws_url is not None
                and self._exec == executable
                and self._uses < max_uses
            ):
                self._uses += 1
                return self._ws_url
            _terminate_process_group(self._proc)
            if self._pool_dir is not None:
                shutil.rmtree(self._pool_dir, ignore_errors=True)
            ensure_private_dir(self.config.paths.tmp_dir, mode=0o700)
            pool_dir = Path(
                tempfile.mkdtemp(prefix="repoflux-v3-", dir=str(self.config.paths.tmp_dir))
            )
            profile_dir = pool_dir / "profile"
            ensure_private_dir(profile_dir, mode=0o700)
            w, h, *_ = self.viewport_dimensions()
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
                f"--window-size={w},{h}",
            ]
            if self._should_use_no_sandbox():
                flags.append("--no-sandbox")
            flags.append("about:blank")
            proc = subprocess.Popen(
                flags, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, start_new_session=True
            )
            try:
                ws_url = ScreenshotEngine._read_devtools_url(proc, timeout=min(25.0, timeout))
            except Exception:
                _terminate_process_group(proc)
                shutil.rmtree(pool_dir, ignore_errors=True)
                raise
            self._proc = proc
            self._ws_url = ws_url
            self._exec = executable
            self._pool_dir = pool_dir
            self._uses = 1
            return ws_url

    @contextlib.contextmanager
    def open_session(
        self, *, theme: str | None = None, zoom: float | None = None, timeout: float | None = None
    ) -> Any:
        eff_timeout = float(timeout or self.config.screenshot.get("timeout_seconds", 60))
        eff_theme = str(theme or self.config.screenshot.get("theme", "dark")).lower()
        eff_zoom = float(zoom if zoom is not None else self.config.screenshot.get("page_zoom", 1.0))
        _w, _h, css_w, css_h, dsf = self.viewport_dimensions()
        backend = str(self.config.screenshot.get("backend", "auto")).lower()
        remote_url = self.config.screenshot.get("remote_url")
        reuse_after = bool(self.config.screenshot.get("reuse_browser", True))

        with self._semaphore:
            session: BrowserPageSession | None = None
            is_remote = False
            try:
                if backend == "remote" or (
                    backend == "auto"
                    and remote_url
                    and not detect_browser(self.config.screenshot.get("browser_executable")).found
                ):
                    if not remote_url:
                        raise ScreenshotError("No remote Chromium URL configured.", retryable=False)
                    ws_url = resolve_remote_cdp_ws_url(
                        str(remote_url), timeout=min(15.0, eff_timeout)
                    )
                    label = "remote-cdp"
                    is_remote = True
                else:
                    info = detect_browser(self.config.screenshot.get("browser_executable"))
                    if not info.found or not info.executable:
                        raise ScreenshotError(
                            "No compatible Chromium browser found. Install Chromium "
                            "(Termux: `pkg install x11-repo && pkg install chromium`; "
                            "Kali/Debian: `sudo apt install chromium`) or configure screenshot.remote_url.",
                            retryable=False,
                        )
                    if not info.compatible:
                        detail = "; ".join(info.warnings) or "incompatible executable"
                        raise ScreenshotError(
                            f"Browser {info.executable} is incompatible: {detail}", retryable=False
                        )
                    ws_url = self._acquire_local_ws(info.executable, eff_timeout)
                    label = "cdp-v3"

                client = CDPClient(ws_url, timeout=min(20.0, eff_timeout))
                ctx_res = client.call(
                    "Target.createBrowserContext", {"disposeOnDetach": True}, timeout=15.0
                )
                browser_ctx_id = ctx_res.get("browserContextId")
                create_params: dict[str, Any] = {"url": "about:blank"}
                if browser_ctx_id:
                    create_params["browserContextId"] = browser_ctx_id
                target_id = client.call("Target.createTarget", create_params, timeout=15.0).get(
                    "targetId"
                )
                if not target_id:
                    client.close()
                    raise ScreenshotError("CDP failed to create isolated target.")
                session_id = client.call(
                    "Target.attachToTarget",
                    {"targetId": target_id, "flatten": True},
                    timeout=15.0,
                ).get("sessionId")
                session = BrowserPageSession(
                    client,
                    session_id=session_id,
                    target_id=target_id,
                    browser_context_id=browser_ctx_id,
                    css_width=css_w,
                    css_height=css_h,
                    device_scale_factor=dsf,
                    theme=eff_theme,
                    backend_label=label,
                    allow_local_test_urls=self.allow_local_test_urls,
                    timeout=eff_timeout,
                    sleep_fn=self._sleep,
                )
                session.configure_environment(zoom=eff_zoom)
                yield session
            except Exception:
                if not is_remote:
                    self.reset_browser()
                raise
            finally:
                if session is not None:
                    session.close()
                if not is_remote and not reuse_after:
                    self.reset_browser()


def diagnose_browser(config: RepoFluxConfig, *, probe_remote: bool = False) -> dict[str, Any]:
    """Return structured diagnostics for ``repoflux doctor --browser``."""
    info: BrowserInfo = detect_browser(config.screenshot.get("browser_executable"))
    remote_url = config.screenshot.get("remote_url")
    remote_status = "not_configured"
    remote_detail: str | None = None
    if remote_url:
        parsed = urlparse(str(remote_url))
        remote_status = "configured"
        remote_detail = f"{parsed.scheme}://{parsed.hostname}:{parsed.port or ''}"
        if probe_remote:
            try:
                remote_detail = resolve_remote_cdp_ws_url(str(remote_url), timeout=8.0)
                remote_status = "reachable"
            except ScreenshotError as exc:
                remote_status = "unreachable"
                remote_detail = str(exc)

    hints: list[str] = []
    if not info.found and not remote_url:
        if is_termux():
            hints.append(
                "Install Chromium in Termux: pkg install x11-repo -y && pkg install chromium -y"
            )
            hints.append(
                "On Android 12+, disable child process restrictions if Chromium is killed."
            )
        else:
            hints.append("Install Chromium: sudo apt-get install -y chromium")
    if not has_pillow():
        hints.append(
            "Optional faster PNG processing: pkg install python-pillow -y"
            if is_termux()
            else "Optional faster PNG processing: pip install 'repoflux[image]'"
        )

    return {
        "backend_configured": str(config.screenshot.get("backend", "auto")),
        "capture_mode": str(config.screenshot.get("capture_mode", "combined")),
        "local_found": info.found,
        "local_executable": info.executable,
        "local_version": info.version,
        "local_compatible": info.compatible,
        "warnings": list(info.warnings),
        "remote_status": remote_status,
        "remote_detail": remote_detail,
        "pillow_installed": has_pillow(),
        "is_termux": is_termux(),
        "hints": hints,
        "ready": bool(
            (info.found and info.compatible) or remote_status in {"configured", "reachable"}
        ),
    }
