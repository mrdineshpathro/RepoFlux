"""Shared utility helpers for RepoFlux."""

from __future__ import annotations

import fcntl
import os
import platform
import random
import re
import socket
import sys
import time
from copy import deepcopy
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def utc_now() -> datetime:
    """Return the current timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    """Return current UTC timestamp in compact ISO-8601 format."""
    return utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")


def to_iso(dt: datetime | None) -> str | None:
    """Serialize a datetime to UTC ISO-8601 string."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value: str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp string into a UTC-aware datetime."""
    if not value:
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def get_timezone(name: str) -> tzinfo:
    """Resolve an IANA timezone name with safe fallback for minimal environments."""
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, KeyError, ValueError):
        if name == "Asia/Kolkata":
            return timezone(timedelta(hours=5, minutes=30), name="IST")
        return timezone.utc


def is_valid_timezone(name: str) -> bool:
    """Return True if *name* is a known IANA timezone."""
    if not isinstance(name, str) or not name.strip():
        return False
    try:
        ZoneInfo(name.strip())
        return True
    except (ZoneInfoNotFoundError, KeyError, ValueError):
        return name.strip() in {"UTC", "Asia/Kolkata"}


def format_local_time(iso_or_dt: str | datetime | None, tz_name: str = "UTC") -> str:
    """Format a UTC timestamp in the configured display timezone."""
    if iso_or_dt is None:
        return "Never"
    dt = parse_iso(iso_or_dt) if isinstance(iso_or_dt, str) else iso_or_dt
    if dt is None:
        return "Unknown"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    local_dt = dt.astimezone(get_timezone(tz_name))
    return local_dt.strftime("%Y-%m-%d %H:%M:%S %Z")


def format_duration(seconds: float | int | None) -> str:
    """Format seconds into a human-readable compact duration."""
    if seconds is None:
        return "N/A"
    total = max(0, int(seconds))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    parts: list[str] = []
    if days:
        parts.append(f"{days}d")
    if hours or days:
        parts.append(f"{hours}h")
    if minutes or hours or days:
        parts.append(f"{minutes}m")
    parts.append(f"{secs}s")
    return " ".join(parts)


def parse_duration_seconds(raw: str) -> int:
    """Parse an interval such as ``21600``, ``30m``, ``6h``, or ``1d`` into seconds."""
    text = raw.strip().lower()
    match = re.fullmatch(r"(\d+)\s*([smhd]?)", text)
    if not match:
        raise ValueError(f"Invalid duration '{raw}'. Use seconds (e.g. 21600) or 30m, 6h, 1d.")
    amount = int(match.group(1))
    unit = match.group(2) or "s"
    multipliers = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    return amount * multipliers[unit]


def format_bytes(num_bytes: int | float | None) -> str:
    """Format a byte count using binary IEC units."""
    if num_bytes is None:
        return "0 B"
    size = float(max(0, num_bytes))
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024.0 or unit == "TiB":
            if unit == "B":
                return f"{int(size)} {unit}"
            return f"{size:.2f} {unit}"
        size /= 1024.0
    return f"{size:.2f} TiB"


def backoff_delay(
    attempt: int,
    base: float = 2.0,
    factor: float = 2.0,
    max_delay: float = 300.0,
    jitter: float = 0.25,
) -> float:
    """Compute exponential backoff delay with bounded proportional jitter."""
    exp = max(0, attempt - 1)
    delay = min(max_delay, base * (factor**exp))
    if jitter > 0:
        span = delay * jitter
        delay = max(0.1, delay + random.uniform(-span, span))  # noqa: S311  # nosec B311
    return float(delay)


