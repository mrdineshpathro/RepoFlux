"""Cyber-themed Rich terminal dashboard plus plain-text and JSON renderers."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any

from rich import box
from rich.columns import Columns
from rich.console import Console, Group
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from repoflux import APP_NAME, DEVELOPER, EDITION, TAGLINE
from repoflux.utils import format_bytes, format_duration, format_local_time


def _status_badge(label: str, good: tuple[str, ...] = (), warn: tuple[str, ...] = ()) -> Text:
    low = label.lower()
    if any(low.startswith(g) for g in good):
        return Text(label, style="bold green")
    if any(low.startswith(w) for w in warn):
        return Text(label, style="bold yellow")
    return Text(label, style="bold red")


def _format_quota(rate_limits: dict[str, Any]) -> str:
    core = rate_limits.get("core")
    search = rate_limits.get("search")
    parts: list[str] = []
    if isinstance(core, dict) and "remaining" in core and "limit" in core:
        parts.append(f"core {core['remaining']}/{core['limit']}")
    if isinstance(search, dict) and "remaining" in search and "limit" in search:
        parts.append(f"search {search['remaining']}/{search['limit']}")
    return ", ".join(parts) if parts else "N/A"


def _format_battery(batt: dict[str, Any]) -> str:
    if not batt or not batt.get("available") or batt.get("percentage") is None:
        return "N/A"
    chg = " (charging)" if batt.get("is_charging") else ""
    return f"{batt['percentage']}%{chg}"


def _format_memory(mem: dict[str, Any]) -> str:
    if not mem or mem.get("total_bytes") is None:
        return "N/A"
    avail = mem.get("available_bytes")
    rss = mem.get("process_rss_bytes")
    parts = [f"{mem.get('used_percent', 0):.0f}% used"]
    if avail is not None:
        parts.append(f"{format_bytes(int(avail))} free")
    if rss is not None:
        parts.append(f"RSS {format_bytes(int(rss))}")
    return " · ".join(parts)


def build_dashboard_renderable(snapshot: dict[str, Any], *, view: str = "overview") -> Group:
    """Build a Rich renderable covering all RepoFlux operational metrics.

    Supported *view* values: ``overview``, ``discovery``, ``capture``, ``packages``,
    ``telegram``, ``system``, ``ranking``.
    """
    tz = snapshot.get("timezone", "UTC")
    svc = snapshot.get("service", {})
    conn = snapshot.get("connectivity", {})
    stats = snapshot.get("stats", {})
    sched = snapshot.get("schedule", {})
    storage = snapshot.get("storage", {})
    cats = snapshot.get("categories", {})
    upd = snapshot.get("update", {})
    ranking = snapshot.get("ranking", {})
    system = snapshot.get("system", {})
    last_run = snapshot.get("last_run", {})
    cap_pipe = snapshot.get("capture_pipeline", {})
    pkg_info = snapshot.get("packaging", {})
    active_view = (
        view
        if view in {"overview", "discovery", "capture", "packages", "telegram", "system", "ranking"}
        else "overview"
    )

    if svc.get("running"):
        svc_label = "RUNNING (PAUSED)" if svc.get("paused") else "RUNNING"
        svc_text = Text(
            f"● {svc_label} (PID {svc.get('pid')})",
            style="bold yellow" if svc.get("paused") else "bold green",
        )
    else:
        svc_text = Text("○ STOPPED", style="bold red")

    header_line = Text()
    header_line.append(f" {APP_NAME} ", style="bold white on cyan")
    header_line.append(f" v{snapshot.get('version')} ", style="bold green")
    header_line.append(f" ({EDITION})", style="cyan")
    header_line.append(f" · {TAGLINE}", style="magenta")
    header_line.append(
        f"   |   mode: {svc.get('mode', sched.get('mode', 'balanced'))}", style="bold yellow"
    )
    header_line.append(f"   |   by {DEVELOPER}", style="dim white")
    header = Panel(header_line, border_style="cyan", box=box.ROUNDED, padding=(0, 1))

    sys_table = Table(box=box.SIMPLE, show_header=False, expand=True, pad_edge=False)
    sys_table.add_column("Key", style="bold cyan", width=22)
    sys_table.add_column("Value", style="white")
    sys_table.add_row("Service status", svc_text)
    sys_table.add_row("Scheduler mode", str(svc.get("mode", sched.get("mode", "balanced"))))
    sys_table.add_row("Application uptime", format_duration(svc.get("uptime_seconds")))
    sys_table.add_row(
        "Internet connectivity",
        _status_badge(str(conn.get("internet", "unchecked")), ("online",), ("unchecked",)),
    )
    sys_table.add_row(
        "GitHub API",
        _status_badge(
            f"{conn.get('github', 'unknown')} ({conn.get('github_profile', 'default')})",
            ("connected", "configured"),
            ("unauthenticated", "connected (anon)"),
        ),
    )
    sys_table.add_row("Remaining API quota", _format_quota(conn.get("rate_limits", {})))
    sys_table.add_row(
        "Telegram",
        _status_badge(
            str(conn.get("telegram", "unknown")),
            ("connected", "configured"),
            ("disabled", "unconfigured"),
        ),
    )
    sys_table.add_row(
        "Browser status",
        _status_badge(str(conn.get("browser", "missing")), ("ready", "remote"), ("disabled",)),
    )
    sys_table.add_row(
        "Battery / RAM",
        f"{_format_battery(system.get('battery', {}))} | {_format_memory(system.get('memory', {}))}",
    )
    upd_text = (
        Text(f"v{upd.get('latest_version')} available", style="bold yellow")
        if upd.get("available")
        else Text(f"Up to date ({upd.get('channel', 'stable')})", style="green")
    )
    sys_table.add_row("Software update", upd_text)

    metrics_table = Table(box=box.SIMPLE, show_header=False, expand=True, pad_edge=False)
    metrics_table.add_column("Metric", style="bold magenta", width=26)
    metrics_table.add_column("Count", style="bold white", justify="right")
    metrics_table.add_row(
        "Discovered today / total",
        f"{stats.get('discovered_today', 0)} / {stats.get('discovered_overall', 0)}",
    )
    metrics_table.add_row("Rejected (quality filter)", str(stats.get("rejected_total", 0)))
    metrics_table.add_row("Duplicates skipped", str(stats.get("duplicates_skipped", 0)))
    metrics_table.add_row("Screenshots captured", str(stats.get("screenshots_captured", 0)))
    metrics_table.add_row(
        "Delivered today / total",
        f"{stats.get('delivered_today', 0)} / {stats.get('messages_delivered', 0)} (cap {sched.get('max_daily_deliveries', 20)})",
    )
    metrics_table.add_row(
        "Failed operations",
        Text(
            str(stats.get("failed_operations", 0)),
            style="bold red" if stats.get("failed_operations", 0) else "green",
        ),
    )
    metrics_table.add_row("Pending delivery queue", str(stats.get("pending_deliveries", 0)))
    metrics_table.add_row("Pending screenshot queue", str(stats.get("pending_screenshots", 0)))
    metrics_table.add_row(
        "Watchlist / Favorites",
        f"{stats.get('watchlist_count', 0)} / {stats.get('favorites_count', 0)}",
    )
    if stats.get("uncertain_deliveries", 0):
        metrics_table.add_row(
            "Uncertain deliveries",
            Text(str(stats["uncertain_deliveries"]), style="bold yellow"),
        )

    hv = ranking.get("highest_viral")
    fg = ranking.get("fastest_growing")
    sched_table = Table(box=box.SIMPLE, show_header=False, expand=True, pad_edge=False)
    sched_table.add_column("Field", style="bold green", width=24)
    sched_table.add_column("Value", style="white")
    sched_table.add_row("Current / last category", str(svc.get("current_category") or "idle"))
    if last_run:
        sched_table.add_row(
            "Last scan counts",
            f"scanned={last_run.get('scanned', 0)}, selected={last_run.get('selected', 0)}, "
            f"rejected={last_run.get('rejected', 0)}, dup={last_run.get('duplicates', 0)}",
        )
    sched_table.add_row(
        "Highest ViralScore",
        f"{hv['full_name']} ({float(hv.get('viral_score') or 0):.1f}, {hv.get('viral_tier', 'Low')})"
        if hv
        else "N/A",
    )
    sched_table.add_row(
        "Fastest growing",
        f"{fg['full_name']} (+{float(fg.get('stars_per_day_measured') or 0):.1f} stars/day)"
        if fg and fg.get("stars_per_day_measured") is not None
        else "N/A (awaiting observations)",
    )
    sched_table.add_row("Last scan time", format_local_time(sched.get("last_scan_at"), tz))
    sched_table.add_row("Next scan time", format_local_time(sched.get("next_scan_at"), tz))
    sched_table.add_row(
        "Interval / limit",
        f"{format_duration(sched.get('interval_seconds'))} / {sched.get('max_repositories_per_scan')} repos",
    )
    sched_table.add_row(
        "Enabled categories",
        f"{cats.get('enabled_count', 0)} active: "
        + (
            ", ".join(cats.get("enabled", [])[:6])
            + (" …" if cats.get("enabled_count", 0) > 6 else "")
        ),
    )
    sched_table.add_row(
        "Storage usage",
        f"{format_bytes(storage.get('total_bytes', 0))} used "
        f"({storage.get('repository_folders', 0)} folders, "
        f"{storage.get('screenshots_on_disk', 0)} screenshots) · "
        f"{format_bytes(storage.get('disk_free_bytes', 0))} disk free",
    )

    body_panels: list[Any] = [header]
    if active_view == "ranking":
        rt = Table(title="Top Ranked Repositories (ViralScore)", box=box.ROUNDED, expand=True)
        rt.add_column("Repository", style="bold cyan")
        rt.add_column("Stars", justify="right")
        rt.add_column("ViralScore", justify="right", style="bold green")
        rt.add_column("Tier", style="magenta")
        rt.add_column("Velocity")
        for r in ranking.get("top_ranked", []):
            vs = f"{float(r['viral_score']):.1f}" if r.get("viral_score") is not None else "N/A"
            vel = (
                f"+{float(r['stars_per_day_measured']):.1f}/d ({r.get('velocity_label', '')})"
                if r.get("stars_per_day_measured") is not None
                else str(r.get("velocity_label") or "insufficient_data")
            )
            rt.add_row(
                r["full_name"], str(r.get("stars", 0)), vs, str(r.get("viral_tier") or "Low"), vel
            )
        body_panels.append(rt)
    elif active_view == "capture":
        ct = Table(box=box.SIMPLE, show_header=False, expand=True)
        ct.add_column("Metric", style="bold cyan", width=30)
        ct.add_column("Value")
        ct.add_row("Capture mode", str(conn.get("capture_mode", "combined")))
        ct.add_row("Browser status", str(conn.get("browser", "missing")))
        ct.add_row(
            "Jobs (total / completed)",
            f"{cap_pipe.get('jobs_total', 0)} / {cap_pipe.get('jobs_completed', 0)}",
        )
        ct.add_row(
            "Jobs (in-progress / incomplete / failed)",
            f"{cap_pipe.get('jobs_in_progress', 0)} / {cap_pipe.get('jobs_incomplete', 0)} / {cap_pipe.get('jobs_failed', 0)}",
        )
        ct.add_row("Vertical slices recorded", str(cap_pipe.get("segments_total", 0)))
        ct.add_row(
            "Screenshots on disk (full / 9:16)",
            f"{storage.get('full_screenshots_on_disk', 0)} / {storage.get('vertical_screenshots_on_disk', 0)}",
        )
        ct.add_row("Active capture checkpoints", str(cap_pipe.get("checkpoints_active", 0)))
        body_panels.append(
            Panel(
                ct,
                title="[bold cyan]FluxCapture V3 Pipeline[/bold cyan]",
                border_style="cyan",
                box=box.ROUNDED,
            )
        )
    elif active_view == "packages":
        pt = Table(box=box.SIMPLE, show_header=False, expand=True)
        pt.add_column("Metric", style="bold cyan", width=30)
        pt.add_column("Value")
        pt.add_row("Packaging enabled", "yes" if pkg_info.get("enabled", True) else "no")
        pt.add_row(
            "Format / max archive",
            f"{pkg_info.get('format', 'zip')} / {pkg_info.get('max_archive_mb', 48)} MB",
        )
        pt.add_row("Split oversized", "yes" if pkg_info.get("split_oversized", True) else "no")
        pt.add_row(
            "Packages (verified / total)",
            f"{cap_pipe.get('packages_verified', 0)} / {cap_pipe.get('packages_total', 0)}",
        )
        pt.add_row(
            "Packages on disk",
            f"{storage.get('packages_zip_count', 0)} ZIPs ({format_bytes(int(storage.get('packages_bytes', 0)))})",
        )
        body_panels.append(
            Panel(
                pt,
                title="[bold magenta]FluxPack Archives[/bold magenta]",
                border_style="magenta",
                box=box.ROUNDED,
            )
        )
    elif active_view == "telegram":
        tt = Table(box=box.SIMPLE, show_header=False, expand=True)
        tt.add_column("Setting", style="bold cyan", width=26)
        tt.add_column("Value")
        tt.add_row("Telegram status", str(conn.get("telegram", "unknown")))
        tt.add_row("Delivery mode", str(conn.get("delivery_mode", "folder")))
        tt.add_row(
            "Inline buttons", "enabled" if conn.get("telegram_inline_buttons") else "disabled"
        )
        tt.add_row(
            "Remote commands", "enabled" if conn.get("telegram_remote_commands") else "disabled"
        )
        tt.add_row("Health alerts", "enabled" if conn.get("telegram_health_alerts") else "disabled")
        tt.add_row("Daily reports", "enabled" if conn.get("telegram_daily_reports") else "disabled")
        tt.add_row(
            "Delivered today / total",
            f"{stats.get('delivered_today', 0)} / {stats.get('messages_delivered', 0)}",
        )
        tt.add_row(
            "Pending / failed / uncertain",
            f"{stats.get('pending_deliveries', 0)} / {stats.get('failed_operations', 0)} / {stats.get('uncertain_deliveries', 0)}",
        )
        body_panels.append(
            Panel(
                tt,
                title="[bold cyan]Telegram & Delivery[/bold cyan]",
                border_style="cyan",
                box=box.ROUNDED,
            )
        )
    elif active_view == "discovery":
        body_panels.append(
            Panel(
                metrics_table,
                title="[bold magenta]Discovery & Pipeline[/bold magenta]",
                border_style="magenta",
                box=box.ROUNDED,
            )
        )
        body_panels.append(
            Panel(
                sched_table,
                title="[bold green]Schedule & Highlights[/bold green]",
                border_style="green",
                box=box.ROUNDED,
            )
        )
    elif active_view == "system":
        body_panels.append(
            Panel(
                sys_table,
                title="[bold cyan]System, Battery, RAM & Quota[/bold cyan]",
                border_style="cyan",
                box=box.ROUNDED,
            )
        )
        events = system.get("recent_health_events", [])
        et = Table(title="Recent FluxGuard Health Events", box=box.SIMPLE, expand=True)
        et.add_column("Time", width=20)
        et.add_column("Severity", width=10)
        et.add_column("Component", width=20)
        et.add_column("Message")
        for ev in events:
            et.add_row(
                str(ev.get("recorded_at", ""))[:19],
                str(ev.get("severity", "")),
                str(ev.get("component", "")),
                str(ev.get("message", "")),
            )
        body_panels.append(et)
    else:
        body_panels.append(
            Columns(
                [
                    Panel(
                        sys_table,
                        title="[bold cyan]System & Connectivity[/bold cyan]",
                        border_style="cyan",
                        box=box.ROUNDED,
                    ),
                    Panel(
                        metrics_table,
                        title="[bold magenta]Pipeline Metrics[/bold magenta]",
                        border_style="magenta",
                        box=box.ROUNDED,
                    ),
                ],
                equal=True,
                expand=True,
            )
        )
        body_panels.append(
            Panel(
                sched_table,
                title="[bold green]Schedule, Ranking & Storage[/bold green]",
                border_style="green",
                box=box.ROUNDED,
            )
        )

    footer = Text(
        f" View: {active_view} · Views: --capture --packages --discovery --telegram --system --ranking · Press Ctrl+C to exit",
        style="dim white",
    )
    body_panels.append(footer)
    return Group(*body_panels)


def render_plain_status(snapshot: dict[str, Any]) -> str:
    """Render status cleanly as plain text for non-interactive shells or scripts."""
    tz = snapshot.get("timezone", "UTC")
    svc = snapshot.get("service", {})
    conn = snapshot.get("connectivity", {})
    stats = snapshot.get("stats", {})
    sched = snapshot.get("schedule", {})
    storage = snapshot.get("storage", {})
    cats = snapshot.get("categories", {})
    upd = snapshot.get("update", {})

    state = "stopped"
    if svc.get("running"):
        state = "paused" if svc.get("paused") else f"running (pid={svc.get('pid')})"
    upd_line = (
        f"v{upd.get('latest_version')} available"
        if upd.get("available")
        else f"up to date ({upd.get('channel', 'stable')})"
    )
    lines = [
        f"RepoFlux Version: v{snapshot.get('version')}",
        f"Service Status: {state}",
        f"Application Uptime: {format_duration(svc.get('uptime_seconds'))}",
        f"Internet Connectivity: {conn.get('internet', 'unchecked')}",
        f"GitHub API: {conn.get('github', 'unknown')}",
        f"Remaining API Quota: {_format_quota(conn.get('rate_limits', {}))}",
        f"Telegram Connectivity: {conn.get('telegram', 'unknown')}",
        f"Browser Status: {conn.get('browser', 'missing')}",
        f"Enabled Categories ({cats.get('enabled_count', 0)}): {', '.join(cats.get('enabled', []))}",
        f"Repositories Discovered Today: {stats.get('discovered_today', 0)}",
        f"Repositories Discovered Overall: {stats.get('discovered_overall', 0)}",
        f"Screenshots Captured: {stats.get('screenshots_captured', 0)}",
        f"Messages Delivered: {stats.get('messages_delivered', 0)}",
        f"Duplicate Repositories Skipped: {stats.get('duplicates_skipped', 0)}",
        f"Failed Operations: {stats.get('failed_operations', 0)}",
        f"Pending Delivery Queue: {stats.get('pending_deliveries', 0)}",
        f"Pending Screenshot Queue: {stats.get('pending_screenshots', 0)}",
        f"Uncertain Deliveries: {stats.get('uncertain_deliveries', 0)}",
        f"Last Scan Time: {format_local_time(sched.get('last_scan_at'), tz)}",
        f"Next Scan Time: {format_local_time(sched.get('next_scan_at'), tz)}",
        f"Storage Usage: {format_bytes(storage.get('total_bytes', 0))} (disk free: {format_bytes(storage.get('disk_free_bytes', 0))})",
        f"Available Software Update: {upd_line}",
    ]
    return "\n".join(lines)


def render_json_status(snapshot: dict[str, Any]) -> str:
    """Serialize status snapshot to pretty JSON."""
    return json.dumps(snapshot, indent=2, ensure_ascii=False)


def run_live_dashboard(
    snapshot_fn: Callable[[bool], dict[str, Any]],
    *,
    console: Console | None = None,
    refresh_seconds: float = 5.0,
    once: bool = False,
    view: str = "overview",
) -> None:
    """Display the live-updating Rich dashboard until interrupted (or once)."""
    active = console or Console()
    interval = max(1.0, float(refresh_seconds))
    if once or not active.is_terminal:
        active.print(build_dashboard_renderable(snapshot_fn(True), view=view))
        return

    with Live(
        build_dashboard_renderable(snapshot_fn(True), view=view),
        console=active,
        refresh_per_second=1,
        screen=False,
    ) as live:
        last_net_check = time.monotonic()
        try:
            while True:
                time.sleep(interval)
                check_net = (time.monotonic() - last_net_check) >= max(30.0, interval * 4)
                if check_net:
                    last_net_check = time.monotonic()
                live.update(build_dashboard_renderable(snapshot_fn(check_net), view=view))
        except KeyboardInterrupt:
            pass
