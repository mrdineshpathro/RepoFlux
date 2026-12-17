"""Lifecycle controller for the RepoFlux web dashboard server (``repoflux web``)."""

from __future__ import annotations

import contextlib
import os
import shutil
import signal
import subprocess
import sys
import time
import webbrowser
from pathlib import Path
from typing import Any

from repoflux.config import ConfigManager, RepoFluxConfig
from repoflux.database import Database
from repoflux.security import is_loopback_host, write_private_file
from repoflux.utils import is_pid_running, is_termux
from repoflux.web import is_web_available


class WebServiceError(RuntimeError):
    """Raised when starting, stopping, or checking the web server fails."""


class WebServiceManager:
    """Manage the local Uvicorn process without spawning a duplicate scheduler."""

    def __init__(self, config: RepoFluxConfig, config_manager: ConfigManager, db: Database) -> None:
        self.config = config
        self.config_manager = config_manager
        self.db = db

    def _read_pid(self) -> int | None:
        try:
            raw = self.config.paths.web_pid_file.read_text(encoding="ascii").strip()
            return int(raw) if raw.isdigit() else None
        except OSError:
            return None

    def get_running_pid(self) -> int | None:
        pid = self._read_pid()
        return pid if pid and is_pid_running(pid) else None

    def effective_bind(
        self, *, host: str | None = None, port: int | None = None
    ) -> tuple[str, int]:
        eff_host = str(
            host if host is not None else self.config.web.get("host", "127.0.0.1")
        ).strip()
        eff_port = int(port if port is not None else self.config.web.get("port", 8080))
        return eff_host or "127.0.0.1", eff_port

    def validate_bind_security(self, host: str, port: int) -> None:
        if port < 1 or port > 65535:
            raise WebServiceError(f"Invalid port {port}. Must be 1–65535.")
        if not is_loopback_host(host):
            if not bool(self.config.web.get("allow_remote_access", False)):
                raise WebServiceError(
                    f"Refusing to bind non-loopback host '{host}' while web.allow_remote_access is false. "
                    "Enable it explicitly via `repoflux config set web.allow_remote_access true` and "
                    "configure an administrator password first."
                )
            if not bool(self.config.web.get("authentication_required", True)):
                raise WebServiceError("Authentication must be required for non-loopback binding.")
            if not self.db.has_any_web_user():
                raise WebServiceError(
                    "Refusing non-loopback binding before an administrator password is set. "
                    "Run `repoflux web password-reset` first."
                )

    def dashboard_url(self, *, host: str | None = None, port: int | None = None) -> str:
        eff_host, eff_port = self.effective_bind(host=host, port=port)
        display_host = "127.0.0.1" if eff_host in {"0.0.0.0", "::"} else eff_host  # noqa: S104  # nosec B104
        return f"http://{display_host}:{eff_port}"

    def status(self) -> dict[str, Any]:
        pid = self.get_running_pid()
        host, port = self.effective_bind()
        return {
            "enabled": bool(self.config.web.get("enabled", True)),
            "installed": is_web_available(),
            "running": pid is not None,
            "pid": pid,
            "host": host,
            "port": port,
            "url": self.dashboard_url(host=host, port=port),
            "allow_remote_access": bool(self.config.web.get("allow_remote_access", False)),
            "admin_configured": self.db.has_any_web_user(),
            "log_file": str(self.log_file),
        }

    @property
    def log_file(self) -> Path:
        return self.config.paths.logs_dir / "web.log"

    def start_background(self, *, host: str | None = None, port: int | None = None) -> int:
        if not bool(self.config.web.get("enabled", True)):
            raise WebServiceError(
                "Web dashboard is disabled in configuration. Run `repoflux web enable` first."
            )
        if not is_web_available():
            raise WebServiceError(
                "Web dashboard dependencies are not installed. Run: pip install 'repoflux[web]'"
            )
        existing = self.get_running_pid()
        if existing is not None:
            raise WebServiceError(f"RepoFlux web dashboard is already running (PID {existing}).")
        eff_host, eff_port = self.effective_bind(host=host, port=port)
        self.validate_bind_security(eff_host, eff_port)
        self.config.paths.ensure_dirs()
        cmd = [
            sys.executable,
            "-m",
            "repoflux",
            "--home",
            str(self.config.paths.home),
            "--quiet",
            "web",
            "start",
            "--foreground",
            "--host",
            eff_host,
            "--port",
            str(eff_port),
        ]
        env = dict(os.environ)
        env["REPOFLUX_HOME"] = str(self.config.paths.home)
        env["PYTHONUNBUFFERED"] = "1"
        with self.log_file.open("ab") as fh:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=fh,
                stderr=fh,
                env=env,
                start_new_session=True,
                close_fds=True,
            )
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise WebServiceError(
                    f"Web server exited immediately (code {proc.returncode}). Check {self.log_file}."
                )
            if self.config.paths.web_pid_file.is_file():
                break
            time.sleep(0.1)
        return proc.pid

    def run_foreground(self, *, host: str | None = None, port: int | None = None) -> int:
        if not bool(self.config.web.get("enabled", True)):
            raise WebServiceError(
                "Web dashboard is disabled in configuration. Run `repoflux web enable` first."
            )
        if not is_web_available():
            raise WebServiceError(
                "Web dashboard dependencies are not installed. Run: pip install 'repoflux[web]'"
            )
        eff_host, eff_port = self.effective_bind(host=host, port=port)
        self.validate_bind_security(eff_host, eff_port)
        self.config.paths.ensure_dirs()
        write_private_file(self.config.paths.web_pid_file, f"{os.getpid()}\n", mode=0o600)
        import uvicorn

        from repoflux.web.app import create_app

        app = create_app(home=self.config.paths.home)
        try:
            uvicorn.run(
                app,
                host=eff_host,
                port=eff_port,
                log_level="warning",
                access_log=False,
                proxy_headers=False,
                server_header=False,
                date_header=True,
                limit_concurrency=64,
            )
            return 0
        finally:
            with contextlib.suppress(OSError):
                self.config.paths.web_pid_file.unlink()

    def stop(self, *, timeout: float = 8.0) -> bool:
        pid = self.get_running_pid()
        if pid is None:
            with contextlib.suppress(OSError):
                self.config.paths.web_pid_file.unlink()
            return False
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGTERM)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not is_pid_running(pid):
                break
            time.sleep(0.15)
        if is_pid_running(pid):
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL)
        with contextlib.suppress(OSError):
            self.config.paths.web_pid_file.unlink()
        return True

    def open_browser(self) -> tuple[bool, str]:
        url = self.dashboard_url()
        if is_termux():
            opener = shutil.which("termux-open-url")
            if opener:
                try:
                    proc = subprocess.run([opener, url], timeout=5, check=False)
                    if proc.returncode == 0:
                        return True, url
                except OSError:
                    pass
        try:
            opened = webbrowser.open(url)
            return bool(opened), url
        except Exception:
            return False, url

    def doctor(self) -> list[dict[str, Any]]:
        st = self.status()
        host, port = st["host"], st["port"]
        checks: list[dict[str, Any]] = [
            {
                "name": "web_dependencies",
                "status": "ok" if st["installed"] else "error",
                "detail": "FastAPI/Uvicorn/Pydantic/Jinja2 available"
                if st["installed"]
                else "Install with: pip install 'repoflux[web]'",
            },
            {
                "name": "web_enabled",
                "status": "ok" if st["enabled"] else "warning",
                "detail": f"web.enabled={st['enabled']}",
            },
            {
                "name": "bind_security",
                "status": "ok"
                if (
                    is_loopback_host(host) or (st["allow_remote_access"] and st["admin_configured"])
                )
                else "warning",
                "detail": f"Configured bind {host}:{port} (allow_remote_access={st['allow_remote_access']})",
            },
            {
                "name": "admin_account",
                "status": "ok" if st["admin_configured"] else "warning",
                "detail": "Administrator password configured"
                if st["admin_configured"]
                else "Not yet configured; complete setup on first visit or run `repoflux web password-reset`",
            },
            {
                "name": "server_process",
                "status": "ok" if st["running"] else "info",
                "detail": f"Running (PID {st['pid']}) at {st['url']}"
                if st["running"]
                else f"Stopped (would serve {st['url']})",
            },
            {
                "name": "static_assets",
                "status": "ok"
                if (Path(__file__).resolve().parent / "static" / "js" / "app.js").is_file()
                else "error",
                "detail": "Bundled frontend assets present"
                if (Path(__file__).resolve().parent / "static" / "js" / "app.js").is_file()
                else "Missing static/js/app.js",
            },
        ]
        return checks