def truncate(text: str | None, max_len: int = 80) -> str:
    """Truncate text cleanly with an ellipsis."""
    if not text:
        return ""
    clean = " ".join(text.split())
    if len(clean) <= max_len:
        return clean
    if max_len <= 1:
        return clean[:max_len]
    return clean[: max_len - 1].rstrip() + "…"


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge *override* into a deep copy of *base*."""
    result = deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = deepcopy(value)
    return result


def is_termux() -> bool:
    """Return True when running inside Android Termux."""
    prefix = os.environ.get("PREFIX", "")
    return bool(os.environ.get("TERMUX_VERSION")) or "com.termux" in prefix


def is_android() -> bool:
    """Return True when running on Android."""
    return is_termux() or bool(os.environ.get("ANDROID_ROOT"))


def _read_os_release() -> dict[str, str]:
    info: dict[str, str] = {}
    path = Path("/etc/os-release")
    if not path.is_file():
        return info
    try:
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            info[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        return info
    return info


def is_kali() -> bool:
    """Return True when running on Kali Linux."""
    os_rel = _read_os_release()
    return os_rel.get("ID", "").lower() == "kali" or "kali" in os_rel.get("ID_LIKE", "").lower()


def is_container() -> bool:
    """Best-effort detection of container environments."""
    if Path("/.dockerenv").exists() or Path("/run/.containerenv").exists():
        return True
    try:
        cgroup = Path("/proc/1/cgroup").read_text(encoding="utf-8", errors="ignore")
        return any(tok in cgroup for tok in ("docker", "kubepods", "lxc", "containerd"))
    except OSError:
        return False


def detect_platform() -> dict[str, Any]:
    """Collect runtime OS, architecture, and Termux compatibility metadata."""
    os_rel = _read_os_release()
    termux = is_termux()
    distro = "Android Termux" if termux else os_rel.get("PRETTY_NAME", platform.system())
    return {
        "system": platform.system(),
        "release": platform.release(),
        "arch": platform.machine(),
        "distro": distro,
        "distro_id": "termux" if termux else os_rel.get("ID", platform.system().lower()),
        "is_termux": termux,
        "is_android": is_android(),
        "is_kali": is_kali(),
        "is_container": is_container(),
        "termux_version": os.environ.get("TERMUX_VERSION"),
        "termux_prefix": os.environ.get("PREFIX") if termux else None,
        "python_version": platform.python_version(),
        "python_executable": sys.executable,
    }


def check_internet_connectivity(
    host: str = "api.github.com",
    port: int = 443,
    timeout: float = 5.0,
) -> bool:
    """Check whether a TCP connection to *host*:*port* can be established."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def is_pid_running(pid: int | None) -> bool:
    """Return True if a live (non-zombie) process with the given PID exists."""
    if pid is None or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    # Ignore unreaped zombie processes (e.g. when start/stop occur in the same process).
    stat_path = Path(f"/proc/{pid}/stat")
    try:
        stat_text = stat_path.read_text(encoding="ascii", errors="ignore")
        rparen = stat_text.rfind(")")
        if rparen != -1:
            fields = stat_text[rparen + 1 :].strip().split()
            if fields and fields[0] in {"Z", "X", "x"}:
                return False
    except OSError:
        pass
    return True


def is_interactive_tty() -> bool:
    """Return True if stdout is connected to an interactive terminal."""
    try:
        return bool(sys.stdout.isatty())
    except Exception:
        return False


class LockAcquisitionError(RuntimeError):
    """Raised when an exclusive POSIX file lock cannot be acquired."""


class FileLock:
    """Exclusive advisory file lock backed by ``fcntl.flock``."""

    def __init__(self, path: Path, timeout: float = 0.0) -> None:
        self.path = Path(path)
        self.timeout = max(0.0, float(timeout))
        self._fd: int | None = None

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self.path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            deadline = time.monotonic() + self.timeout
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError as exc:
                    if time.monotonic() >= deadline:
                        raise LockAcquisitionError(f"Lock is already held: {self.path}") from exc
                    time.sleep(0.1)
            os.ftruncate(fd, 0)
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, f"{os.getpid()}\n".encode("ascii"))
            self._fd = fd
        except Exception:
            os.close(fd)
            raise

    def release(self) -> None:
        if self._fd is not None:
            fd = self._fd
            self._fd = None
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def read_holder_pid(self) -> int | None:
        try:
            text = self.path.read_text(encoding="ascii", errors="ignore").strip()
            return int(text) if text.isdigit() else None
        except OSError:
            return None

    def __enter__(self) -> FileLock:
        self.acquire()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.release()
