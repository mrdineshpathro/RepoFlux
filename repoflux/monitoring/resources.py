"""FluxMonitor resource probes (OS, CPU, RAM, browser RSS, storage, network, battery).

Reads exclusively local counters (``/proc``, ``/sys``, ``os.statvfs``, optional
Termux:API). When a metric is unavailable on the host platform, returns ``None``
instead of inventing values.
"""

from __future__ import annotations

import os
import platform
import shutil
import threading
import time
from pathlib import Path
from typing import Any

from repoflux.config import RepoFluxConfig
from repoflux.database import Database
from repoflux.platform_env import get_battery_status, get_memory_status, is_on_wifi
from repoflux.service import ServiceManager
from repoflux.storage import StorageManager
from repoflux.utils import is_termux


def _read_cpu_totals() -> tuple[int, int] | None:
    stat_file = Path("/proc/stat")
    if not stat_file.is_file():
        return None
    try:
        first = stat_file.read_text(encoding="ascii", errors="ignore").splitlines()[0]
        parts = first.split()
        if not parts or parts[0] != "cpu" or len(parts) < 5:
            return None
        nums = [int(x) for x in parts[1:] if x.isdigit()]
        idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
        return sum(nums), idle
    except (OSError, IndexError, ValueError):
        return None


def _read_browser_rss_bytes() -> tuple[int | None, int]:
    """Sum VmRSS of local Chromium/Chrome processes visible in ``/proc``."""
    proc_root = Path("/proc")
    if not proc_root.is_dir():
        return None, 0
    total_rss = 0
    count = 0
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return None, 0
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            comm = (entry / "comm").read_text(encoding="ascii", errors="ignore").strip().lower()
            if not any(tok in comm for tok in ("chrom", "headless_shell")):
                continue
            count += 1
            for line in (
                (entry / "status").read_text(encoding="ascii", errors="ignore").splitlines()
            ):
                if line.startswith("VmRSS:"):
                    parts = line.split()
                    if len(parts) >= 2 and parts[1].isdigit():
                        total_rss += int(parts[1]) * 1024
                    break
        except OSError:
            continue
    return total_rss, count


