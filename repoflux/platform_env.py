"""Lightweight, zero-dependency Termux and Linux environment probes.

Reads optional Termux:API battery/Wi-Fi state and ``/proc`` memory counters locally.
Never transmits telemetry and gracefully degrades when Termux:API is absent.
"""

from __future__ import annotations

import json
import os
import resource
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from repoflux.utils import is_termux


@dataclass(frozen=True)
class BatteryStatus:
    """Snapshot of device battery status when supported."""

    available: bool
    percentage: int | None = None
    status: str | None = None  # CHARGING | DISCHARGING | FULL | NOT_CHARGING | UNKNOWN
    plugged: str | None = None  # PLUGGED_AC | PLUGGED_USB | PLUGGED_WIRELESS | UNPLUGGED
    source: str = "unavailable"

    @property
    def is_charging(self) -> bool | None:
        if not self.available:
            return None
        if self.status and self.status.upper() in {"CHARGING", "FULL"}:
            return True
        if self.plugged and self.plugged.upper().startswith("PLUGGED"):
            return True
        if self.status and self.status.upper() in {"DISCHARGING", "NOT_CHARGING"}:
            return False
        if self.plugged and self.plugged.upper() == "UNPLUGGED":
            return False
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "percentage": self.percentage,
            "status": self.status,
            "plugged": self.plugged,
            "is_charging": self.is_charging,
            "source": self.source,
        }


@dataclass(frozen=True)
class MemoryStatus:
    """Local system RAM and current process RSS snapshot."""

    total_bytes: int | None
    available_bytes: int | None
    used_percent: float | None
    process_rss_bytes: int | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_bytes": self.total_bytes,
            "available_bytes": self.available_bytes,
            "used_percent": round(self.used_percent, 1) if self.used_percent is not None else None,
            "process_rss_bytes": self.process_rss_bytes,
        }


def get_battery_status(*, timeout: float = 3.0) -> BatteryStatus:
    """Read battery status via Termux:API or Linux ``/sys/class/power_supply``."""
    cmd = shutil.which("termux-battery-status")
    if cmd and is_termux():
        try:
            proc = subprocess.run(
                [cmd], capture_output=True, text=True, timeout=timeout, check=False
            )
            if proc.returncode == 0 and proc.stdout.strip():
                data = json.loads(proc.stdout)
                pct = data.get("percentage")
                return BatteryStatus(
                    available=True,
                    percentage=int(pct) if isinstance(pct, (int, float)) else None,
                    status=str(data.get("status", "UNKNOWN")).upper(),
                    plugged=str(data.get("plugged", "UNKNOWN")).upper(),
                    source="termux-api",
                )
        except (OSError, subprocess.TimeoutExpired, ValueError):
            pass

    ps_root = Path("/sys/class/power_supply")
    if ps_root.is_dir():
        try:
            for entry in sorted(ps_root.iterdir()):
                type_file = entry / "type"
                if not type_file.is_file():
                    continue
                if (
                    type_file.read_text(encoding="ascii", errors="ignore").strip().lower()
                    != "battery"
                ):
                    continue
                cap_file = entry / "capacity"
                stat_file = entry / "status"
                pct = None
                if cap_file.is_file():
                    raw_cap = cap_file.read_text(encoding="ascii", errors="ignore").strip()
                    if raw_cap.isdigit():
                        pct = int(raw_cap)
                st = (
                    stat_file.read_text(encoding="ascii", errors="ignore").strip().upper()
                    if stat_file.is_file()
                    else "UNKNOWN"
                )
                return BatteryStatus(
                    available=True,
                    percentage=pct,
                    status=st,
                    plugged="PLUGGED_AC" if st in {"CHARGING", "FULL"} else "UNPLUGGED",
                    source="sysfs",
                )
        except OSError:
            pass
    return BatteryStatus(available=False)


def is_on_wifi(*, timeout: float = 3.0) -> bool | None:
    """Return True if Wi-Fi appears connected, False if clearly not, or None if unknown."""
    cmd = shutil.which("termux-wifi-connectioninfo")
    if cmd and is_termux():
        try:
            proc = subprocess.run(
                [cmd], capture_output=True, text=True, timeout=timeout, check=False
            )
            if proc.returncode == 0 and proc.stdout.strip():
                data = json.loads(proc.stdout)
                supplicant = str(data.get("supplicant_state", "")).upper()
                ip = str(data.get("ip", "")).strip()
                return bool(
                    supplicant == "COMPLETED" and ip and ip != "0.0.0.0"  # noqa: S104  # nosec B104
                )
        except (OSError, subprocess.TimeoutExpired, ValueError):
            return None

    net_root = Path("/sys/class/net")
    if net_root.is_dir():
        try:
            wireless_seen = False
            for iface in net_root.iterdir():
                if (iface / "wireless").is_dir() or iface.name.startswith(("wl", "wifi")):
                    wireless_seen = True
                    oper = iface / "operstate"
                    if oper.is_file():
                        state = oper.read_text(encoding="ascii", errors="ignore").strip().lower()
                        if state == "up":
                            return True
            if wireless_seen:
                return False
        except OSError:
            pass
    return None


def get_memory_status() -> MemoryStatus:
    """Read local RAM statistics from ``/proc/meminfo`` and current process RSS."""
    total_b: int | None = None
    avail_b: int | None = None
    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        try:
            vals: dict[str, int] = {}
            for line in meminfo.read_text(encoding="ascii", errors="ignore").splitlines():
                if ":" not in line:
                    continue
                key, rest = line.split(":", 1)
                parts = rest.strip().split()
                if parts and parts[0].isdigit():
                    vals[key.strip()] = int(parts[0]) * 1024
            total_b = vals.get("MemTotal")
            avail_b = vals.get("MemAvailable")
            if avail_b is None and total_b is not None:
                avail_b = vals.get("MemFree", 0) + vals.get("Buffers", 0) + vals.get("Cached", 0)
        except OSError:
            pass

    rss_b: int | None = None
    status_file = Path(f"/proc/{os.getpid()}/status")
    if status_file.is_file():
        try:
            for line in status_file.read_text(encoding="ascii", errors="ignore").splitlines():
                if line.startswith("VmRSS:"):
                    parts = line.split()
                    if len(parts) >= 2 and parts[1].isdigit():
                        rss_b = int(parts[1]) * 1024
                        break
        except OSError:
            pass
    if rss_b is None:
        try:
            ru = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            rss_b = int(ru) if sys.platform == "darwin" else int(ru) * 1024
        except Exception:
            rss_b = None

    used_pct: float | None = None
    if total_b and avail_b is not None and total_b > 0:
        used_pct = max(0.0, min(100.0, ((total_b - avail_b) / total_b) * 100.0))

    return MemoryStatus(
        total_bytes=total_b,
        available_bytes=avail_b,
        used_percent=used_pct,
        process_rss_bytes=rss_b,
    )


def has_termux_api() -> bool:
    """Return True if ``termux-battery-status`` is installed inside Termux."""
    return is_termux() and bool(shutil.which("termux-battery-status"))
