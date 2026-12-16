"""Background service supervisor, single-instance locking, wake-lock, and boot integration."""

from __future__ import annotations

import contextlib
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

from repoflux.config import ConfigManager, RepoFluxConfig
from repoflux.database import Database
from repoflux.logger import get_logger
from repoflux.scheduler import Scheduler
from repoflux.security import ensure_private_dir, write_private_file
from repoflux.utils import (
    FileLock,
    LockAcquisitionError,
    is_pid_running,
    is_termux,
    parse_iso,
    utc_now,
)

log = get_logger("service")


class ServiceError(RuntimeError):
    """Raised when starting, stopping, or configuring the background service fails."""


_WAKE_LOCK_HELD = False


def acquire_termux_wake_lock() -> bool:
    """Acquire Android Termux wake-lock if available (no-op if already held in this process)."""
    global _WAKE_LOCK_HELD
    if _WAKE_LOCK_HELD:
        return True
    cmd = shutil.which("termux-wake-lock")
    if not cmd or not is_termux():
        return False
    try:
        proc = subprocess.run([cmd], capture_output=True, timeout=5, check=False)
        if proc.returncode == 0:
            _WAKE_LOCK_HELD = True
            return True
        return False
    except OSError:
        return False


def release_termux_wake_lock() -> bool:
    """Release Android Termux wake-lock if currently held."""
    global _WAKE_LOCK_HELD
    cmd = shutil.which("termux-wake-unlock")
    if not cmd or not is_termux():
        _WAKE_LOCK_HELD = False
        return False
    try:
        proc = subprocess.run([cmd], capture_output=True, timeout=5, check=False)
        _WAKE_LOCK_HELD = False
        return proc.returncode == 0
    except OSError:
        return False