def _read_process_rss(pid: int | None) -> int | None:
    if not pid or pid <= 0:
        return None
    try:
        for line in (
            Path(f"/proc/{pid}/status").read_text(encoding="ascii", errors="ignore").splitlines()
        ):
            if line.startswith("VmRSS:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    return int(parts[1]) * 1024
    except OSError:
        return None
    return None


def _read_disk_usage(path: Path) -> dict[str, int | float | None]:
    target = path
    while not target.exists() and target != target.parent:
        target = target.parent
    try:
        du = shutil.disk_usage(target)
        used_pct = round((du.used / du.total) * 100.0, 1) if du.total > 0 else None
        return {
            "total_bytes": int(du.total),
            "used_bytes": int(du.used),
            "free_bytes": int(du.free),
            "used_percent": used_pct,
        }
    except OSError:
        return {"total_bytes": None, "used_bytes": None, "free_bytes": None, "used_percent": None}


class FluxMonitor:
    """Stateful resource sampler avoiding excessive polling on Android Termux."""

    def __init__(self, *, started_at_monotonic: float | None = None) -> None:
        self._lock = threading.Lock()
        self._prev_cpu: tuple[int, int] | None = None
        self._last_sample: dict[str, Any] | None = None
        self._last_sample_ts: float = 0.0
        self._started_at = started_at_monotonic or time.monotonic()

    def _sample_cpu_percent(self) -> float | None:
        cur = _read_cpu_totals()
        if cur is None:
            return None
        with self._lock:
            prev = self._prev_cpu
            self._prev_cpu = cur
        if prev is None:
            return None
        d_total = cur[0] - prev[0]
        d_idle = cur[1] - prev[1]
        if d_total <= 0:
            return None
        return round(max(0.0, min(100.0, ((d_total - d_idle) / d_total) * 100.0)), 1)

    def collect(
        self,
        config: RepoFluxConfig,
        db: Database,
        *,
        config_manager: Any = None,
        force: bool = False,
        min_cache_seconds: float = 2.0,
    ) -> dict[str, Any]:
        """Collect system metrics with short TTL caching to protect Termux battery."""
        now_m = time.monotonic()
        with self._lock:
            if (
                not force
                and self._last_sample is not None
                and (now_m - self._last_sample_ts) < min_cache_seconds
            ):
                return dict(self._last_sample)

        mon_cfg = config.monitoring
        mem = get_memory_status().to_dict() if mon_cfg.get("memory_monitoring", True) else None
        battery = (
            get_battery_status().to_dict()
            if mon_cfg.get("battery_monitoring", True)
            else {"available": False, "source": "disabled"}
        )
        wifi = is_on_wifi()
        browser_rss, browser_procs = (
            _read_browser_rss_bytes() if mon_cfg.get("memory_monitoring", True) else (None, 0)
        )
        disk = (
            _read_disk_usage(config.paths.home) if mon_cfg.get("storage_monitoring", True) else None
        )
        storage_usage = (
            StorageManager(config, db=db).get_usage()
            if mon_cfg.get("storage_monitoring", True)
            else None
        )

        svc_status: dict[str, Any] = {"running": False, "uptime_seconds": None, "pid": None}
        if config_manager is not None:
            svc_status = ServiceManager(config, config_manager, db).status()
        worker_rss = _read_process_rss(svc_status.get("pid"))
        web_rss = (mem or {}).get("process_rss_bytes")
        total_rf_rss: int | None = None
        if web_rss is not None or worker_rss is not None:
            total_rf_rss = int(web_rss or 0) + (
                int(worker_rss or 0) if svc_status.get("pid") != os.getpid() else 0
            )

        db_ok, db_detail = db.check_integrity()
        db_size = config.paths.db_file.stat().st_size if config.paths.db_file.is_file() else 0

        from repoflux.screenshot import detect_browser

        binfo = detect_browser(config.screenshot.get("browser_executable"))
        remote_browser = bool(config.screenshot.get("remote_url"))

        payload: dict[str, Any] = {
            "platform": {
                "system": platform.system(),
                "release": platform.release(),
                "machine": platform.machine(),
                "python_version": platform.python_version(),
                "is_termux": is_termux(),
                "cpu_count": os.cpu_count(),
            },
            "cpu": {
                "usage_percent": self._sample_cpu_percent(),
                "load_avg": list(os.getloadavg()) if hasattr(os, "getloadavg") else None,
            },
            "memory": {
                **(mem or {"total_bytes": None, "available_bytes": None, "used_percent": None}),
                "web_process_rss_bytes": web_rss,
                "worker_process_rss_bytes": worker_rss,
                "repoflux_total_rss_bytes": total_rf_rss,
                "browser_rss_bytes": browser_rss,
                "browser_process_count": browser_procs,
            },
            "storage": {
                "disk": disk,
                "usage": storage_usage,
            },
            "network": {
                "wifi_connected": wifi,
                "status": "wifi"
                if wifi is True
                else ("non_wifi" if wifi is False else "unavailable"),
            },
            "battery": battery,
            "service": svc_status,
            "web_uptime_seconds": round(max(0.0, now_m - self._started_at), 1),
            "database": {
                "healthy": db_ok,
                "detail": db_detail,
                "schema_version": db.schema_version(),
                "size_bytes": db_size,
            },
            "browser": {
                "available": bool(binfo.found or remote_browser),
                "binary": binfo.executable,
                "version": binfo.version,
                "remote_configured": remote_browser,
            },
            "refresh_interval_seconds": int(mon_cfg.get("refresh_interval_seconds", 15)),
        }
        with self._lock:
            self._last_sample = payload
            self._last_sample_ts = now_m
        return dict(payload)


def collect_system_metrics(
    config: RepoFluxConfig, db: Database, *, config_manager: Any = None
) -> dict[str, Any]:
    """One-shot wrapper around :class:`FluxMonitor`."""
    return FluxMonitor().collect(config, db, config_manager=config_manager, force=True)
