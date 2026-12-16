"""Local discovery history export (CSV/JSON) and daily management report builder.

All exports stay strictly separate from Telegram repository deliveries and run through
secret redaction.
"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path
from typing import Any

from repoflux import APP_NAME, get_version
from repoflux.database import Database
from repoflux.security import redact_text, write_private_file
from repoflux.utils import format_bytes, utc_now_iso

EXPORT_FIELDS: tuple[str, ...] = (
    "github_id",
    "full_name",
    "owner",
    "name",
    "url",
    "description",
    "language",
    "stars",
    "forks",
    "open_issues",
    "license_spdx",
    "discovery_category",
    "discovery_mode",
    "discovered_at",
    "ranking_score",
    "viral_score",
    "viral_tier",
    "velocity_label",
    "stars_per_day_measured",
    "is_hidden_gem",
    "latest_release_tag",
    "screenshot_status",
    "delivery_status",
    "delivered_at",
    "queue_state",
)


def _clean_row(row: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in EXPORT_FIELDS:
        val = row.get(key)
        if isinstance(val, str):
            val = redact_text(val)
        elif key == "is_hidden_gem":
            val = bool(val)
        out[key] = val
    return out


def export_history_json(rows: list[dict[str, Any]], output_path: Path | str | None = None) -> str:
    """Serialize repository history rows to redacted JSON (optionally writing to *output_path*)."""
    payload = {
        "exported_at": utc_now_iso(),
        "generator": f"{APP_NAME} v{get_version()}",
        "count": len(rows),
        "repositories": [_clean_row(r) for r in rows],
    }
    text = json.dumps(payload, indent=2, ensure_ascii=False)
    if output_path is not None:
        write_private_file(Path(output_path).expanduser().resolve(), text + "\n", mode=0o600)
    return text


def export_history_csv(rows: list[dict[str, Any]], output_path: Path | str | None = None) -> str:
    """Serialize repository history rows to redacted CSV (optionally writing to *output_path*)."""
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(EXPORT_FIELDS), extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        cleaned = _clean_row(row)
        # Defend spreadsheets against CSV formula injection on free-text fields.
        for k in ("description", "full_name", "owner", "name", "discovery_category"):
            val = cleaned.get(k)
            if isinstance(val, str) and val and val[0] in {"=", "+", "-", "@", "\t", "\r"}:
                cleaned[k] = "'" + val
        writer.writerow(cleaned)
    text = buf.getvalue()
    if output_path is not None:
        write_private_file(Path(output_path).expanduser().resolve(), text, mode=0o600)
    return text


def build_daily_report(
    db: Database,
    *,
    mode: str = "balanced",
    storage_usage: dict[str, Any] | None = None,
) -> str:
    """Build a concise, secret-free plain-text management summary report."""
    stats = db.get_stats()
    top = db.get_top_ranked(limit=3) if hasattr(db, "get_top_ranked") else []
    fastest = db.get_fastest_growing(limit=1) if hasattr(db, "get_fastest_growing") else []
    lines = [
        f"{APP_NAME} v{get_version()} — Daily Summary Report",
        f"Mode: {mode} | Generated: {utc_now_iso()}",
        f"Discovered today: {stats.get('discovered_today', 0)} (overall: {stats.get('discovered_overall', 0)})",
        f"Delivered today: {stats.get('delivered_today', 0)} (overall: {stats.get('messages_delivered', 0)})",
        f"Duplicates prevented: {stats.get('duplicates_skipped', 0)} | Rejected: {stats.get('rejected_total', 0)}",
        f"Pending screenshots: {stats.get('pending_screenshots', 0)} | Pending deliveries: {stats.get('pending_deliveries', 0)}",
        f"Failed: {stats.get('failed_operations', 0)} | Uncertain: {stats.get('uncertain_deliveries', 0)}",
    ]
    if top:
        lines.append("Top ViralScore repositories:")
        for r in top:
            lines.append(
                f"  - {r['full_name']} (ViralScore {float(r.get('viral_score', 0)):.1f}, "
                f"{r.get('viral_tier', 'Low')}, {r.get('stars', 0)} stars)"
            )
    if fastest:
        f0 = fastest[0]
        spd = f0.get("stars_per_day_measured")
        if spd is not None:
            lines.append(
                f"Fastest measured growth: {f0['full_name']} (+{float(spd):.1f} stars/day)"
            )
    if storage_usage:
        lines.append(
            f"Storage: {format_bytes(storage_usage.get('total_bytes', 0))} used, "
            f"{format_bytes(storage_usage.get('disk_free_bytes', 0))} free"
        )
    return redact_text("\n".join(lines))