class ServiceManager:
    """Controls background lifecycle, crash-restarting supervisor, and boot scripts."""

    def __init__(self, config: RepoFluxConfig, config_manager: ConfigManager, db: Database) -> None:
        self.config = config
        self.config_manager = config_manager
        self.db = db

    def _read_pid(self, pid_file: Path) -> int | None:
        try:
            raw = pid_file.read_text(encoding="ascii").strip()
            return int(raw) if raw.isdigit() else None
        except OSError:
            return None

    def get_running_pid(self) -> int | None:
        for pf in (self.config.paths.supervisor_pid_file, self.config.paths.pid_file):
            pid = self._read_pid(pf)
            if pid and is_pid_running(pid):
                return pid
        return None

    def status(self) -> dict[str, Any]:
        sup_pid = self._read_pid(self.config.paths.supervisor_pid_file)
        wrk_pid = self._read_pid(self.config.paths.pid_file)
        sup_alive = bool(sup_pid and is_pid_running(sup_pid))
        wrk_alive = bool(wrk_pid and is_pid_running(wrk_pid))
        running = sup_alive or wrk_alive
        started_dt = parse_iso(self.db.get_state("service_started_at")) if running else None
        uptime = max(0.0, (utc_now() - started_dt).total_seconds()) if started_dt else None
        return {
            "running": running,
            "pid": wrk_pid if wrk_alive else (sup_pid if sup_alive else None),
            "supervisor_pid": sup_pid if sup_alive else None,
            "worker_pid": wrk_pid if wrk_alive else None,
            "paused": self.db.get_state("paused", "false") == "true",
            "uptime_seconds": uptime,
            "last_scan_at": self.db.get_state("last_scan_at"),
            "next_scan_at": self.db.get_state("next_scan_at"),
            "boot_enabled": self.is_boot_enabled(),
        }

    def start_background(self, *, skip_initial_scan: bool = False) -> int:
        """Spawn the detached supervised background service."""
        existing = self.get_running_pid()
        if existing is not None:
            raise ServiceError(f"RepoFlux service is already running (PID {existing}).")
        self.config.paths.ensure_dirs()
        service_log = self.config.paths.logs_dir / "service.log"
        cmd = [
            sys.executable,
            "-m",
            "repoflux",
            "--home",
            str(self.config.paths.home),
            "--quiet",
            "_supervise",
        ]
        if skip_initial_scan:
            cmd.append("--skip-initial-scan")

        env = dict(os.environ)
        env["REPOFLUX_HOME"] = str(self.config.paths.home)
        env["PYTHONUNBUFFERED"] = "1"
        current_site = self.config.paths.releases_dir / "current" / "site"
        if current_site.is_dir():
            existing_pp = env.get("PYTHONPATH", "")
            env["PYTHONPATH"] = (
                f"{current_site}{os.pathsep}{existing_pp}" if existing_pp else str(current_site)
            )

        with service_log.open("ab") as log_fh:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=log_fh,
                stderr=log_fh,
                env=env,
                start_new_session=True,
                close_fds=True,
            )

        # Wait briefly to verify supervisor starts cleanly without immediate crash.
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise ServiceError(
                    f"RepoFlux service exited immediately (code {proc.returncode}). Check {service_log}."
                )
            if self.config.paths.supervisor_pid_file.is_file():
                break
            time.sleep(0.1)
        return proc.pid

    def run_supervisor(self, *, skip_initial_scan: bool = False) -> int:
        """Supervise the worker process with automatic crash restarts and backoff."""
        self.config.paths.ensure_dirs()
        sup_lock = FileLock(self.config.paths.run_dir / "supervisor.lock", timeout=0.0)
        try:
            sup_lock.acquire()
        except LockAcquisitionError:
            log.error("Another RepoFlux supervisor is already running.")
            return 1

        write_private_file(self.config.paths.supervisor_pid_file, f"{os.getpid()}\n", mode=0o600)
        stop_flag = threading.Event()
        child_ref: list[subprocess.Popen[bytes] | None] = [None]

        def handle_signal(signum: int, _frame: Any) -> None:
            log.info("Supervisor received signal %d; shutting down gracefully.", signum)
            stop_flag.set()
            child = child_ref[0]
            if child is not None and child.poll() is None:
                with contextlib.suppress(OSError):
                    child.terminate()

        signal.signal(signal.SIGTERM, handle_signal)
        signal.signal(signal.SIGINT, handle_signal)

        restart_times: deque[float] = deque()
        max_rapid = int(self.config.service.get("max_rapid_restarts", 5))
        window = float(self.config.service.get("rapid_restart_window_seconds", 300))
        base_backoff = float(self.config.service.get("restart_backoff_base_seconds", 5))
        auto_restart = bool(self.config.service.get("automatic_restart", True))
        consecutive_failures = 0
        first_launch = True

        try:
            while not stop_flag.is_set():
                cmd = [
                    sys.executable,
                    "-m",
                    "repoflux",
                    "--home",
                    str(self.config.paths.home),
                    "--quiet",
                    "start",
                    "--foreground",
                ]
                if skip_initial_scan or not first_launch:
                    cmd.append("--skip-initial-scan")
                first_launch = False

                child = subprocess.Popen(cmd, env=dict(os.environ))
                child_ref[0] = child
                write_private_file(self.config.paths.pid_file, f"{child.pid}\n", mode=0o600)
                rc = child.wait()
                child_ref[0] = None

                if stop_flag.is_set() or rc == 0:
                    return 0

                if not auto_restart:
                    log.error("Worker exited with code %d and automatic_restart is disabled.", rc)
                    return rc

                now_m = time.monotonic()
                restart_times.append(now_m)
                while restart_times and (now_m - restart_times[0]) > window:
                    restart_times.popleft()
                consecutive_failures += 1
                if len(restart_times) > max_rapid:
                    log.error(
                        "Worker crashed %d times within %.0fs; stopping supervisor to prevent crash loop.",
                        len(restart_times),
                        window,
                    )
                    return 1
                delay = min(300.0, base_backoff * (2 ** (consecutive_failures - 1)))
                log.warning("Worker exited with code %d; restarting in %.1fs.", rc, delay)
                if hasattr(self.db, "record_health_event"):
                    self.db.record_health_event(
                        component="ServiceSupervisor",
                        severity="warning",
                        message=f"Worker exited with code {rc}; restarting in {delay:.1f}s.",
                        recovery_action="supervisor_restart",
                        recovery_succeeded=True,
                    )
                stop_flag.wait(timeout=delay)
            return 0
        finally:
            child = child_ref[0]
            if child is not None and child.poll() is None:
                try:
                    child.terminate()
                    child.wait(timeout=15)
                except Exception:
                    with contextlib.suppress(OSError):
                        child.kill()
            self.config.paths.supervisor_pid_file.unlink(missing_ok=True)
            self.config.paths.pid_file.unlink(missing_ok=True)
            sup_lock.release()

    def run_foreground(self, *, skip_initial_scan: bool = False) -> int:
        """Run the RepoFlux scheduler in the current process with exclusive lock and wake-lock."""
        self.config.paths.ensure_dirs()
        lock = FileLock(self.config.paths.lock_file, timeout=0.0)
        try:
            lock.acquire()
        except LockAcquisitionError:
            log.error("Another RepoFlux worker instance holds %s.", self.config.paths.lock_file)
            return 1

        write_private_file(self.config.paths.pid_file, f"{os.getpid()}\n", mode=0o600)
        wake_acquired = False
        if self.config.service.get("wake_lock", True):
            wake_acquired = acquire_termux_wake_lock()
            if wake_acquired:
                log.info("Acquired Termux wake-lock.")

        stop_event = threading.Event()
        scheduler = Scheduler(self.config, self.config_manager, self.db)

        def on_stop(signum: int, _frame: Any) -> None:
            log.info("Received signal %d; stopping RepoFlux worker.", signum)
            stop_event.set()
            scheduler.wake_event.set()

        def on_reload(_signum: int, _frame: Any) -> None:
            log.info("Received SIGHUP; reloading configuration.")
            try:
                scheduler.reload_config()
            except Exception as exc:
                log.error("Failed reloading configuration: %s", exc)

        signal.signal(signal.SIGTERM, on_stop)
        signal.signal(signal.SIGINT, on_stop)
        if hasattr(signal, "SIGHUP"):
            signal.signal(signal.SIGHUP, on_reload)

        try:
            scheduler.run_forever(
                stop_event,
                skip_initial_scan=skip_initial_scan,
                service_status_provider=self.status,
            )
            return 0
        finally:
            if wake_acquired:
                release_termux_wake_lock()
                log.info("Released Termux wake-lock.")
            self.config.paths.pid_file.unlink(missing_ok=True)
            lock.release()

    def stop(self, *, timeout: float = 20.0) -> bool:
        """Gracefully stop supervisor and worker processes. Returns True if a process was stopped."""
        pids: list[int] = []
        for pf in (self.config.paths.supervisor_pid_file, self.config.paths.pid_file):
            pid = self._read_pid(pf)
            if pid and is_pid_running(pid) and pid not in pids:
                pids.append(pid)

        if not pids:
            self.config.paths.supervisor_pid_file.unlink(missing_ok=True)
            self.config.paths.pid_file.unlink(missing_ok=True)
            return False

        for pid in pids:
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGTERM)

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for pid in pids:
                with contextlib.suppress(ChildProcessError, OSError):
                    os.waitpid(pid, os.WNOHANG)
            if not any(is_pid_running(pid) for pid in pids):
                break
            time.sleep(0.15)

        for pid in pids:
            if is_pid_running(pid):
                with contextlib.suppress(OSError):
                    os.kill(pid, signal.SIGKILL)

        self.config.paths.supervisor_pid_file.unlink(missing_ok=True)
        self.config.paths.pid_file.unlink(missing_ok=True)
        self.db.delete_state("service_started_at")
        return True

    def restart(self, *, skip_initial_scan: bool = False) -> int:
        self.stop()
        return self.start_background(skip_initial_scan=skip_initial_scan)

    # ------------------------------------------------------------------
    # Boot integration (Termux:Boot & optional Linux user systemd)
    # ------------------------------------------------------------------

    @staticmethod
    def termux_boot_script_path() -> Path:
        return Path.home() / ".termux" / "boot" / "repoflux"

    @staticmethod
    def systemd_unit_path() -> Path:
        return Path.home() / ".config" / "systemd" / "user" / "repoflux.service"

    def is_boot_enabled(self) -> bool:
        if is_termux():
            return self.termux_boot_script_path().is_file()
        return self.systemd_unit_path().is_file() or self.termux_boot_script_path().is_file()

    def enable_boot(self, *, use_systemd: bool = False, force_termux: bool = False) -> Path:
        """Install Termux:Boot startup script (or optional user systemd service on Linux)."""
        if use_systemd:
            unit = self.systemd_unit_path()
            ensure_private_dir(unit.parent, mode=0o700)
            content = (
                "[Unit]\n"
                "Description=RepoFlux Automated GitHub Repository Discovery Engine\n"
                "After=network-online.target\n\n"
                "[Service]\n"
                "Type=simple\n"
                f"Environment=REPOFLUX_HOME={self.config.paths.home}\n"
                f"ExecStart={sys.executable} -m repoflux --home {self.config.paths.home} --quiet start --foreground\n"
                "Restart=on-failure\n"
                "RestartSec=15\n\n"
                "[Install]\n"
                "WantedBy=default.target\n"
            )
            write_private_file(unit, content, mode=0o600)
            systemctl = shutil.which("systemctl")
            if systemctl:
                subprocess.run(
                    [systemctl, "--user", "daemon-reload"], capture_output=True, check=False
                )
                subprocess.run(
                    [systemctl, "--user", "enable", "repoflux.service"],
                    capture_output=True,
                    check=False,
                )
            return unit

        if not is_termux() and not force_termux:
            raise ServiceError(
                "Termux:Boot is only for Android Termux. On Kali/Linux, pass `--systemd` to install a user systemd service (or `--force-termux` to write ~/.termux/boot/repoflux)."
            )

        boot_path = self.termux_boot_script_path()
        ensure_private_dir(boot_path.parent, mode=0o700)
        wake_block = (
            "if command -v termux-wake-lock >/dev/null 2>&1; then\n    termux-wake-lock\nfi\n"
            if self.config.service.get("wake_lock", True)
            else ""
        )
        prefix = os.environ.get("PREFIX", "/data/data/com.termux/files/usr")
        script = (
            "#!/data/data/com.termux/files/usr/bin/sh\n"
            "# RepoFlux automatic startup script for Termux:Boot\n"
            "set -u\n\n"
            f'export PREFIX="${{PREFIX:-{prefix}}}"\n'
            'export PATH="$PREFIX/bin:$HOME/.local/bin:$PATH"\n'
            f'export REPOFLUX_HOME="{self.config.paths.home}"\n'
            'LOG_DIR="$REPOFLUX_HOME/logs"\n'
            'LOG_FILE="$LOG_DIR/boot.log"\n'
            'mkdir -p "$LOG_DIR"\n'
            'chmod 700 "$LOG_DIR" 2>/dev/null || true\n\n'
            f"{wake_block}\n"
            "# Allow Android networking to settle briefly after boot.\n"
            "sleep 10\n\n"
            'PID_FILE="$REPOFLUX_HOME/run/supervisor.pid"\n'
            'if [ -f "$PID_FILE" ]; then\n'
            '    OLD_PID="$(cat "$PID_FILE" 2>/dev/null || true)"\n'
            '    if [ -n "$OLD_PID" ] && kill -0 "$OLD_PID" 2>/dev/null; then\n'
            '        echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) RepoFlux already running (PID $OLD_PID)." >> "$LOG_FILE"\n'
            "        exit 0\n"
            "    fi\n"
            "fi\n\n"
            "if command -v repoflux >/dev/null 2>&1; then\n"
            '    repoflux --home "$REPOFLUX_HOME" --quiet start >> "$LOG_FILE" 2>&1\n'
            f'elif [ -x "{sys.executable}" ]; then\n'
            f'    "{sys.executable}" -m repoflux --home "$REPOFLUX_HOME" --quiet start >> "$LOG_FILE" 2>&1\n'
            "else\n"
            '    echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) ERROR: repoflux executable not found." >> "$LOG_FILE"\n'
            "    exit 1\n"
            "fi\n"
        )
        write_private_file(boot_path, script, mode=0o700)
        return boot_path

    def disable_boot(self, *, use_systemd: bool = False) -> list[Path]:
        """Remove configured Termux:Boot script or user systemd unit."""
        removed: list[Path] = []
        if use_systemd:
            unit = self.systemd_unit_path()
            systemctl = shutil.which("systemctl")
            if systemctl:
                subprocess.run(
                    [systemctl, "--user", "disable", "--now", "repoflux.service"],
                    capture_output=True,
                    check=False,
                )
            if unit.exists():
                unit.unlink()
                removed.append(unit)
            if systemctl:
                subprocess.run(
                    [systemctl, "--user", "daemon-reload"], capture_output=True, check=False
                )
            return removed

        boot_path = self.termux_boot_script_path()
        if boot_path.exists():
            boot_path.unlink()
            removed.append(boot_path)
        return removed
