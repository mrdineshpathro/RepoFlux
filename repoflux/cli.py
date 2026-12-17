"""Complete RepoFlux command-line interface (``repoflux``)."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from repoflux import APP_NAME, EDITION, TAGLINE, get_version

if TYPE_CHECKING:
    from rich.console import Console

    from repoflux.config import ConfigManager, RepoFluxConfig
    from repoflux.database import Database

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_AUTH = 3
EXIT_NETWORK = 4
EXIT_BROWSER = 5
EXIT_UPDATE = 6
EXIT_INTERRUPTED = 130


def _confirm(prompt: str, *, yes: bool = False) -> bool:
    if yes:
        return True
    try:
        ans = input(f"{prompt} [y/N]: ").strip().lower()
    except EOFError:
        return False
    return ans in {"y", "yes"}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="repoflux",
        description=f"{APP_NAME} — {TAGLINE} Automated GitHub repository discovery engine.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--home", help="Override private runtime directory (default: ~/.local/share/repoflux)."
    )
    parser.add_argument(
        "-q", "--quiet", action="store_true", help="Suppress banner and console logs."
    )
    parser.add_argument(
        "--json", dest="as_json", action="store_true", help="Emit JSON output where supported."
    )
    parser.add_argument(
        "--plain", action="store_true", help="Emit plain-text output without colors."
    )
    parser.add_argument("--no-color", action="store_true", help="Disable terminal colors.")
    parser.add_argument(
        "--no-banner", action="store_true", help="Skip printing the ASCII startup banner."
    )
    parser.add_argument(
        "-V", "--version", action="store_true", help="Print installed RepoFlux version and exit."
    )

    sub = parser.add_subparsers(dest="command", metavar="<command>")

    sub.add_parser("setup", help="Run the interactive first-time setup wizard.")

    p_start = sub.add_parser("start", help="Start the RepoFlux background service.")
    p_start.add_argument(
        "--foreground", action="store_true", help="Run directly in the foreground."
    )
    p_start.add_argument(
        "--skip-initial-scan", action="store_true", help="Wait for the next scheduled scan."
    )

    sub.add_parser("stop", help="Stop the running RepoFlux service gracefully.")

    p_restart = sub.add_parser("restart", help="Restart the RepoFlux service.")
    p_restart.add_argument(
        "--skip-initial-scan", action="store_true", help="Skip immediate startup scan."
    )

    p_sup = sub.add_parser("_supervise")
    p_sup.add_argument("--skip-initial-scan", action="store_true")

    p_status = sub.add_parser("status", help="Display current service and pipeline status.")
    p_status.add_argument(
        "--check-network", action="store_true", help="Also probe internet, GitHub, and Telegram."
    )
    p_status.add_argument("--json", dest="cmd_json", action="store_true", help="Output JSON.")
    p_status.add_argument(
        "--plain", dest="cmd_plain", action="store_true", help="Output plain text."
    )

    p_dash = sub.add_parser("dashboard", help="Open the live terminal dashboard.")
    p_dash.add_argument(
        "--refresh", type=float, default=5.0, help="Refresh interval in seconds (default: 5)."
    )
    p_dash.add_argument("--once", action="store_true", help="Render once and exit.")
    dash_grp = p_dash.add_mutually_exclusive_group()
    dash_grp.add_argument(
        "--discovery", action="store_true", help="Show discovery & pipeline view."
    )
    dash_grp.add_argument("--capture", action="store_true", help="Show FluxCapture V3 view.")
    dash_grp.add_argument("--packages", action="store_true", help="Show FluxPack archives view.")
    dash_grp.add_argument("--telegram", action="store_true", help="Show Telegram & delivery view.")
    dash_grp.add_argument("--system", action="store_true", help="Show system, battery & RAM view.")
    dash_grp.add_argument("--ranking", action="store_true", help="Show ViralScore ranking view.")
    p_dash.add_argument("--json", dest="cmd_json", action="store_true", help="Output JSON.")
    p_dash.add_argument("--plain", dest="cmd_plain", action="store_true", help="Output plain text.")

    p_scan = sub.add_parser("scan", help="Run an immediate repository discovery scan.")
    p_scan.add_argument(
        "--dry-run", action="store_true", help="Discover and rank without writing DB or sending."
    )
    p_scan.add_argument("--no-screenshot", action="store_true", help="Skip screenshot capture.")
    p_scan.add_argument("--no-deliver", action="store_true", help="Skip Telegram delivery.")
    p_scan.add_argument(
        "--limit", type=int, help="Override max repositories selected for this scan."
    )
    p_scan.add_argument(
        "--queue-only", action="store_true", help="Only drain pending screenshot/delivery queues."
    )

    sub.add_parser("pause", help="Pause scheduled repository discovery.")
    sub.add_parser("resume", help="Resume scheduled repository discovery.")

    p_logs = sub.add_parser("logs", help="View RepoFlux log files.")
    p_logs.add_argument(
        "-n", "--lines", type=int, default=50, help="Number of trailing lines (default: 50)."
    )
    p_logs.add_argument(
        "-f", "--follow", action="store_true", help="Follow log output in real time."
    )
    p_logs.add_argument(
        "--file", choices=("main", "service", "boot"), default="main", help="Log stream to read."
    )

    p_stats = sub.add_parser("stats", help="Display discovery and delivery statistics.")
    p_stats.add_argument("--json", dest="cmd_json", action="store_true", help="Output JSON.")

    p_cfg = sub.add_parser("config", help="Inspect, modify, or validate configuration.")
    cfg_sub = p_cfg.add_subparsers(dest="config_action")
    cfg_sub.add_parser("show", help="Show effective configuration (secrets hidden).")
    cfg_sub.add_parser("path", help="Print runtime configuration paths.")
    cfg_sub.add_parser("validate", help="Validate configuration files.")
    p_cfg_get = cfg_sub.add_parser("get", help="Get a single configuration value.")
    p_cfg_get.add_argument("key", help="Dotted key (e.g. discovery.minimum_stars).")
    p_cfg_set = cfg_sub.add_parser("set", help="Set a single configuration value.")
    p_cfg_set.add_argument("key", help="Dotted key (e.g. discovery.minimum_stars).")
    p_cfg_set.add_argument("value", help="YAML-formatted value (e.g. 25, true, dark).")

    p_cat = sub.add_parser("categories", help="Manage repository discovery categories.")
    cat_sub = p_cat.add_subparsers(dest="cat_action")
    cat_sub.add_parser("list", help="List all configured categories.")
    p_cat_en = cat_sub.add_parser("enable", help="Enable a category.")
    p_cat_en.add_argument("id")
    p_cat_dis = cat_sub.add_parser("disable", help="Disable a category.")
    p_cat_dis.add_argument("id")
    p_cat_add = cat_sub.add_parser("add", help="Add a custom category.")
    p_cat_add.add_argument("id", help="Slug ID (lowercase, digits, hyphens).")
    p_cat_add.add_argument("--name", required=True)
    p_cat_add.add_argument("--description", default="")
    p_cat_add.add_argument("--topics", default="", help="Comma-separated GitHub topics.")
    p_cat_add.add_argument("--keywords", default="", help="Comma-separated search keywords.")
    p_cat_add.add_argument("--languages", default="", help="Optional comma-separated languages.")
    p_cat_add.add_argument("--weight", type=float, default=1.0)
    p_cat_add.add_argument("--min-stars", type=int, default=None)
    p_cat_rm = cat_sub.add_parser("remove", help="Remove a category.")
    p_cat_rm.add_argument("id")
    p_cat_rm.add_argument("--yes", action="store_true")
    p_cat_rst = cat_sub.add_parser("reset", help="Reset categories to defaults.")
    p_cat_rst.add_argument("--yes", action="store_true")

    p_q = sub.add_parser("queue", help="Inspect or manage persistent screenshot/delivery queues.")
    q_sub = p_q.add_subparsers(dest="queue_action")
    p_ql = q_sub.add_parser("list", help="List queued, failed, and uncertain tasks.")
    p_ql.add_argument("--type", dest="task_type", choices=("screenshot", "delivery"))
    p_ql.add_argument("--limit", type=int, default=50)
    p_qr = q_sub.add_parser("retry", help="Re-queue failed tasks.")
    p_qr.add_argument("github_id", type=int, nargs="?")
    p_qres = q_sub.add_parser("resolve", help="Manually resolve an uncertain Telegram delivery.")
    p_qres.add_argument("github_id", type=int)
    p_qres.add_argument("--status", choices=("delivered", "retry", "skip"), required=True)
    p_qc = q_sub.add_parser(
        "clear-failed", help="Delete failed queue entries (preserves repo history)."
    )
    p_qc.add_argument("--yes", action="store_true")
    p_qrm = q_sub.add_parser(
        "resume",
        help="Resume partial or pending Telegram V3 deliveries without duplicating sent parts.",
    )
    p_qrm.add_argument("github_id", type=int, nargs="?", help="Optional specific GitHub ID.")
    p_qrm.add_argument("--limit", type=int, default=20)
    p_qf = q_sub.add_parser("failed", help="List failed and uncertain capture/delivery items.")
    p_qf.add_argument("--limit", type=int, default=50)
    p_qf.add_argument("--json", dest="cmd_json", action="store_true")

    p_doc = sub.add_parser("doctor", help="Run comprehensive system and connectivity diagnostics.")
    p_doc.add_argument("--quick", action="store_true", help="Skip live network/API probes.")
    p_doc.add_argument(
        "--browser", action="store_true", help="Run FluxCapture V3 browser diagnostics."
    )
    p_doc.add_argument("--fix", action="store_true", help="Apply safe, non-destructive repairs.")
    p_doc.add_argument(
        "--yes", action="store_true", help="Confirm cleanup of stale temp files during --fix."
    )
    p_doc.add_argument("--json", dest="cmd_json", action="store_true", help="Output JSON.")

    p_tgh = sub.add_parser(
        "test-github", help="Test GitHub API connectivity, auth, and sample search."
    )
    p_tgh.add_argument(
        "--query", default="is:public topic:cybersecurity stars:>=500", help="Sample search query."
    )
    p_tgh.add_argument("--profile", help="Optional named GitHub token profile to test.")

    p_ttg = sub.add_parser("test-telegram", help="Verify Telegram bot token and chat access.")
    p_ttg.add_argument(
        "--send", action="store_true", help="Send a short test confirmation message."
    )

    p_tsh = sub.add_parser(
        "test-screenshot", help="Verify Chromium detection and capture a test screenshot."
    )
    p_tsh.add_argument(
        "--url",
        default="https://github.com/mrdineshpathro/RepoFlux",
        help="Public GitHub repo URL.",
    )
    p_tsh.add_argument("--output", help="Optional output PNG path.")
    p_tsh.add_argument("--theme", choices=("dark", "light"), help="Override theme.")
    p_tsh.add_argument(
        "--preset",
        choices=("default", "dark", "light", "repository-header", "readme-focused"),
        help="Override screenshot framing preset.",
    )
    p_tsh.add_argument("--zoom", type=float, help="Override page zoom (0.5-2.0).")

    p_eb = sub.add_parser("enable-boot", help="Enable automatic startup on device boot.")
    p_eb.add_argument(
        "--systemd", action="store_true", help="Install a user systemd service (Linux)."
    )
    p_eb.add_argument(
        "--force-termux",
        action="store_true",
        help="Write ~/.termux/boot/repoflux even outside Termux.",
    )

    p_db = sub.add_parser("disable-boot", help="Disable automatic startup on device boot.")
    p_db.add_argument("--systemd", action="store_true", help="Remove user systemd service (Linux).")

    p_bkp = sub.add_parser(
        "backup", help="Create or list verified backup archives of database and config."
    )
    p_bkp.add_argument("backup_action", nargs="?", choices=("create", "list"), default="create")
    p_bkp.add_argument("-o", "--output", help="Destination .tar.gz path.")
    p_bkp.add_argument(
        "--full",
        action="store_true",
        help="Include saved repository folders/screenshots (same as --include-screenshots).",
    )
    p_bkp.add_argument("--database", action="store_true", help="Back up only the SQLite database.")
    p_bkp.add_argument(
        "--include-screenshots", action="store_true", help="Include saved repository folders."
    )
    p_bkp.add_argument(
        "--include-secrets",
        action="store_true",
        help="Include private .env encrypted with AES-256-GCM/Scrypt (requires cryptography + passphrase).",
    )
    p_bkp.add_argument(
        "--passphrase",
        help="Encryption passphrase for --include-secrets (or set REPOFLUX_BACKUP_PASSPHRASE; prompts if omitted).",
    )

    p_res = sub.add_parser("restore", help="Verify and restore a RepoFlux backup archive.")
    p_res.add_argument("archive", help="Path to backup .tar.gz archive.")
    p_res.add_argument(
        "--restore-secrets", action="store_true", help="Also restore .env if present in archive."
    )
    p_res.add_argument(
        "--passphrase",
        help="Decryption passphrase for encrypted config/.env.enc (or REPOFLUX_BACKUP_PASSPHRASE).",
    )
    p_res.add_argument("--yes", action="store_true", help="Skip confirmation prompt.")

    p_cln = sub.add_parser(
        "cleanup", help="Clean stale temp files, rotated logs, and old delivered screenshots."
    )
    p_cln.add_argument(
        "--retention-days", type=int, help="Delete delivered screenshots older than N days."
    )
    p_cln.add_argument(
        "--delivered", action="store_true", help="Clean old delivered screenshots beyond retention."
    )
    p_cln.add_argument(
        "--logs", action="store_true", help="Compress/prune older rotated log files."
    )
    p_cln.add_argument(
        "--temp",
        "--temp-only",
        dest="temp_only",
        action="store_true",
        help="Only remove stale temporary files.",
    )
    p_cln.add_argument(
        "--include-favorites",
        action="store_true",
        help="Allow deleting delivered screenshots of favorited repos.",
    )
    p_cln.add_argument("--dry-run", action="store_true", help="Preview what would be removed.")
    p_cln.add_argument(
        "--export-zip", help="Optional path to export stored repositories as ZIP before cleanup."
    )
    p_cln.add_argument("--yes", action="store_true", help="Skip confirmation prompt.")

    # --- v1.1.0 commands ---
    p_mode = sub.add_parser("mode", help="View or switch adaptive scheduler mode.")
    p_mode.add_argument(
        "mode_name",
        nargs="?",
        choices=("eco", "balanced", "active", "turbo", "custom"),
        help="Scheduler mode (eco=12h, balanced=6h, active=3h, turbo=1h, custom).",
    )

    p_rank = sub.add_parser("rank", help="Display top-ranked repositories by ViralScore.")
    p_rank.add_argument("--limit", type=int, default=20)
    p_rank.add_argument("--category", help="Filter by category ID.")
    p_rank.add_argument("--min-score", type=float, help="Minimum ViralScore (0-100).")
    p_rank.add_argument("--json", dest="cmd_json", action="store_true")

    p_tr = sub.add_parser("trending", help="Run a live trending discovery preview (no delivery).")
    p_tr.add_argument("--window", choices=("6h", "12h", "24h", "48h", "7d", "30d"), default="24h")
    p_tr.add_argument("--limit", type=int, default=15)
    p_tr.add_argument("--json", dest="cmd_json", action="store_true")

    p_hg = sub.add_parser("hidden-gems", help="Discover or list high-potential hidden gem repos.")
    p_hg.add_argument(
        "--live", action="store_true", help="Query GitHub API live (otherwise show stored gems)."
    )
    p_hg.add_argument("--limit", type=int, default=15)
    p_hg.add_argument("--json", dest="cmd_json", action="store_true")

    p_wl = sub.add_parser("watchlist", help="Manage and scan GitHub watchlists.")
    wl_sub = p_wl.add_subparsers(dest="wl_action")
    wl_sub.add_parser("list", help="List watchlist entries.").add_argument(
        "--json", dest="cmd_json", action="store_true"
    )
    p_wla = wl_sub.add_parser(
        "add", help="Add a developer, organization, repository, topic, or keyword."
    )
    p_wla.add_argument("type", help="developer | organization | repository | topic | keyword")
    p_wla.add_argument("target", help="Target username, org, owner/repo, topic, or keyword.")
    p_wla.add_argument("--releases", action="store_true", help="Opt in to release notifications.")
    p_wla.add_argument("--updates", action="store_true", help="Notify on repository pushes.")
    p_wla.add_argument("--star-threshold", type=int, help="Star growth alert threshold.")
    p_wla.add_argument("--notes", help="Optional note.")
    p_wlr = wl_sub.add_parser("remove", help="Remove a watchlist entry.")
    p_wlr.add_argument("type")
    p_wlr.add_argument("target")
    p_wls = wl_sub.add_parser("scan", help="Scan enabled watchlist entries now.")
    p_wls.add_argument("--dry-run", action="store_true")
    p_wls.add_argument("--json", dest="cmd_json", action="store_true")
    p_wle = wl_sub.add_parser("events", help="List recent watchlist events.")
    p_wle.add_argument("--limit", type=int, default=25)
    p_wle.add_argument("--json", dest="cmd_json", action="store_true")

    p_fav = sub.add_parser("favorites", help="Manage favorite repositories.")
    fav_sub = p_fav.add_subparsers(dest="fav_action")
    fav_sub.add_parser("list", help="List saved favorites.").add_argument(
        "--json", dest="cmd_json", action="store_true"
    )
    p_fava = fav_sub.add_parser(
        "add", help="Save a repository (owner/repo or github_id) to favorites."
    )
    p_fava.add_argument("target")
    p_fava.add_argument("--note", help="Optional note.")
    p_favr = fav_sub.add_parser("remove", help="Remove a repository from favorites.")
    p_favr.add_argument("target")

    p_blk = sub.add_parser("blocklist", help="Manage quality-filter blocklist and allowlist.")
    blk_sub = p_blk.add_subparsers(dest="blk_action")
    p_blkl = blk_sub.add_parser("list", help="List blocklist/allowlist entries.")
    p_blkl.add_argument("--kind", choices=("block", "allow"))
    p_blkl.add_argument("--json", dest="cmd_json", action="store_true")
    p_blka = blk_sub.add_parser(
        "add",
        help="Add an entry (username, organization, repository, github_id, topic, keyword, language).",
    )
    p_blka.add_argument("type")
    p_blka.add_argument("value")
    p_blka.add_argument(
        "--allow", action="store_true", help="Add to allowlist instead of blocklist."
    )
    p_blka.add_argument("--reason", help="Optional reason.")
    p_blkr = blk_sub.add_parser("remove", help="Remove an entry.")
    p_blkr.add_argument("type")
    p_blkr.add_argument("value")
    p_blkr.add_argument("--allow", action="store_true")

    p_hist = sub.add_parser("history", help="View discovery and delivery history.")
    p_hist.add_argument("--today", action="store_true", help="Limit to last 24 hours.")
    p_hist.add_argument("--week", action="store_true", help="Limit to last 7 days.")
    p_hist.add_argument("--status", choices=("delivered", "pending", "failed", "uncertain"))
    p_hist.add_argument("--limit", type=int, default=50)
    p_hist.add_argument("--json", dest="cmd_json", action="store_true")

    p_src = sub.add_parser("search", help="Search stored repository history.")
    p_src.add_argument("query", nargs="?", help="Text to match in name, description, or topics.")
    p_src.add_argument("--owner", help="Filter by developer/organization login.")
    p_src.add_argument("--category", help="Filter by category ID.")
    p_src.add_argument("--min-stars", type=int)
    p_src.add_argument("--min-viral-score", type=float)
    p_src.add_argument("--status", choices=("delivered", "pending", "failed", "uncertain"))
    p_src.add_argument("--limit", type=int, default=50)
    p_src.add_argument("--json", dest="cmd_json", action="store_true")

    p_exp = sub.add_parser("export", help="Export local repository history to CSV or JSON.")
    p_exp.add_argument("--format", choices=("json", "csv"), default="json")
    p_exp.add_argument(
        "-o", "--output", help="Destination file path (prints to stdout if omitted)."
    )
    p_exp.add_argument("--category")
    p_exp.add_argument("--owner")
    p_exp.add_argument("--min-stars", type=int)
    p_exp.add_argument("--min-viral-score", type=float)
    p_exp.add_argument("--status", choices=("delivered", "pending", "failed", "uncertain"))
    p_exp.add_argument("--limit", type=int, default=1000)

    p_hlth = sub.add_parser("health", help="Run FluxGuard health check and view recent incidents.")
    p_hlth.add_argument("--deep", action="store_true", help="Include live GitHub/Telegram probes.")
    p_hlth.add_argument(
        "--recover", action="store_true", help="Attempt safe bounded recovery actions."
    )
    p_hlth.add_argument("--json", dest="cmd_json", action="store_true")

    p_stg = sub.add_parser("storage", help="Display detailed local storage usage.")
    p_stg.add_argument("--json", dest="cmd_json", action="store_true")

    p_gh = sub.add_parser("github", help="Inspect and manage GitHub token profiles (no rotation).")
    gh_sub = p_gh.add_subparsers(dest="gh_action")
    gh_sub.add_parser(
        "status", help="Show configured GitHub profiles and live quota."
    ).add_argument("--json", dest="cmd_json", action="store_true")
    p_ght = gh_sub.add_parser("test", help="Test a GitHub token profile.")
    p_ght.add_argument("--profile", help="Profile name (default: active profile).")
    p_ght.add_argument("--json", dest="cmd_json", action="store_true")
    p_ghu = gh_sub.add_parser(
        "token-update", help="Store or update a GitHub token via hidden prompt."
    )
    p_ghu.add_argument("--profile", default="default", help="Profile name (default: default).")
    p_ghu.add_argument("--activate", action="store_true", help="Set this profile as active.")

    p_uh = sub.add_parser(
        "update-history", help="Show recorded software update and rollback events."
    )
    p_uh.add_argument("--limit", type=int, default=25)
    p_uh.add_argument("--json", dest="cmd_json", action="store_true")

    p_cu = sub.add_parser("check-update", help="Check official GitHub Releases for updates.")
    p_cu.add_argument("--channel", choices=("stable", "beta"), help="Release channel override.")
    p_cu.add_argument("--json", dest="cmd_json", action="store_true", help="Output JSON.")

    p_upd = sub.add_parser("update", help="Download, verify, and apply a newer RepoFlux release.")
    p_upd.add_argument(
        "--check", action="store_true", help="Only check availability without installing."
    )
    p_upd.add_argument("--channel", choices=("stable", "beta"), help="Release channel override.")
    p_upd.add_argument("--trusted-key", help="Path to trusted release signing public key.")
    p_upd.add_argument(
        "--allow-unsigned",
        action="store_true",
        help="Allow SHA-256 checksum-only install when no signature key is configured (less secure).",
    )
    p_upd.add_argument("--yes", action="store_true", help="Skip confirmation prompt.")

    p_rb = sub.add_parser("rollback", help="Roll back to the previous staged RepoFlux release.")
    p_rb.add_argument(
        "--restore-backup",
        action="store_true",
        help="Also restore the pre-update DB/config backup.",
    )
    p_rb.add_argument("--yes", action="store_true", help="Skip confirmation prompt.")

    p_cap = sub.add_parser(
        "capture",
        help="Capture a GitHub repository via FluxCapture V3 (local-only by default; pass --send for Telegram).",
    )
    p_cap.add_argument(
        "--url", help="Public GitHub repository URL to capture (omit to process queue)."
    )
    cap_mode_grp = p_cap.add_mutually_exclusive_group()
    cap_mode_grp.add_argument("--full", action="store_const", const="full", dest="cap_mode")
    cap_mode_grp.add_argument("--vertical", action="store_const", const="vertical", dest="cap_mode")
    cap_mode_grp.add_argument("--combined", action="store_const", const="combined", dest="cap_mode")
    cap_mode_grp.add_argument("--readme", action="store_const", const="readme", dest="cap_mode")
    cap_mode_grp.add_argument("--extended", action="store_const", const="extended", dest="cap_mode")
    p_cap.add_argument("--theme", choices=("dark", "light"), help="Override page theme.")
    p_cap.add_argument(
        "--extra",
        nargs="+",
        choices=("releases", "contributors", "license", "wiki", "docs"),
        help="Extra public pages to capture when using --extended.",
    )
    p_cap.add_argument("--no-package", action="store_true", help="Skip building ZIP archive.")
    p_cap.add_argument(
        "--send", action="store_true", help="Explicitly deliver captured package to Telegram."
    )
    p_cap.add_argument(
        "--resend", action="store_true", help="Allow resending even if already delivered."
    )
    p_cap.add_argument("--json", dest="cmd_json", action="store_true", help="Output JSON.")

    p_cm = sub.add_parser("capture-mode", help="View or set the default FluxCapture V3 mode.")
    p_cm.add_argument(
        "value",
        nargs="?",
        choices=("full", "vertical", "combined", "readme", "extended"),
        help="New capture mode.",
    )
    p_cm.add_argument("--json", dest="cmd_json", action="store_true")

    p_dm = sub.add_parser(
        "delivery-mode", help="View or set the default Telegram V3 delivery mode."
    )
    p_dm.add_argument(
        "value",
        nargs="?",
        choices=("folder", "screenshots", "full", "complete", "preview"),
        help="New delivery mode.",
    )
    p_dm.add_argument("--json", dest="cmd_json", action="store_true")

    p_sc = sub.add_parser("screenshots", help="Inspect, validate, or retry captured screenshots.")
    sc_sub = p_sc.add_subparsers(dest="sc_action")
    p_scl = sc_sub.add_parser(
        "list", help="List recent capture jobs and stored screenshot folders."
    )
    p_scl.add_argument("--limit", type=int, default=20)
    p_scl.add_argument("--json", dest="cmd_json", action="store_true")
    p_scv = sc_sub.add_parser("validate", help="Validate screenshot PNG integrity in a folder.")
    p_scv.add_argument("target", nargs="?", help="Optional folder path or GitHub ID.")
    p_scv.add_argument("--json", dest="cmd_json", action="store_true")
    p_scr = sc_sub.add_parser("retry", help="Re-queue failed screenshot captures.")
    p_scr.add_argument("github_id", type=int, nargs="?")

    p_pk = sub.add_parser("packages", help="List, verify, or rebuild FluxPack ZIP archives.")
    pk_sub = p_pk.add_subparsers(dest="pk_action")
    p_pkl = pk_sub.add_parser("list", help="List recorded repository ZIP packages.")
    p_pkl.add_argument("--limit", type=int, default=20)
    p_pkl.add_argument("--json", dest="cmd_json", action="store_true")
    p_pkv = pk_sub.add_parser("verify", help="Verify ZIP integrity and SHA-256 checksums.")
    p_pkv.add_argument("target", nargs="?", help="Optional ZIP path or GitHub ID (omit for all).")
    p_pkv.add_argument("--json", dest="cmd_json", action="store_true")
    p_pkr = pk_sub.add_parser(
        "rebuild", help="Rebuild a verified ZIP archive from its repo folder."
    )
    p_pkr.add_argument("target", help="Folder name or GitHub ID.")
    p_pkr.add_argument("--json", dest="cmd_json", action="store_true")

    p_web = sub.add_parser(
        "web", help="Manage the local RepoFlux Web Dashboard server (no duplicate worker)."
    )
    web_sub = p_web.add_subparsers(dest="web_action")
    p_ws = web_sub.add_parser("start", help="Start the web dashboard server.")
    p_ws.add_argument("--host", help="Bind host (default 127.0.0.1; non-loopback requires opt-in).")
    p_ws.add_argument("--port", type=int, help="Bind port (default 8080).")
    p_ws.add_argument("--foreground", action="store_true", help="Run Uvicorn in the foreground.")
    p_ws.add_argument("--json", dest="cmd_json", action="store_true")
    p_wstp = web_sub.add_parser("stop", help="Stop the running web dashboard server.")
    p_wstp.add_argument("--json", dest="cmd_json", action="store_true")
    p_wr = web_sub.add_parser("restart", help="Restart the web dashboard server.")
    p_wr.add_argument("--host", help="Bind host override.")
    p_wr.add_argument("--port", type=int, help="Bind port override.")
    p_wr.add_argument("--json", dest="cmd_json", action="store_true")
    p_wst = web_sub.add_parser("status", help="Show web dashboard status and bind address.")
    p_wst.add_argument("--json", dest="cmd_json", action="store_true")
    web_sub.add_parser("open", help="Open the web dashboard in the default browser.")
    p_wl = web_sub.add_parser("logs", help="Display recent redacted web server logs.")
    p_wl.add_argument("--lines", "-n", type=int, default=80, help="Trailing lines to display.")
    p_wpr = web_sub.add_parser(
        "password-reset", help="Create or reset the web dashboard administrator password."
    )
    p_wpr.add_argument(
        "--username", default="admin", help="Administrator username (default: admin)."
    )
    p_wpr.add_argument(
        "--password-stdin",
        action="store_true",
        help="Read the new password from stdin (first line) instead of prompting.",
    )
    p_wen = web_sub.add_parser("enable", help="Enable the web dashboard in configuration.")
    p_wen.add_argument("--json", dest="cmd_json", action="store_true")
    p_wdis = web_sub.add_parser("disable", help="Disable the web dashboard and stop if running.")
    p_wdis.add_argument("--json", dest="cmd_json", action="store_true")
    p_wdoc = web_sub.add_parser("doctor", help="Run web dashboard readiness and security checks.")
    p_wdoc.add_argument("--json", dest="cmd_json", action="store_true")

    p_ver = sub.add_parser("version", help="Display the installed RepoFlux version.")
    p_ver.add_argument("--json", dest="cmd_json", action="store_true", help="Output JSON.")

    p_un = sub.add_parser(
        "uninstall", help="Stop RepoFlux, remove boot script, and optionally purge runtime data."
    )
    p_un.add_argument(
        "--purge-data",
        action="store_true",
        help="Delete all runtime data including DB, config, and screenshots.",
    )
    p_un.add_argument("--yes", action="store_true", help="Skip confirmation prompt.")

    return parser


def _want_json(args: argparse.Namespace) -> bool:
    return bool(getattr(args, "as_json", False) or getattr(args, "cmd_json", False))


def _want_plain(args: argparse.Namespace) -> bool:
    return bool(getattr(args, "plain", False) or getattr(args, "cmd_plain", False))


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint returning a process exit code."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    as_json = _want_json(args)
    no_color = bool(args.no_color or _want_plain(args) or as_json or os.environ.get("NO_COLOR"))

    if args.version:
        print(f"v{get_version()}")
        return EXIT_OK

    if args.command == "version":
        ver = get_version()
        if as_json:
            print(json.dumps({"name": APP_NAME, "version": ver, "edition": EDITION}))
        else:
            print(f"{APP_NAME} v{ver} — {EDITION}")
        return EXIT_OK

    from rich.console import Console

    from repoflux.banner import print_banner

    console = Console(no_color=no_color, highlight=not no_color)
    err_console = Console(stderr=True, no_color=no_color, highlight=False)

    if not args.command:
        print_banner(console, quiet=args.quiet or as_json or args.no_banner, no_color=no_color)
        parser.print_help()
        return EXIT_OK

    quiet_cmds = {"_supervise", "version", "check-update", "export"}
    should_banner = not (
        args.quiet or args.no_banner or as_json or args.command in quiet_cmds or _want_plain(args)
    )
    if should_banner:
        print_banner(console, quiet=False, no_color=no_color)

    from repoflux.backup import BackupError
    from repoflux.categories import CategoryError
    from repoflux.config import ConfigError, ConfigManager
    from repoflux.database import Database
    from repoflux.github_api import GitHubAPIError, GitHubAuthError, GitHubNetworkError
    from repoflux.logger import configure_logging
    from repoflux.security import redact_text
    from repoflux.service import ServiceError
    from repoflux.telegram_bot import TelegramAuthError, TelegramError
    from repoflux.updater import UpdateError

    cm = ConfigManager(home=args.home)
    if args.command == "setup":
        from repoflux.setup_wizard import run_setup_wizard

        try:
            run_setup_wizard(cm, console=console)
            return EXIT_OK
        except KeyboardInterrupt:
            err_console.print("\nSetup cancelled.")
            return EXIT_INTERRUPTED
        except (ConfigError, Exception) as exc:
            err_console.print(f"Setup failed: {redact_text(str(exc))}")
            return EXIT_ERROR

    try:
        cfg = cm.load(ensure_dirs=False)
    except ConfigError as exc:
        err_console.print(str(exc))
        return EXIT_USAGE

    if args.command != "uninstall":
        cfg.paths.ensure_dirs()
        cfg.categories_registry.ensure_initialized()

    configure_logging(
        cfg.paths.logs_dir if cfg.paths.logs_dir.is_dir() else None,
        level=str(cfg.logging.get("level", "INFO")),
        rotation=bool(cfg.logging.get("rotation", True)),
        max_bytes=int(cfg.logging.get("max_bytes", 5 * 1024 * 1024)),
        backup_count=int(cfg.logging.get("backup_count", 5)),
        json_format=bool(cfg.logging.get("json_format", False)),
        quiet=bool(
            args.quiet or as_json or args.command in {"status", "dashboard", "logs", "stats"}
        ),
    )

    db = Database(cfg.paths.db_file)
    try:
        if args.command != "uninstall" or cfg.paths.db_file.is_file():
            db.initialize()
        return _dispatch(args, cm, cfg, db, console, err_console, as_json, _want_plain(args))
    except KeyboardInterrupt:
        err_console.print("\nInterrupted.")
        return EXIT_INTERRUPTED
    except ConfigError as exc:
        err_console.print(str(exc))
        return EXIT_USAGE
    except (GitHubAuthError, TelegramAuthError) as exc:
        err_console.print(str(exc))
        return EXIT_AUTH
    except GitHubNetworkError as exc:
        err_console.print(str(exc))
        return EXIT_NETWORK
    except (ServiceError, BackupError, CategoryError, GitHubAPIError, TelegramError) as exc:
        err_console.print(str(exc))
        return EXIT_ERROR
    except UpdateError as exc:
        err_console.print(str(exc))
        return EXIT_UPDATE
    finally:
        db.close()


def _dispatch(
    args: argparse.Namespace,
    cm: ConfigManager,
    cfg: RepoFluxConfig,
    db: Database,
    console: Console,
    err_console: Console,
    as_json: bool,
    as_plain: bool,
) -> int:
    from datetime import timedelta

    import yaml
    from rich.table import Table

    from repoflux.backup import create_backup, list_backups, restore_backup
    from repoflux.categories import Category
    from repoflux.dashboard import render_json_status, render_plain_status, run_live_dashboard
    from repoflux.github_api import GitHubClient
    from repoflux.health import collect_status_snapshot, run_doctor
    from repoflux.scheduler import Scheduler
    from repoflux.screenshot import ScreenshotEngine, detect_browser
    from repoflux.service import ServiceManager
    from repoflux.storage import StorageManager
    from repoflux.telegram_bot import TelegramAuthError, TelegramBot
    from repoflux.updater import UpdateManager
    from repoflux.utils import format_bytes, format_local_time, to_iso, utc_now

    cmd = args.command
    svc = ServiceManager(cfg, cm, db)

    if cmd == "_supervise":
        return svc.run_supervisor(skip_initial_scan=bool(args.skip_initial_scan))

    if cmd == "start":
        if args.foreground:
            return svc.run_foreground(skip_initial_scan=bool(args.skip_initial_scan))
        pid = svc.start_background(skip_initial_scan=bool(args.skip_initial_scan))
        console.print(f"[green]RepoFlux service started (supervisor PID {pid}).[/green]")
        return EXIT_OK

    if cmd == "stop":
        stopped = svc.stop()
        console.print(
            "RepoFlux service stopped." if stopped else "RepoFlux service is not running."
        )
        return EXIT_OK

    if cmd == "restart":
        pid = svc.restart(skip_initial_scan=bool(args.skip_initial_scan))
        console.print(f"[green]RepoFlux service restarted (supervisor PID {pid}).[/green]")
        return EXIT_OK

    if cmd == "status":
        snap = collect_status_snapshot(
            cfg, db, service_status=svc.status(), check_network=bool(args.check_network)
        )
        if as_json:
            print(render_json_status(snap))
        else:
            print(render_plain_status(snap))
        return EXIT_OK

    if cmd == "dashboard":
        view = "overview"
        if getattr(args, "discovery", False):
            view = "discovery"
        elif getattr(args, "capture", False):
            view = "capture"
        elif getattr(args, "packages", False):
            view = "packages"
        elif getattr(args, "telegram", False):
            view = "telegram"
        elif getattr(args, "system", False):
            view = "system"
        elif getattr(args, "ranking", False):
            view = "ranking"
        if as_json:
            snap = collect_status_snapshot(cfg, db, service_status=svc.status(), check_network=True)
            print(render_json_status(snap))
            return EXIT_OK
        if as_plain:
            snap = collect_status_snapshot(cfg, db, service_status=svc.status(), check_network=True)
            print(render_plain_status(snap))
            return EXIT_OK
        run_live_dashboard(
            lambda check_net: collect_status_snapshot(
                cfg, db, service_status=svc.status(), check_network=check_net
            ),
            console=console,
            refresh_seconds=args.refresh,
            once=bool(args.once),
            view=view,
        )
        return EXIT_OK

    if cmd == "scan":
        sched = Scheduler(cfg, cm, db)
        if args.queue_only:
            s_ok, s_fail = sched.process_screenshot_queue()
            d_ok, d_fail, d_unc = sched.process_delivery_queue()
            out_data = {
                "screenshots_captured": s_ok,
                "screenshots_failed": s_fail,
                "delivered": d_ok,
                "delivery_failed": d_fail,
                "delivery_uncertain": d_unc,
            }
            if as_json:
                print(json.dumps(out_data, indent=2))
            else:
                console.print(
                    f"Queue drained: screenshots={s_ok} (failed={s_fail}), "
                    f"delivered={d_ok} (failed={d_fail}, uncertain={d_unc})."
                )
            return EXIT_OK if (s_fail == 0 and d_fail == 0) else EXIT_ERROR

        summary = sched.run_scan(
            trigger="manual",
            dry_run=bool(args.dry_run),
            capture=not bool(args.no_screenshot),
            deliver=not bool(args.no_deliver),
            max_repositories=args.limit,
        )
        if as_json:
            print(json.dumps(summary.__dict__, indent=2))
        else:
            console.print(
                f"Scan {summary.status}: discovered={summary.discovered}, "
                f"duplicates_skipped={summary.duplicates_skipped}, selected={summary.selected}, "
                f"screenshots={summary.screenshots_captured}, delivered={summary.delivered}, "
                f"uncertain={summary.delivery_uncertain}"
            )
            if summary.selected_repos:
                tbl = Table(title="Selected Repositories", header_style="bold cyan")
                tbl.add_column("Repository")
                tbl.add_column("Stars", justify="right")
                tbl.add_column("Score", justify="right")
                tbl.add_column("Category")
                for item in summary.selected_repos:
                    tbl.add_row(
                        item["full_name"],
                        str(item["stars"]),
                        f"{item['score']:.1f}",
                        item["category"],
                    )
                console.print(tbl)
            for err in summary.errors:
                err_console.print(f"Warning: {err}")
        if summary.status == "offline":
            return EXIT_NETWORK
        return EXIT_OK if summary.status in {"completed", "partial"} else EXIT_ERROR

    if cmd == "pause":
        db.set_state("paused", "true")
        console.print("Scheduled repository discovery paused.")
        return EXIT_OK

    if cmd == "resume":
        db.set_state("paused", "false")
        console.print("Scheduled repository discovery resumed.")
        return EXIT_OK

    if cmd == "logs":
        from repoflux.security import redact_text

        name_map = {"main": "repoflux.log", "service": "service.log", "boot": "boot.log"}
        log_path = cfg.paths.logs_dir / name_map[args.file]
        if not log_path.is_file():
            console.print(f"Log file does not exist yet: {log_path}")
            return EXIT_OK
        with log_path.open("r", encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()
            for line in lines[-max(1, int(args.lines)) :]:
                sys.stdout.write(redact_text(line))
            sys.stdout.flush()
            if args.follow:
                try:
                    while True:
                        line = fh.readline()
                        if line:
                            sys.stdout.write(redact_text(line))
                            sys.stdout.flush()
                        else:
                            time.sleep(0.5)
                except KeyboardInterrupt:
                    pass
        return EXIT_OK

    if cmd == "stats":
        stats = db.get_stats()
        usage = StorageManager(cfg, db).get_usage()
        payload = {"stats": stats, "storage_bytes": usage["total_bytes"]}
        if as_json:
            print(json.dumps(payload, indent=2))
            return EXIT_OK
        tbl = Table(title="RepoFlux Statistics", header_style="bold magenta")
        tbl.add_column("Metric", style="cyan")
        tbl.add_column("Value", justify="right")
        for k, v in stats.items():
            tbl.add_row(k.replace("_", " ").title(), str(v))
        tbl.add_row("Total Storage", format_bytes(usage["total_bytes"]))
        console.print(tbl)
        return EXIT_OK

    if cmd == "config":
        action = args.config_action or "show"
        if action == "path":
            print(f"home: {cfg.paths.home}")
            print(f"config: {cfg.paths.config_file}")
            print(f"env: {cfg.paths.env_file}")
            print(f"categories: {cfg.paths.categories_file}")
            print(f"database: {cfg.paths.db_file}")
            print(f"repositories: {cfg.paths.repositories_dir}")
            return EXIT_OK
        if action == "validate":
            cm.load()
            console.print("[green]Configuration is valid.[/green]")
            return EXIT_OK
        if action == "show":
            safe = cfg.to_safe_dict()
            if as_json:
                print(json.dumps(safe, indent=2))
            else:
                print(yaml.safe_dump(safe, sort_keys=False))
            return EXIT_OK
        if action == "get":
            val = cm.get_value(args.key)
            print(json.dumps(val) if as_json else val)
            return EXIT_OK
        if action == "set":
            val = cm.set_value(args.key, args.value)
            console.print(f"[green]Updated {args.key} = {val!r}[/green]")
            return EXIT_OK

    if cmd == "categories":
        reg = cfg.categories_registry
        action = args.cat_action or "list"
        if action == "list":
            cats = reg.load()
            if as_json:
                print(json.dumps([c.to_dict() for c in cats], indent=2))
                return EXIT_OK
            tbl = Table(title="Discovery Categories", header_style="bold cyan")
            tbl.add_column("ID")
            tbl.add_column("Name")
            tbl.add_column("Enabled")
            tbl.add_column("Mode")
            tbl.add_column("Topics")
            for c in cats:
                tbl.add_row(
                    c.id,
                    c.name,
                    "[green]yes[/green]" if c.enabled else "[dim]no[/dim]",
                    c.mode,
                    ", ".join(c.topics[:4]),
                )
            console.print(tbl)
            return EXIT_OK
        if action == "enable":
            c = reg.set_enabled(args.id, True)
            console.print(f"Enabled category '{c.id}'.")
            return EXIT_OK
        if action == "disable":
            c = reg.set_enabled(args.id, False)
            console.print(f"Disabled category '{c.id}'.")
            return EXIT_OK
        if action == "add":
            cat = Category.from_dict(
                {
                    "id": args.id,
                    "name": args.name,
                    "description": args.description,
                    "topics": args.topics,
                    "keywords": args.keywords,
                    "languages": args.languages,
                    "weight": args.weight,
                    "min_stars": args.min_stars,
                    "enabled": True,
                }
            )
            reg.add(cat)
            console.print(f"[green]Added category '{cat.id}'.[/green]")
            return EXIT_OK
        if action == "remove":
            if not _confirm(f"Remove category '{args.id}'?", yes=bool(args.yes)):
                return EXIT_OK
            reg.remove(args.id)
            console.print(f"Removed category '{args.id}'.")
            return EXIT_OK
        if action == "reset":
            if not _confirm("Reset all categories to defaults?", yes=bool(args.yes)):
                return EXIT_OK
            reg.reset()
            console.print("Categories reset to defaults.")
            return EXIT_OK

    if cmd == "queue":
        from repoflux.security import redact_text

        action = args.queue_action or "list"
        if action == "list":
            items = db.list_queue(
                task_type=getattr(args, "task_type", None), limit=getattr(args, "limit", 50)
            )
            if as_json:
                print(json.dumps(items, indent=2))
                return EXIT_OK
            if not items:
                console.print("Queue is empty.")
                return EXIT_OK
            tz = cfg.application.get("timezone", "UTC")
            tbl = Table(title="Task Queue", header_style="bold cyan")
            tbl.add_column("GitHub ID", justify="right")
            tbl.add_column("Repository")
            tbl.add_column("Type")
            tbl.add_column("Status")
            tbl.add_column("Attempts", justify="right")
            tbl.add_column("Next Run")
            tbl.add_column("Last Error")
            for item in items:
                tbl.add_row(
                    str(item["github_id"]),
                    str(item["full_name"]),
                    str(item["task_type"]),
                    str(item["status"]),
                    f"{item['attempts']}/{item['max_attempts']}",
                    format_local_time(item.get("next_run_at"), tz),
                    redact_text(str(item.get("last_error") or ""))[:60],
                )
            console.print(tbl)
            return EXIT_OK
        if action == "retry":
            count = db.retry_failed_tasks(args.github_id)
            console.print(f"Re-queued {count} failed task(s).")
            return EXIT_OK
        if action == "resolve":
            ok = db.resolve_uncertain_delivery(args.github_id, args.status)
            if not ok:
                err_console.print(f"No delivery task found for GitHub ID {args.github_id}.")
                return EXIT_ERROR
            console.print(f"Resolved delivery for {args.github_id} as '{args.status}'.")
            return EXIT_OK
        if action == "clear-failed":
            if not _confirm("Clear all failed tasks from the queue?", yes=bool(args.yes)):
                return EXIT_OK
            removed = db.clear_failed_tasks()
            console.print(f"Cleared {removed} failed task(s).")
            return EXIT_OK
        if action == "failed":
            from repoflux.delivery.delivery_queue import DeliveryQueueManager

            items = DeliveryQueueManager(cfg, db).list_failed(limit=getattr(args, "limit", 50))
            if as_json:
                print(json.dumps(items, indent=2))
                return EXIT_OK
            if not items:
                console.print("No failed or uncertain items.")
                return EXIT_OK
            tbl = Table(title="Failed / Uncertain Items", header_style="bold cyan")
            tbl.add_column("GitHub ID", justify="right")
            tbl.add_column("Repository")
            tbl.add_column("Stage")
            tbl.add_column("Last Error")
            for it in items:
                tbl.add_row(
                    str(it["github_id"]),
                    str(it["full_name"]),
                    str(it.get("pipeline_stage") or it.get("delivery_status") or ""),
                    redact_text(str(it.get("last_error") or ""))[:70],
                )
            console.print(tbl)
            return EXIT_OK
        if action == "resume":
            from repoflux.delivery.delivery_queue import DeliveryQueueManager

            tok = cfg.credentials.telegram_bot_token
            chat_id = cfg.credentials.telegram_chat_id.strip()
            if not tok or not chat_id:
                err_console.print("Telegram credentials not configured; cannot resume deliveries.")
                return EXIT_AUTH
            qm = DeliveryQueueManager(cfg, db)
            with TelegramBot(tok, timeout_seconds=int(cfg.telegram["timeout_seconds"])) as bot:
                if getattr(args, "github_id", None) is not None:
                    res = qm.resume_one(int(args.github_id), bot, chat_id=chat_id)
                    if as_json:
                        print(json.dumps(res.to_dict(), indent=2))
                    else:
                        console.print(
                            f"Resume {args.github_id}: {'OK' if res.success else 'FAILED'} "
                            f"(sent={len(res.sent_components)} skipped={len(res.skipped_already_sent)})"
                        )
                    return EXIT_OK if res.success else EXIT_ERROR
                outcomes = qm.resume_all(bot, limit=getattr(args, "limit", 20), chat_id=chat_id)
            if as_json:
                print(json.dumps(outcomes, indent=2))
            else:
                ok_cnt = sum(1 for o in outcomes if o.get("success"))
                console.print(f"Resumed {ok_cnt}/{len(outcomes)} repository delivery/deliveries.")
            return EXIT_OK

    if cmd == "doctor":
        if getattr(args, "browser", False):
            from repoflux.capture.browser import diagnose_browser

            diag = diagnose_browser(cfg, probe_remote=not bool(args.quick))
            if as_json:
                print(json.dumps(diag, indent=2))
            else:
                tbl = Table(title="FluxCapture V3 Browser Diagnostics", header_style="bold cyan")
                tbl.add_column("Property", style="bold cyan")
                tbl.add_column("Value")
                tbl.add_row("Ready", "YES" if diag["ready"] else "NO")
                tbl.add_row("Backend", str(diag["backend_configured"]))
                tbl.add_row("Capture mode", str(diag["capture_mode"]))
                tbl.add_row("Local executable", str(diag["local_executable"] or "not found"))
                tbl.add_row("Local version", str(diag["local_version"] or "N/A"))
                tbl.add_row(
                    "Remote Chromium", f"{diag['remote_status']} ({diag['remote_detail'] or '-'})"
                )
                tbl.add_row(
                    "Pillow installed",
                    "yes" if diag["pillow_installed"] else "no (stdlib PNG fallback)",
                )
                for h in diag.get("hints", []):
                    tbl.add_row("Hint", str(h))
                console.print(tbl)
            return EXIT_OK if diag["ready"] else EXIT_BROWSER
        if getattr(args, "fix", False):
            from repoflux.fluxguard import FluxGuard

            if not _confirm(
                "Run safe non-destructive FluxGuard repairs (permissions, stale PIDs/tasks, cache)?",
                yes=bool(args.yes),
            ):
                return EXIT_OK
            fg = FluxGuard(cfg, db)
            actions = fg.run_safe_fixes(yes=bool(args.yes))
            if as_json:
                print(json.dumps({"fixes": actions}, indent=2))
            else:
                for act in actions:
                    console.print(f"[{act['status'].upper()}] {act['action']}")
            return EXIT_OK
        report = run_doctor(cfg, db, deep=not bool(args.quick), service_status=svc.status())
        if as_json:
            print(json.dumps(report, indent=2))
        else:
            tbl = Table(title=f"RepoFlux Doctor — v{report['version']}", header_style="bold cyan")
            tbl.add_column("Check")
            tbl.add_column("Status", width=8)
            tbl.add_column("Details")
            style_map = {"ok": "bold green", "warn": "bold yellow", "fail": "bold red"}
            for chk in report["checks"]:
                st = chk["status"]
                tbl.add_row(
                    chk["name"], f"[{style_map[st]}]{st.upper()}[/{style_map[st]}]", chk["message"]
                )
            console.print(tbl)
        return EXIT_OK if report["overall"] != "fail" else EXIT_ERROR

    if cmd == "test-github":
        prof = getattr(args, "profile", None) or str(cfg.github.get("active_profile", "default"))
        tok = cfg.credentials.get_github_token(prof)
        with GitHubClient(
            token=tok,
            base_url=cfg.github["api_base_url"],
            db=db,
            timeout_seconds=int(cfg.github["timeout_seconds"]),
        ) as gh:
            auth = gh.verify_authentication()
            items = gh.search_repositories(args.query, per_page=3, max_pages=1)
        payload = {
            "auth": auth,
            "sample_count": len(items),
            "samples": [i.get("full_name") for i in items],
        }
        if as_json:
            print(json.dumps(payload, indent=2))
        else:
            status = (
                f"authenticated ({auth['login'] or auth['token_type']})"
                if auth["authenticated"]
                else "unauthenticated"
            )
            console.print(
                f"[green]✓ GitHub API OK[/green] ({status}) — "
                f"core {auth['core_remaining']}/{auth['core_limit']}, "
                f"search {auth['search_remaining']}/{auth['search_limit']}"
            )
            console.print(
                f"Sample query returned {len(items)} repositories: {', '.join(payload['samples'])}"
            )
        return EXIT_OK

    if cmd == "test-telegram":
        if not cfg.credentials.telegram_bot_token:
            raise TelegramAuthError("TELEGRAM_BOT_TOKEN is not configured. Run `repoflux setup`.")
        with TelegramBot(cfg.credentials.telegram_bot_token, timeout_seconds=20) as bot:
            res = bot.test_connection(
                cfg.credentials.telegram_chat_id or None, send_probe=bool(args.send)
            )
        if as_json:
            print(json.dumps(res, indent=2))
        else:
            console.print(f"[green]✓ Telegram bot @{res['bot_username']} verified.[/green]")
            if res["chat_verified"]:
                console.print(
                    f"[green]✓ Authorized chat verified (type: {res['chat_type']}).[/green]"
                )
            else:
                console.print("[yellow]TELEGRAM_CHAT_ID is not configured yet.[/yellow]")
            if res["probe_sent"]:
                console.print(
                    f"[green]✓ Test message sent (message_id={res.get('probe_message_id')}).[/green]"
                )
        return EXIT_OK

    if cmd == "test-screenshot":
        info = detect_browser(cfg.screenshot.get("browser_executable"))
        if info.found:
            console.print(f"Detected browser: {info.version} ({info.executable})")
        elif cfg.screenshot.get("remote_url"):
            console.print(f"Using remote Chromium backend: {cfg.screenshot['remote_url']}")
        else:
            err_console.print(
                "No compatible Chromium browser detected. Install Chromium "
                "(Termux: `pkg install x11-repo && pkg install chromium`; "
                "Kali/Debian: `sudo apt install chromium`) or configure screenshot.remote_url."
            )
            return EXIT_BROWSER
        out_path = (
            Path(args.output).expanduser().resolve()
            if args.output
            else cfg.paths.tmp_dir / "test-screenshot.png"
        )
        engine = ScreenshotEngine(cfg)
        try:
            res = engine.capture(
                args.url,
                out_path,
                theme=args.theme,
                preset=getattr(args, "preset", None),
                zoom=getattr(args, "zoom", None),
            )
        finally:
            engine.close()
        if not res.success:
            err_console.print(f"Screenshot test failed: {res.error}")
            return EXIT_BROWSER
        console.print(
            f"[green]✓ Screenshot saved[/green]: {res.path} "
            f"({res.width}x{res.height}, {format_bytes(res.size_bytes)}, backend={res.backend})"
        )
        return EXIT_OK

    if cmd == "enable-boot":
        path = svc.enable_boot(use_systemd=bool(args.systemd), force_termux=bool(args.force_termux))
        console.print(f"[green]Boot integration enabled: {path}[/green]")
        return EXIT_OK

    if cmd == "disable-boot":
        removed = svc.disable_boot(use_systemd=bool(args.systemd))
        if removed:
            console.print("Removed boot integration: " + ", ".join(str(p) for p in removed))
        else:
            console.print("Boot integration was not enabled.")
        return EXIT_OK

    if cmd == "backup":
        if getattr(args, "backup_action", "create") == "list":
            items = list_backups(cfg)
            if as_json:
                print(json.dumps(items, indent=2))
            elif not items:
                console.print("No local backups found.")
            else:
                tbl = Table(title="Local Backups", header_style="bold cyan")
                tbl.add_column("File")
                tbl.add_column("Size", justify="right")
                tbl.add_column("SHA256")
                for it in items:
                    tbl.add_row(
                        it["name"],
                        format_bytes(it["size_bytes"]),
                        "yes" if it["has_sha256"] else "no",
                    )
                console.print(tbl)
            return EXIT_OK

        inc_secrets = bool(args.include_secrets)
        passphrase = getattr(args, "passphrase", None) or os.environ.get(
            "REPOFLUX_BACKUP_PASSPHRASE"
        )
        if inc_secrets and not passphrase:
            p1 = getpass.getpass("Enter backup encryption passphrase (min 8 chars): ")
            p2 = getpass.getpass("Confirm passphrase: ")
            if p1 != p2:
                err_console.print("Passphrases do not match.")
                return EXIT_ERROR
            passphrase = p1

        res = create_backup(
            cfg,
            db,
            output_path=args.output,
            include_screenshots=bool(args.include_screenshots or getattr(args, "full", False)),
            include_secrets=inc_secrets,
            database_only=bool(getattr(args, "database", False)),
            passphrase=passphrase,
        )
        if as_json:
            print(
                json.dumps(
                    {
                        "archive_path": str(res.archive_path),
                        "size_bytes": res.size_bytes,
                        "files_included": res.files_included,
                        "includes_secrets": res.includes_secrets,
                        "includes_screenshots": res.includes_screenshots,
                        "sha256": res.sha256,
                    },
                    indent=2,
                )
            )
        else:
            console.print(
                f"[green]✓ Backup created[/green]: {res.archive_path} "
                f"({format_bytes(res.size_bytes)}, {res.files_included} files, sha256={res.sha256[:16]}…)"
            )
            if res.includes_secrets:
                console.print(
                    "[yellow]Note: config/.env is stored encrypted (AES-256-GCM/Scrypt) inside this archive.[/yellow]"
                )
        return EXIT_OK

    if cmd == "restore":
        if not _confirm(f"Restore RepoFlux data from '{args.archive}'?", yes=bool(args.yes)):
            return EXIT_OK
        passphrase = getattr(args, "passphrase", None) or os.environ.get(
            "REPOFLUX_BACKUP_PASSPHRASE"
        )
        if args.restore_secrets and not passphrase and sys.stdin.isatty():
            passphrase = (
                getpass.getpass("Enter backup decryption passphrase (leave blank for legacy): ")
                or None
            )
        was_running = svc.get_running_pid() is not None
        if was_running:
            svc.stop()
        res = restore_backup(
            args.archive,
            cfg,
            cm,
            db,
            restore_secrets=bool(args.restore_secrets),
            passphrase=passphrase,
        )
        console.print(f"[green]✓ Restore complete[/green] (from {res['restored_from']}).")
        if res.get("safety_backup"):
            console.print(f"Safety backup saved at: {res['safety_backup']}")
        if was_running:
            svc.start_background(skip_initial_scan=True)
            console.print("Service restarted.")
        return EXIT_OK

    if cmd == "cleanup":
        storage = StorageManager(cfg, db)
        if args.export_zip:
            zpath, zcount = storage.export_zip(args.export_zip)
            console.print(f"[green]Exported {zcount} file(s) to {zpath}.[/green]")
        only_logs = bool(getattr(args, "logs", False))
        only_delivered = bool(getattr(args, "delivered", False))
        only_temp = bool(args.temp_only)
        if only_logs and not only_delivered and not only_temp:
            if not args.dry_run:
                storage.compress_archived_logs()
            cnt, freed = storage.cleanup_logs(dry_run=bool(args.dry_run))
            console.print(
                f"Log cleanup ({'dry-run' if args.dry_run else 'done'}): {cnt} archive(s), {format_bytes(freed)}."
            )
            return EXIT_OK
        if only_temp and not only_delivered and not only_logs:
            cnt, freed = storage.cleanup_temp_files(dry_run=bool(args.dry_run))
            console.print(
                f"Temp cleanup ({'dry-run' if args.dry_run else 'done'}): {cnt} item(s), {format_bytes(freed)}."
            )
            return EXIT_OK
        if not args.dry_run and not _confirm(
            "Delete old *delivered* screenshots beyond retention? (Unsent files, favorites, and duplicate history are preserved.)",
            yes=bool(args.yes),
        ):
            return EXIT_OK
        res = storage.cleanup_old_screenshots(
            retention_days=args.retention_days,
            dry_run=bool(args.dry_run),
            include_favorites=bool(getattr(args, "include_favorites", False)),
        )
        mode = "Dry-run" if res.dry_run else "Cleanup complete"
        console.print(
            f"{mode}: screenshots_removed={res.screenshots_removed} ({format_bytes(res.bytes_freed)}), "
            f"temp_removed={res.temp_items_removed} ({format_bytes(res.temp_bytes_freed)}), "
            f"protected/skipped={res.skipped_unsent}."
        )
        return EXIT_OK

    if cmd == "check-update":
        updater = UpdateManager(cfg, cm, db)
        res = updater.check_for_update(channel=args.channel)
        if as_json:
            print(json.dumps(res.to_dict(), indent=2))
        elif res.error:
            err_console.print(f"Update check failed: {res.error}")
            return EXIT_UPDATE
        elif res.update_available:
            console.print(
                f"[bold yellow]Update available:[/bold yellow] v{res.latest_version} "
                f"(installed v{res.current_version}, channel={res.channel})"
            )
            if res.release_notes:
                console.print("\nRelease notes:\n" + res.release_notes[:1200])
            console.print("\nRun `repoflux update` to verify and install.")
        else:
            console.print(
                f"[green]{APP_NAME} v{res.current_version} is up to date ({res.channel} channel).[/green]"
            )
        return EXIT_OK if not res.error else EXIT_UPDATE

    if cmd == "update":
        updater = UpdateManager(cfg, cm, db)
        if args.check:
            res = updater.check_for_update(channel=args.channel)
            if as_json:
                print(json.dumps(res.to_dict(), indent=2))
            elif res.update_available:
                console.print(
                    f"Update available: v{res.latest_version} (installed v{res.current_version})."
                )
            elif res.error:
                err_console.print(res.error)
                return EXIT_UPDATE
            else:
                console.print(f"Up to date (v{res.current_version}).")
            return EXIT_OK
        if not _confirm(
            "Download, verify, and install the latest RepoFlux release?", yes=bool(args.yes)
        ):
            return EXIT_OK
        if args.allow_unsigned:
            err_console.print(
                "Warning: --allow-unsigned skips detached signature verification (SHA-256 still enforced)."
            )
        was_running = svc.get_running_pid() is not None
        if was_running:
            svc.stop()
        res = updater.apply_update(
            channel=args.channel,
            allow_unsigned=bool(args.allow_unsigned),
            trusted_key_path=args.trusted_key,
        )
        console.print(f"[green]{res.message}[/green]")
        if res.backup_path:
            console.print(f"Pre-update backup: {res.backup_path}")
        if was_running:
            svc.start_background(skip_initial_scan=True)
        return EXIT_OK

    if cmd == "rollback":
        if not _confirm("Roll back RepoFlux to the previous staged release?", yes=bool(args.yes)):
            return EXIT_OK
        updater = UpdateManager(cfg, cm, db)
        res = updater.rollback(restore_data_backup=bool(args.restore_backup))
        console.print(f"[green]{res.message}[/green]")
        return EXIT_OK

    if cmd == "uninstall":
        prompt = (
            f"Uninstall RepoFlux AND permanently delete ALL data in {cfg.paths.home}?"
            if args.purge_data
            else "Stop RepoFlux service and remove boot integration? (Runtime data will be preserved.)"
        )
        if not _confirm(prompt, yes=bool(args.yes)):
            return EXIT_OK
        svc.stop()
        import contextlib

        with contextlib.suppress(Exception):
            from repoflux.web.server import WebServiceManager

            WebServiceManager(cfg, cm, db).stop()
        svc.disable_boot(use_systemd=False)
        svc.disable_boot(use_systemd=True)
        db.close()
        if args.purge_data and cfg.paths.home.is_dir():
            shutil.rmtree(cfg.paths.home)
            console.print(f"Removed runtime directory: {cfg.paths.home}")
        else:
            console.print(
                f"Service stopped and boot integration removed. Runtime data preserved at {cfg.paths.home}."
            )
            console.print(
                "To remove the CLI package itself, run `bash scripts/uninstall.sh` or `pip uninstall repoflux`."
            )
        return EXIT_OK

    if cmd == "mode":
        if not args.mode_name:
            console.print(
                f"Current mode: [bold cyan]{cfg.discovery.get('mode', 'balanced')}[/bold cyan] "
                f"(interval={cfg.discovery['scan_interval_seconds']}s)"
            )
            return EXIT_OK
        updated = cm.set_mode(args.mode_name)
        console.print(
            f"[green]✓ Scheduler mode set to {updated.discovery['mode']}[/green] "
            f"(interval={updated.discovery['scan_interval_seconds']}s)."
        )
        return EXIT_OK

    if cmd == "rank":
        rows = db.search_repositories(
            category=args.category,
            min_viral_score=args.min_score,
            order_by="viral_score",
            limit=args.limit,
        )
        if as_json:
            print(json.dumps(rows, indent=2))
            return EXIT_OK
        if not rows:
            console.print("No ranked repositories found yet. Run `repoflux scan` first.")
            return EXIT_OK
        tbl = Table(title="ViralScore Rankings", header_style="bold cyan")
        tbl.add_column("Repository")
        tbl.add_column("Stars", justify="right")
        tbl.add_column("ViralScore", justify="right")
        tbl.add_column("Tier")
        tbl.add_column("Velocity")
        tbl.add_column("Category")
        for r in rows:
            vs = f"{float(r['viral_score']):.1f}" if r.get("viral_score") is not None else "N/A"
            vel = (
                f"+{float(r['stars_per_day_measured']):.1f}/d"
                if r.get("stars_per_day_measured") is not None
                else str(r.get("velocity_label") or "-")
            )
            tbl.add_row(
                r["full_name"],
                str(r.get("stars", 0)),
                vs,
                str(r.get("viral_tier") or "Low"),
                vel,
                str(r.get("discovery_category") or ""),
            )
        console.print(tbl)
        return EXIT_OK

    if cmd == "trending":
        from repoflux.discovery import DiscoveryEngine

        with GitHubClient(
            token=cfg.active_github_token(),
            base_url=cfg.github["api_base_url"],
            db=db,
            timeout_seconds=int(cfg.github["timeout_seconds"]),
        ) as gh:
            eng = DiscoveryEngine(cfg, db, gh)
            summary = eng.discover(
                max_repositories=args.limit,
                dry_run=True,
                modes_override=["trending"],
                windows_override=[args.window],
            )
        out = [
            {
                "full_name": c.repo["full_name"],
                "url": c.repo["url"],
                "stars": c.repo["stars"],
                "language": c.repo.get("language"),
                "viral_score": c.ranking.viral_score if c.ranking else 0.0,
                "viral_tier": c.ranking.viral_tier if c.ranking else "Low",
            }
            for c in summary.selected
        ]
        if as_json:
            print(json.dumps(out, indent=2))
            return EXIT_OK
        if not out:
            console.print(f"No trending repositories found for window {args.window}.")
            return EXIT_OK
        tbl = Table(title=f"Trending Repositories ({args.window})", header_style="bold cyan")
        tbl.add_column("Repository")
        tbl.add_column("Stars", justify="right")
        tbl.add_column("Language")
        tbl.add_column("ViralScore", justify="right")
        tbl.add_column("Tier")
        for r in out:
            tbl.add_row(
                r["full_name"],
                str(r["stars"]),
                str(r["language"] or "-"),
                f"{r['viral_score']:.1f}",
                str(r["viral_tier"]),
            )
        console.print(tbl)
        return EXIT_OK

    if cmd == "hidden-gems":
        if args.live:
            from repoflux.discovery import DiscoveryEngine

            with GitHubClient(
                token=cfg.active_github_token(),
                base_url=cfg.github["api_base_url"],
                db=db,
                timeout_seconds=int(cfg.github["timeout_seconds"]),
            ) as gh:
                eng = DiscoveryEngine(cfg, db, gh)
                summary = eng.discover(
                    max_repositories=args.limit, dry_run=True, hidden_gems_only=True
                )
            rows = [
                {
                    "full_name": c.repo["full_name"],
                    "url": c.repo["url"],
                    "stars": c.repo["stars"],
                    "gem_score": c.gem_score,
                    "viral_score": c.ranking.viral_score if c.ranking else 0.0,
                    "discovery_category": c.primary_category,
                }
                for c in summary.selected
            ]
        else:
            rows = db.search_repositories(
                hidden_gems_only=True, order_by="viral_score", limit=args.limit
            )
        if as_json:
            print(json.dumps(rows, indent=2))
            return EXIT_OK
        if not rows:
            console.print("No hidden gems found. Try `repoflux hidden-gems --live`.")
            return EXIT_OK
        tbl = Table(title="Hidden Gem Repositories", header_style="bold cyan")
        tbl.add_column("Repository")
        tbl.add_column("Stars", justify="right")
        tbl.add_column("GemScore", justify="right")
        tbl.add_column("ViralScore", justify="right")
        tbl.add_column("Category")
        for r in rows:
            gs = f"{float(r['gem_score']):.1f}" if r.get("gem_score") is not None else "N/A"
            vs = f"{float(r['viral_score']):.1f}" if r.get("viral_score") is not None else "N/A"
            tbl.add_row(
                r["full_name"],
                str(r.get("stars", 0)),
                gs,
                vs,
                str(r.get("discovery_category") or ""),
            )
        console.print(tbl)
        return EXIT_OK

    if cmd == "watchlist":
        from repoflux.watchlist import WatchlistError, WatchlistManager

        wl = WatchlistManager(cfg, db)
        act = args.wl_action or "list"
        if act == "list":
            rows = wl.list_entries()
            if as_json:
                print(json.dumps(rows, indent=2))
            elif not rows:
                console.print("Watchlist is empty. Use `repoflux watchlist add developer <user>`.")
            else:
                tbl = Table(title="Watchlist", header_style="bold cyan")
                tbl.add_column("ID", justify="right")
                tbl.add_column("Type")
                tbl.add_column("Target")
                tbl.add_column("Releases")
                tbl.add_column("Threshold", justify="right")
                tbl.add_column("Last Checked")
                for r in rows:
                    tbl.add_row(
                        str(r["id"]),
                        r["entry_type"],
                        r["target"],
                        "on" if r.get("notify_releases") else "off",
                        str(r.get("star_growth_threshold", 50)),
                        str(r.get("last_checked_at") or "never")[:19],
                    )
                console.print(tbl)
            return EXIT_OK
        if act == "add":
            try:
                row = wl.add(
                    args.type,
                    args.target,
                    notify_releases=bool(args.releases),
                    notify_updates=bool(args.updates),
                    star_growth_threshold=args.star_threshold,
                    notes=args.notes,
                )
            except WatchlistError as exc:
                err_console.print(str(exc))
                return EXIT_USAGE
            console.print(
                f"[green]✓ Watchlist entry saved:[/green] {row['entry_type']}:{row['target']}"
            )
            return EXIT_OK
        if act == "remove":
            try:
                ok = wl.remove(args.type, args.target)
            except WatchlistError as exc:
                err_console.print(str(exc))
                return EXIT_USAGE
            console.print("Removed." if ok else "Entry not found.")
            return EXIT_OK if ok else EXIT_ERROR
        if act == "scan":
            summary = wl.scan(dry_run=bool(args.dry_run))
            if as_json:
                print(json.dumps(summary.__dict__, indent=2))
            else:
                console.print(
                    f"Watchlist scan complete: checked={summary.entries_checked}, "
                    f"new_events={summary.events_new}, errors={len(summary.errors)}."
                )
                for ev in summary.events:
                    console.print(f"  - [{ev['event_type']}] {ev['summary']}")
            return EXIT_OK
        if act == "events":
            evs = wl.list_events(limit=args.limit)
            if as_json:
                print(json.dumps(evs, indent=2))
            elif not evs:
                console.print("No watchlist events recorded yet.")
            else:
                for ev in evs:
                    console.print(
                        f"- {ev['detected_at'][:19]} [{ev['event_type']}] {ev['summary']}"
                    )
            return EXIT_OK

    if cmd == "favorites":
        act = args.fav_action or "list"
        if act == "list":
            rows = db.list_favorites(limit=100)
            if as_json:
                print(json.dumps(rows, indent=2))
            elif not rows:
                console.print("No favorite repositories saved yet.")
            else:
                tbl = Table(title="Favorite Repositories", header_style="bold cyan")
                tbl.add_column("ID", justify="right")
                tbl.add_column("Repository")
                tbl.add_column("Stars", justify="right")
                tbl.add_column("ViralScore", justify="right")
                tbl.add_column("Note")
                for r in rows:
                    vs = (
                        f"{float(r['viral_score']):.1f}"
                        if r.get("viral_score") is not None
                        else "-"
                    )
                    tbl.add_row(
                        str(r["github_id"]),
                        r["full_name"],
                        str(r.get("stars") if r.get("stars") is not None else "-"),
                        vs,
                        str(r.get("note") or ""),
                    )
                console.print(tbl)
            return EXIT_OK
        if act == "add":
            tgt = str(args.target).strip()
            repo = db.get_repository(int(tgt)) if tgt.isdigit() else db.get_repository_by_name(tgt)
            if repo is None:
                err_console.print(f"Repository '{tgt}' not found in local database.")
                return EXIT_ERROR
            db.add_favorite(int(repo["github_id"]), repo["full_name"], repo["url"], note=args.note)
            console.print(f"[green]✓ Saved favorite:[/green] {repo['full_name']}")
            return EXIT_OK
        if act == "remove":
            tgt = str(args.target).strip()
            gid: int | None = int(tgt) if tgt.isdigit() else None
            if gid is None:
                repo = db.get_repository_by_name(tgt)
                gid = int(repo["github_id"]) if repo else None
            if gid is None or not db.remove_favorite(gid):
                err_console.print(f"Favorite '{tgt}' not found.")
                return EXIT_ERROR
            console.print("Removed from favorites.")
            return EXIT_OK

    if cmd == "blocklist":
        act = args.blk_action or "list"
        valid_types = {
            "username",
            "owner",
            "organization",
            "repository",
            "github_id",
            "topic",
            "keyword",
            "language",
        }
        if act == "list":
            rows = db.list_blocklist(list_kind=args.kind)
            if as_json:
                print(json.dumps(rows, indent=2))
            elif not rows:
                console.print("Blocklist / allowlist is empty.")
            else:
                tbl = Table(title="Allowlist & Blocklist", header_style="bold cyan")
                tbl.add_column("Kind")
                tbl.add_column("Type")
                tbl.add_column("Value")
                tbl.add_column("Reason")
                for r in rows:
                    tbl.add_row(
                        r["list_kind"], r["entry_type"], r["value"], str(r.get("reason") or "")
                    )
                console.print(tbl)
            return EXIT_OK
        if act in {"add", "remove"}:
            etype = str(args.type).strip().lower()
            if etype not in valid_types:
                err_console.print(
                    f"Unsupported type {args.type!r}. Choose from: {', '.join(sorted(valid_types))}."
                )
                return EXIT_USAGE
            kind = "allow" if args.allow else "block"
            if act == "add":
                db.add_blocklist_entry(etype, args.value, list_kind=kind, reason=args.reason)
                console.print(f"[green]✓ Added to {kind}list:[/green] {etype}:{args.value}")
                return EXIT_OK
            ok = db.remove_blocklist_entry(etype, args.value, list_kind=kind)
            console.print("Removed." if ok else "Entry not found.")
            return EXIT_OK if ok else EXIT_ERROR

    if cmd == "history":
        since_iso: str | None = None
        if args.today:
            since_iso = to_iso(utc_now() - timedelta(days=1))
        elif args.week:
            since_iso = to_iso(utc_now() - timedelta(days=7))
        rows = db.search_repositories(
            delivery_status=args.status,
            since_iso=since_iso,
            order_by="discovered_at",
            limit=args.limit,
        )
        if as_json:
            print(json.dumps(rows, indent=2))
            return EXIT_OK
        if not rows:
            console.print("No matching history records.")
            return EXIT_OK
        tbl = Table(title="Discovery & Delivery History", header_style="bold cyan")
        tbl.add_column("Repository")
        tbl.add_column("Stars", justify="right")
        tbl.add_column("ViralScore", justify="right")
        tbl.add_column("Status")
        tbl.add_column("Discovered")
        for r in rows:
            vs = f"{float(r['viral_score']):.1f}" if r.get("viral_score") is not None else "-"
            tbl.add_row(
                r["full_name"],
                str(r.get("stars", 0)),
                vs,
                str(r.get("delivery_status") or "-"),
                format_local_time(
                    r.get("discovered_at"), str(cfg.application.get("timezone", "UTC"))
                ),
            )
        console.print(tbl)
        return EXIT_OK

    if cmd == "search":
        rows = db.search_repositories(
            query=args.query,
            owner=args.owner,
            category=args.category,
            min_stars=args.min_stars,
            min_viral_score=args.min_viral_score,
            delivery_status=args.status,
            order_by="viral_score",
            limit=args.limit,
        )
        if as_json:
            print(json.dumps(rows, indent=2))
            return EXIT_OK
        if not rows:
            console.print("No repositories matched your search.")
            return EXIT_OK
        tbl = Table(title=f"Search Results ({len(rows)})", header_style="bold cyan")
        tbl.add_column("Repository")
        tbl.add_column("Stars", justify="right")
        tbl.add_column("ViralScore", justify="right")
        tbl.add_column("Status")
        tbl.add_column("URL")
        for r in rows:
            vs = f"{float(r['viral_score']):.1f}" if r.get("viral_score") is not None else "-"
            tbl.add_row(
                r["full_name"],
                str(r.get("stars", 0)),
                vs,
                str(r.get("delivery_status") or "-"),
                r["url"],
            )
        console.print(tbl)
        return EXIT_OK

    if cmd == "export":
        from repoflux.exports import export_history_csv, export_history_json

        rows = db.search_repositories(
            owner=args.owner,
            category=args.category,
            min_stars=args.min_stars,
            min_viral_score=args.min_viral_score,
            delivery_status=args.status,
            order_by="discovered_at",
            limit=args.limit,
        )
        text = (
            export_history_csv(rows, output_path=args.output)
            if args.format == "csv"
            else export_history_json(rows, output_path=args.output)
        )
        if args.output:
            console.print(
                f"[green]✓ Exported {len(rows)} row(s) to {args.output} ({args.format}).[/green]"
            )
        else:
            print(text, end="" if text.endswith("\n") else "\n")
        return EXIT_OK

    if cmd == "health":
        from repoflux.fluxguard import FluxGuard

        fg = FluxGuard(cfg, db)
        report = fg.inspect(
            deep=bool(args.deep),
            service_status=svc.status(),
            attempt_recovery=bool(args.recover),
        )
        if as_json:
            print(json.dumps(report.to_dict(), indent=2))
        else:
            tbl = Table(
                title=f"FluxGuard Health — {report.overall.upper()}", header_style="bold cyan"
            )
            tbl.add_column("Check")
            tbl.add_column("Status", width=8)
            tbl.add_column("Details")
            style_map = {"ok": "bold green", "warn": "bold yellow", "fail": "bold red"}
            for chk in report.checks:
                st = chk["status"]
                tbl.add_row(
                    chk["name"], f"[{style_map[st]}]{st.upper()}[/{style_map[st]}]", chk["message"]
                )
            console.print(tbl)
            if report.recoveries_attempted:
                console.print(f"Recoveries attempted: {len(report.recoveries_attempted)}")
            if report.recent_events:
                console.print(f"Recent recorded events: {len(report.recent_events)}")
        return EXIT_OK if report.overall != "fail" else EXIT_ERROR

    if cmd == "storage":
        usage = StorageManager(cfg, db).get_usage()
        if as_json:
            print(json.dumps(usage, indent=2))
            return EXIT_OK
        tbl = Table(title="RepoFlux Storage Usage", header_style="bold cyan")
        tbl.add_column("Area")
        tbl.add_column("Size", justify="right")
        tbl.add_column("Details")
        tbl.add_row(
            "Total RepoFlux data", format_bytes(usage["total_bytes"]), usage["repositories_dir"]
        )
        tbl.add_row(
            "Repositories",
            format_bytes(usage["repositories_bytes"]),
            f"{usage['repository_folders']} folders, {usage['screenshots_on_disk']} screenshots",
        )
        tbl.add_row(
            "Packages",
            format_bytes(usage.get("packages_bytes", 0)),
            f"{usage.get('packages_zip_count', 0)} ZIP(s) in {usage.get('packages_dir', '')}",
        )
        tbl.add_row("Database", format_bytes(usage["database_bytes"]), "SQLite (WAL)")
        tbl.add_row("Logs", format_bytes(usage["logs_bytes"]), "Rotated logs")
        tbl.add_row(
            "Backups", format_bytes(usage["backups_bytes"]), f"{usage['backups_count']} file(s)"
        )
        tbl.add_row("Temp", format_bytes(usage["tmp_bytes"]), f"{usage['tmp_files']} file(s)")
        tbl.add_row(
            "Disk free",
            format_bytes(usage["disk_free_bytes"]),
            f"of {format_bytes(usage['disk_total_bytes'])}",
        )
        console.print(tbl)
        return EXIT_OK

    if cmd == "github":
        act = args.gh_action or "status"
        if act == "status":
            active = str(cfg.github.get("active_profile", "default"))
            profiles = ["default"] + [
                p.lower() for p in sorted(cfg.credentials.github_tokens.keys())
            ]
            rl = db.get_state_json("github_rate_limits") or {}
            payload = {
                "active_profile": active,
                "profiles": [
                    {
                        "name": p,
                        "configured": bool(cfg.credentials.get_github_token(p)),
                        "active": p == active,
                    }
                    for p in profiles
                ],
                "cached_rate_limits": rl,
            }
            if as_json:
                print(json.dumps(payload, indent=2))
            else:
                console.print(f"Active GitHub profile: [bold cyan]{active}[/bold cyan]")
                for p in payload["profiles"]:
                    mark = " (active)" if p["active"] else ""
                    state = "configured" if p["configured"] else "not set"
                    console.print(f"  - {p['name']}{mark}: {state}")
                if rl:
                    core = rl.get("core", {})
                    search = rl.get("search", {})
                    console.print(
                        f"Cached quota: core {core.get('remaining', '?')}/{core.get('limit', '?')}, "
                        f"search {search.get('remaining', '?')}/{search.get('limit', '?')}"
                    )
            return EXIT_OK
        if act == "test":
            prof = args.profile or str(cfg.github.get("active_profile", "default"))
            tok = cfg.credentials.get_github_token(prof)
            with GitHubClient(
                token=tok,
                base_url=cfg.github["api_base_url"],
                db=db,
                timeout_seconds=int(cfg.github["timeout_seconds"]),
            ) as gh:
                auth = gh.verify_authentication()
            if as_json:
                print(json.dumps({"profile": prof, **auth}, indent=2))
            else:
                who = (
                    auth["login"] or auth["token_type"]
                    if auth["authenticated"]
                    else "unauthenticated"
                )
                exp = (
                    f" | expires: {auth['token_expiration']}"
                    if auth.get("token_expiration")
                    else ""
                )
                console.print(
                    f"[green]✓ Profile '{prof}' OK[/green] ({who}) — "
                    f"core {auth['core_remaining']}/{auth['core_limit']}, "
                    f"search {auth['search_remaining']}/{auth['search_limit']}{exp}"
                )
            return EXIT_OK
        if act == "token-update":
            prof = str(args.profile or "default").strip().lower()
            token = getpass.getpass(
                f"Enter GitHub token for profile '{prof}' (hidden, empty to clear): "
            ).strip()
            cm.update_github_token(token, profile=prof, activate=bool(args.activate))
            console.print(
                f"[green]✓ Updated GitHub token for profile '{prof}'[/green]"
                + (" and set as active." if args.activate else ".")
            )
            return EXIT_OK

    if cmd == "update-history":
        rows = db.list_update_history(limit=args.limit)
        if as_json:
            print(json.dumps(rows, indent=2))
            return EXIT_OK
        if not rows:
            console.print("No software update events recorded yet.")
            return EXIT_OK
        tbl = Table(title="Update History", header_style="bold cyan")
        tbl.add_column("Date")
        tbl.add_column("From -> To")
        tbl.add_column("Channel")
        tbl.add_column("Status")
        tbl.add_column("Signed")
        tbl.add_column("Message")
        for r in rows:
            tbl.add_row(
                str(r.get("recorded_at", ""))[:19],
                f"v{r['from_version']} -> v{r['to_version']}",
                str(r.get("channel", "")),
                str(r.get("status", "")),
                "yes" if r.get("signature_verified") else "no",
                str(r.get("message") or ""),
            )
        console.print(tbl)
        return EXIT_OK

    if cmd == "capture-mode":
        if args.value:
            cfg = cm.set_capture_mode(args.value)
        cur = str(cfg.screenshot.get("capture_mode", "combined"))
        if as_json:
            print(json.dumps({"capture_mode": cur}, indent=2))
        else:
            console.print(f"Capture mode: {cur}")
        return EXIT_OK

    if cmd == "delivery-mode":
        if args.value:
            cfg = cm.set_delivery_mode(args.value)
        cur = str(cfg.telegram.get("delivery_mode", "folder"))
        if as_json:
            print(json.dumps({"delivery_mode": cur}, indent=2))
        else:
            console.print(f"Delivery mode: {cur}")
        return EXIT_OK

    if cmd == "capture":
        from repoflux.capture.capture_manager import CaptureManager
        from repoflux.delivery.telegram_sender import SmartTelegramSender
        from repoflux.packaging.folder_manager import FolderManager
        from repoflux.packaging.zip_builder import ZipBuilder
        from repoflux.security import SecurityError, validate_github_repo_url

        if not args.url:
            sched = Scheduler(cfg, cm, db)
            s_ok, s_fail = sched.process_screenshot_queue()
            d_ok = d_fail = d_unc = 0
            if args.send:
                d_ok, d_fail, d_unc = sched.process_delivery_queue()
            payload = {
                "captured": s_ok,
                "capture_failed": s_fail,
                "delivered": d_ok,
                "delivery_failed": d_fail,
                "delivery_uncertain": d_unc,
            }
            if as_json:
                print(json.dumps(payload, indent=2))
            else:
                console.print(
                    f"Queue capture finished: captured={s_ok}, failed={s_fail}"
                    + (
                        f", delivered={d_ok}, delivery_failed={d_fail}"
                        if args.send
                        else " (local-only; pass --send to deliver)"
                    )
                )
            return EXIT_OK if s_fail == 0 and d_fail == 0 else EXIT_ERROR

        try:
            canonical = validate_github_repo_url(args.url)
        except SecurityError as exc:
            err_console.print(f"Invalid GitHub repository URL: {exc}")
            return EXIT_USAGE

        slug_parts = canonical.split("github.com/", 1)[1].split("/")
        owner, repo_name = slug_parts[0], slug_parts[1]
        full_name = f"{owner}/{repo_name}"
        existing_repo = (
            db.get_repository_by_name(full_name) if hasattr(db, "get_repository_by_name") else None
        )
        gid = int(existing_repo["github_id"]) if existing_repo else 0

        fm = FolderManager(
            cfg.paths.repositories_dir,
            date_wise=bool(cfg.storage.get("date_wise_folders", True)),
        )
        rf = fm.resolve_folder(owner, repo_name, gid or None, create=True)
        fm.write_github_link(rf, canonical)

        cap_mgr = CaptureManager(cfg, db=db)
        try:
            bundle = cap_mgr.capture_repository(
                canonical,
                rf.root,
                github_id=gid,
                owner=owner,
                repo_name=repo_name,
                capture_mode=args.cap_mode,
                theme=args.theme,
                extra_pages=args.extra,
            )
        finally:
            cap_mgr.close()

        if not bundle.success:
            if as_json:
                print(json.dumps(bundle.to_dict(), indent=2))
            else:
                err_console.print(f"Capture failed: {bundle.error}")
            return EXIT_BROWSER if not bundle.retryable else EXIT_ERROR

        pkg_res = None
        if not args.no_package and bool(cfg.packaging.get("enabled", True)):
            pkg_res = ZipBuilder(cfg, db=db).build_package(
                rf,
                github_id=gid,
                full_name=full_name,
                job_id=bundle.job_id,
                canonical_url=canonical,
            )
            if not pkg_res.success:
                if as_json:
                    print(
                        json.dumps(
                            {"capture": bundle.to_dict(), "package": pkg_res.to_dict()}, indent=2
                        )
                    )
                else:
                    err_console.print(f"Packaging failed: {pkg_res.error}")
                return EXIT_ERROR

        delivery_info: dict[str, Any] | None = None
        if args.send:
            already = False
            if gid > 0 and not args.resend:
                already = bool(
                    (existing_repo and existing_repo.get("delivery_status") == "delivered")
                    or (hasattr(db, "is_duplicate_handled") and db.is_duplicate_handled(gid))
                )
            if already:
                msg = f"{full_name} was already delivered. Pass --resend to deliver again."
                if as_json:
                    print(
                        json.dumps(
                            {
                                "capture": bundle.to_dict(),
                                "skipped_duplicate": True,
                                "message": msg,
                            },
                            indent=2,
                        )
                    )
                else:
                    console.print(msg)
                return EXIT_OK
            tok = cfg.credentials.telegram_bot_token
            chat_id = cfg.credentials.telegram_chat_id.strip()
            if not tok or not chat_id:
                err_console.print("Telegram credentials not configured; capture saved locally.")
                return EXIT_AUTH
            with TelegramBot(tok, timeout_seconds=int(cfg.telegram["timeout_seconds"])) as bot:
                sres = SmartTelegramSender(cfg, bot, db=db).deliver_repository(
                    github_id=gid,
                    repo_url=canonical,
                    folder=rf,
                    parts=pkg_res.parts if pkg_res else [],
                    package_id=pkg_res.package_id if pkg_res else None,
                    chat_id=chat_id,
                    force_resend=bool(args.resend),
                )
            delivery_info = sres.to_dict()
            if not sres.success:
                if as_json:
                    print(
                        json.dumps(
                            {"capture": bundle.to_dict(), "delivery": delivery_info}, indent=2
                        )
                    )
                else:
                    err_console.print(f"Delivery failed: {sres.error}")
                return EXIT_ERROR

        out_data = {
            "capture": bundle.to_dict(),
            "package": pkg_res.to_dict() if pkg_res else None,
            "delivery": delivery_info,
        }
        if as_json:
            print(json.dumps(out_data, indent=2))
        else:
            console.print(
                f"Captured {full_name} -> {rf.root} "
                f"(mode={bundle.capture_mode}, slices={bundle.screenshot_count})"
            )
            if pkg_res and pkg_res.primary_path:
                console.print(
                    f"Package: {pkg_res.primary_path} ({len(pkg_res.parts)} part(s), "
                    f"{format_bytes(pkg_res.total_size_bytes)})"
                )
            if delivery_info:
                console.print(
                    f"Delivered to Telegram (link_msg={delivery_info.get('link_message_id')}, "
                    f"zip_msg={delivery_info.get('archive_message_id')})"
                )
            else:
                console.print("Saved locally only (pass --send to deliver to Telegram).")
        return EXIT_OK

    if cmd == "screenshots":
        from repoflux.capture.image_validator import ImageQualityValidator
        from repoflux.packaging.folder_manager import FolderManager

        action = args.sc_action or "list"
        fm = FolderManager(
            cfg.paths.repositories_dir,
            date_wise=bool(cfg.storage.get("date_wise_folders", True)),
        )
        if action == "list":
            jobs = db.list_capture_jobs(limit=getattr(args, "limit", 20))
            folders = [f.to_dict() for f in fm.list_folders()[: getattr(args, "limit", 20)]]
            if as_json:
                print(json.dumps({"jobs": jobs, "folders": folders}, indent=2))
                return EXIT_OK
            tbl = Table(title="Captured Screenshot Folders", header_style="bold cyan")
            tbl.add_column("Date")
            tbl.add_column("Folder")
            tbl.add_column("Full PNG")
            tbl.add_column("9:16 Slices", justify="right")
            tbl.add_column("Size", justify="right")
            for f in folders:
                tbl.add_row(
                    str(f.get("date") or "legacy"),
                    str(f["folder_name"]),
                    "yes" if f["has_full_screenshot"] else "no",
                    str(f["screenshot_count"]),
                    format_bytes(int(f["total_bytes"])),
                )
            console.print(tbl)
            return EXIT_OK
        if action == "validate":
            val = ImageQualityValidator(min_bytes=int(cfg.screenshot.get("min_file_bytes", 12_000)))
            target = getattr(args, "target", None)
            if target:
                tp = Path(target)
                if not tp.is_dir() and target.isdigit():
                    found = fm.find_existing_folder("", "", int(target))
                    tp = found.root if found else tp
                if not tp.is_dir():
                    err_console.print(f"Folder not found: {target}")
                    return EXIT_ERROR
                targets = [tp]
            else:
                targets = [f.root for f in fm.list_folders()]
            reports: list[dict[str, Any]] = []
            all_ok = True
            for tdir in targets:
                shots = (
                    sorted((tdir / "screenshots").glob("screenshot_*.png"))
                    if (tdir / "screenshots").is_dir()
                    else []
                )
                sres = (
                    val.validate_sequence(
                        shots,
                        expected_width=int(cfg.screenshot.get("width", 1080)),
                        expected_height=int(cfg.screenshot.get("height", 1920)),
                    )
                    if shots
                    else None
                )
                full_p = tdir / "full_repository.png"
                fchk = val.validate_image(full_p) if full_p.is_file() else None
                ok = (
                    (sres.valid if sres else True)
                    and (fchk.valid if fchk else True)
                    and bool(sres or fchk)
                )
                if not ok:
                    all_ok = False
                reports.append(
                    {
                        "folder": str(tdir),
                        "valid": ok,
                        "full_valid": fchk.valid if fchk else None,
                        "sequence": sres.to_dict() if sres else None,
                    }
                )
            if as_json:
                print(json.dumps(reports, indent=2))
            else:
                for r in reports:
                    console.print(f"[{'OK' if r['valid'] else 'FAIL'}] {r['folder']}")
            return EXIT_OK if all_ok else EXIT_ERROR
        if action == "retry":
            count = db.retry_failed_tasks(getattr(args, "github_id", None))
            console.print(f"Re-queued {count} failed task(s).")
            return EXIT_OK

    if cmd == "packages":
        from repoflux.packaging.archive_validator import verify_zip_archive
        from repoflux.packaging.folder_manager import FolderManager
        from repoflux.packaging.zip_builder import ZipBuilder

        action = args.pk_action or "list"
        if action == "list":
            pkgs = db.list_packages(limit=getattr(args, "limit", 20))
            if as_json:
                print(json.dumps(pkgs, indent=2))
                return EXIT_OK
            if not pkgs:
                console.print("No packages recorded yet.")
                return EXIT_OK
            tbl = Table(title="Repository ZIP Packages", header_style="bold cyan")
            tbl.add_column("ID", justify="right")
            tbl.add_column("Repository")
            tbl.add_column("Parts", justify="right")
            tbl.add_column("Files", justify="right")
            tbl.add_column("Size", justify="right")
            tbl.add_column("Verified")
            tbl.add_column("Path")
            for p in pkgs:
                tbl.add_row(
                    str(p["id"]),
                    str(p.get("full_name") or p["github_id"]),
                    str(p.get("part_count", 1)),
                    str(p.get("file_count", 0)),
                    format_bytes(int(p.get("total_size_bytes", 0))),
                    "yes" if p.get("verified") else "no",
                    str(p.get("package_path") or ""),
                )
            console.print(tbl)
            return EXIT_OK
        if action == "verify":
            target = getattr(args, "target", None)
            checks: list[dict[str, Any]] = []
            if target:
                tp = Path(target)
                if tp.is_file():
                    checks.append(verify_zip_archive(tp).to_dict())
                elif target.isdigit():
                    pkg = db.get_latest_package(int(target))
                    if not pkg:
                        err_console.print(f"No package found for GitHub ID {target}.")
                        return EXIT_ERROR
                    for part in pkg.get("parts") or []:
                        checks.append(
                            verify_zip_archive(
                                part["file_path"], expected_sha256=part.get("sha256")
                            ).to_dict()
                        )
                else:
                    err_console.print(f"Package not found: {target}")
                    return EXIT_ERROR
            else:
                for zp in (
                    sorted(cfg.paths.packages_dir.glob("*.zip"))
                    if cfg.paths.packages_dir.is_dir()
                    else []
                ):
                    checks.append(verify_zip_archive(zp).to_dict())
            all_ok = all(c["valid"] for c in checks) if checks else True
            if as_json:
                print(json.dumps(checks, indent=2))
            else:
                for c in checks:
                    console.print(
                        f"[{'OK' if c['valid'] else 'FAIL'}] {c['path']} ({c['file_count']} files)"
                    )
            return EXIT_OK if all_ok else EXIT_ERROR
        if action == "rebuild":
            fm = FolderManager(
                cfg.paths.repositories_dir,
                date_wise=bool(cfg.storage.get("date_wise_folders", True)),
            )
            target = str(args.target)
            rf = None
            gid = 0
            if target.isdigit():
                gid = int(target)
                rf = fm.find_existing_folder("", "", gid)
            if rf is None:
                for cand in fm.list_folders():
                    if cand.folder_name == target or str(cand.root) == target:
                        rf = cand
                        break
            if rf is None:
                err_console.print(f"Repository folder not found: {target}")
                return EXIT_ERROR
            res = ZipBuilder(cfg, db=db).build_package(
                rf, github_id=gid, full_name=rf.folder_name, force_rebuild=True
            )
            if as_json:
                print(json.dumps(res.to_dict(), indent=2))
            elif res.success:
                console.print(
                    f"Rebuilt package: {res.primary_path} ({len(res.parts)} part(s), "
                    f"{format_bytes(res.total_size_bytes)})"
                )
            else:
                err_console.print(f"Rebuild failed: {res.error}")
            return EXIT_OK if res.success else EXIT_ERROR

    if cmd == "web":
        from collections import deque

        from repoflux.security import redact_text
        from repoflux.web.auth import AuthError, AuthService
        from repoflux.web.server import WebServiceError, WebServiceManager

        action = args.web_action or "status"
        wm = WebServiceManager(cfg, cm, db)
        try:
            if action == "start":
                if getattr(args, "foreground", False):
                    return wm.run_foreground(host=args.host, port=args.port)
                pid = wm.start_background(host=args.host, port=args.port)
                url = wm.dashboard_url(host=args.host, port=args.port)
                if as_json:
                    print(json.dumps({"started": True, "pid": pid, "url": url}))
                else:
                    console.print(
                        f"[green]RepoFlux web dashboard started (PID {pid}) at {url}[/green]"
                    )
                    if not db.has_any_web_user():
                        console.print(
                            "First-time setup: open the URL above to create an administrator password, "
                            "or run `repoflux web password-reset`."
                        )
                return EXIT_OK

            if action == "stop":
                stopped = wm.stop()
                if as_json:
                    print(json.dumps({"stopped": stopped}))
                else:
                    console.print(
                        "RepoFlux web dashboard stopped."
                        if stopped
                        else "RepoFlux web dashboard is not running."
                    )
                return EXIT_OK

            if action == "restart":
                wm.stop()
                pid = wm.start_background(host=args.host, port=args.port)
                url = wm.dashboard_url(host=args.host, port=args.port)
                if as_json:
                    print(json.dumps({"restarted": True, "pid": pid, "url": url}))
                else:
                    console.print(
                        f"[green]RepoFlux web dashboard restarted (PID {pid}) at {url}[/green]"
                    )
                return EXIT_OK

            if action == "status":
                st = wm.status()
                if as_json:
                    print(json.dumps(st, indent=2))
                else:
                    tbl = Table(title="RepoFlux Web Dashboard", header_style="bold cyan")
                    tbl.add_column("Field")
                    tbl.add_column("Value")
                    tbl.add_row("Enabled", "yes" if st["enabled"] else "no")
                    tbl.add_row("Web deps installed", "yes" if st["installed"] else "no")
                    tbl.add_row("Running", f"yes (PID {st['pid']})" if st["running"] else "no")
                    tbl.add_row("Bind", f"{st['host']}:{st['port']}")
                    tbl.add_row("URL", str(st["url"]))
                    tbl.add_row(
                        "Remote LAN access", "enabled" if st["allow_remote_access"] else "disabled"
                    )
                    tbl.add_row(
                        "Admin account", "configured" if st["admin_configured"] else "not set"
                    )
                    tbl.add_row("Log file", str(st["log_file"]))
                    console.print(tbl)
                return EXIT_OK

            if action == "open":
                opened, url = wm.open_browser()
                if opened:
                    console.print(f"Opened {url}")
                else:
                    console.print(f"Open the dashboard in your browser: {url}")
                return EXIT_OK

            if action == "logs":
                lf = wm.log_file
                if not lf.is_file():
                    console.print(f"No web log file yet at {lf}")
                    return EXIT_OK
                n = max(1, min(2000, int(args.lines)))
                with lf.open("r", encoding="utf-8", errors="replace") as fh:
                    tail = deque(fh, maxlen=n)
                for line in tail:
                    sys.stdout.write(redact_text(line))
                return EXIT_OK

            if action == "password-reset":
                username = str(args.username or "admin").strip()
                if getattr(args, "password_stdin", False):
                    raw_pw = sys.stdin.readline().rstrip("\r\n")
                else:
                    raw_pw = getpass.getpass(f"New password for '{username}' (min 8 chars): ")
                    confirm_pw = getpass.getpass("Confirm new password: ")
                    if raw_pw != confirm_pw:
                        err_console.print("Passwords do not match.")
                        return EXIT_ERROR
                am = AuthService(db)
                try:
                    _sess, token = am.setup_admin(
                        username,
                        raw_pw,
                        ip_address="cli",
                        user_agent="repoflux-cli",
                        allow_reset=True,
                    )
                    # CLI does not retain the issued browser session cookie.
                    am.logout(token, username=username, ip_address="cli")
                except AuthError as exc:
                    err_console.print(str(exc))
                    return EXIT_ERROR
                console.print(
                    f"[green]Administrator password updated for '{username}'. Existing sessions revoked.[/green]"
                )
                return EXIT_OK

            if action in {"enable", "disable"}:
                from copy import deepcopy

                want = action == "enable"
                data = deepcopy(cfg.data)
                web_sec = dict(data.get("web") or {})
                web_sec["enabled"] = want
                data["web"] = web_sec
                cm.save_config_dict(data)
                stopped = wm.stop() if not want else False
                if as_json:
                    print(json.dumps({"enabled": want, "stopped": stopped}))
                else:
                    msg = "Web dashboard enabled." if want else "Web dashboard disabled."
                    if stopped:
                        msg += " Running server stopped."
                    console.print(msg)
                return EXIT_OK

            if action == "doctor":
                checks = wm.doctor()
                has_err = any(c["status"] == "error" for c in checks)
                if as_json:
                    print(json.dumps({"ok": not has_err, "checks": checks}, indent=2))
                else:
                    tbl = Table(title="Web Dashboard Doctor", header_style="bold cyan")
                    tbl.add_column("Check")
                    tbl.add_column("Status")
                    tbl.add_column("Detail")
                    for c in checks:
                        tbl.add_row(c["name"], c["status"].upper(), c["detail"])
                    console.print(tbl)
                return EXIT_ERROR if has_err else EXIT_OK
        except WebServiceError as exc:
            err_console.print(str(exc))
            return EXIT_ERROR

    err_console.print(f"Unknown command: {cmd}")
    return EXIT_USAGE
