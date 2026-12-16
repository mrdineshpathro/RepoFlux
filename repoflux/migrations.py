"""Versioned SQLite schema migrations for RepoFlux.

Supports forward-only transactional migrations and an optional verified pre-migration
backup hook when upgrading an existing database. Never silently drops or resets data.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass

from repoflux.utils import utc_now_iso

MigrationFn = Callable[[sqlite3.Connection], None]


@dataclass(frozen=True)
class Migration:
    """Single forward SQLite schema migration."""

    version: int
    name: str
    apply: MigrationFn


def _has_column(conn: sqlite3.Connection, table: str, column: str) -> bool:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return any(str(r[1]) == column for r in rows)


def _add_column_if_missing(conn: sqlite3.Connection, table: str, ddl: str, column: str) -> None:
    if not _has_column(conn, table, column):
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")


def _migration_001_initial(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS repositories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            github_id INTEGER NOT NULL UNIQUE,
            full_name TEXT NOT NULL,
            owner TEXT NOT NULL,
            name TEXT NOT NULL,
            url TEXT NOT NULL,
            description TEXT,
            language TEXT,
            topics_json TEXT NOT NULL DEFAULT '[]',
            stars INTEGER NOT NULL DEFAULT 0,
            forks INTEGER NOT NULL DEFAULT 0,
            open_issues INTEGER NOT NULL DEFAULT 0,
            watchers INTEGER NOT NULL DEFAULT 0,
            size_kb INTEGER NOT NULL DEFAULT 0,
            is_fork INTEGER NOT NULL DEFAULT 0,
            is_archived INTEGER NOT NULL DEFAULT 0,
            is_disabled INTEGER NOT NULL DEFAULT 0,
            license_spdx TEXT,
            default_branch TEXT,
            repo_created_at TEXT,
            repo_updated_at TEXT,
            repo_pushed_at TEXT,
            latest_release_tag TEXT,
            latest_release_at TEXT,
            discovery_category TEXT NOT NULL,
            discovery_categories_json TEXT NOT NULL DEFAULT '[]',
            discovery_mode TEXT NOT NULL DEFAULT 'category',
            discovered_at TEXT NOT NULL,
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            ranking_score REAL NOT NULL DEFAULT 0.0,
            ranking_breakdown_json TEXT NOT NULL DEFAULT '{}',
            selected INTEGER NOT NULL DEFAULT 0,
            selected_at TEXT,
            folder_path TEXT,
            screenshot_status TEXT NOT NULL DEFAULT 'none',
            screenshot_path TEXT,
            screenshot_captured_at TEXT,
            delivery_status TEXT NOT NULL DEFAULT 'none',
            telegram_message_id INTEGER,
            telegram_chat_id TEXT,
            delivered_at TEXT,
            retry_attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT
        );

        CREATE TABLE IF NOT EXISTS repository_observations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            github_id INTEGER NOT NULL,
            observed_at TEXT NOT NULL,
            stars INTEGER NOT NULL,
            forks INTEGER NOT NULL,
            open_issues INTEGER NOT NULL DEFAULT 0,
            watchers INTEGER NOT NULL DEFAULT 0,
            pushed_at TEXT,
            latest_release_tag TEXT,
            FOREIGN KEY (github_id) REFERENCES repositories(github_id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS repository_aliases (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            github_id INTEGER NOT NULL,
            full_name TEXT NOT NULL,
            url TEXT NOT NULL,
            recorded_at TEXT NOT NULL,
            UNIQUE (github_id, full_name),
            FOREIGN KEY (github_id) REFERENCES repositories(github_id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS task_queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            github_id INTEGER NOT NULL,
            task_type TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 5,
            next_run_at TEXT NOT NULL,
            locked_at TEXT,
            worker_id TEXT,
            last_error TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE (github_id, task_type),
            FOREIGN KEY (github_id) REFERENCES repositories(github_id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS scan_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            trigger TEXT NOT NULL,
            status TEXT NOT NULL,
            discovered_count INTEGER NOT NULL DEFAULT 0,
            duplicate_count INTEGER NOT NULL DEFAULT 0,
            selected_count INTEGER NOT NULL DEFAULT 0,
            screenshots_captured INTEGER NOT NULL DEFAULT 0,
            delivered_count INTEGER NOT NULL DEFAULT 0,
            failed_count INTEGER NOT NULL DEFAULT 0,
            error TEXT
        );

        CREATE TABLE IF NOT EXISTS http_cache (
            cache_key TEXT PRIMARY KEY,
            etag TEXT,
            last_modified TEXT,
            response_json TEXT NOT NULL,
            cached_at TEXT NOT NULL,
            expires_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS app_state (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_repos_delivery_status
            ON repositories(delivery_status);
        CREATE INDEX IF NOT EXISTS idx_repos_screenshot_status
            ON repositories(screenshot_status);
        CREATE INDEX IF NOT EXISTS idx_repos_selected_score
            ON repositories(selected, ranking_score DESC);
        CREATE INDEX IF NOT EXISTS idx_repos_discovered_at
            ON repositories(discovered_at);
        CREATE INDEX IF NOT EXISTS idx_repos_full_name
            ON repositories(full_name);
        CREATE INDEX IF NOT EXISTS idx_obs_github_time
            ON repository_observations(github_id, observed_at DESC);
        CREATE INDEX IF NOT EXISTS idx_queue_due
            ON task_queue(task_type, status, next_run_at);
        CREATE INDEX IF NOT EXISTS idx_cache_expires
            ON http_cache(expires_at);
        """
    )


def _migration_002_v1_1_0(conn: sqlite3.Connection) -> None:
    """Upgrade v1.0.0 schema to v1.1.0 while preserving all existing user records."""
    # Extend existing tables safely without dropping rows.
    repo_cols = [
        ("viral_score", "viral_score REAL NOT NULL DEFAULT 0.0"),
        ("viral_tier", "viral_tier TEXT NOT NULL DEFAULT 'Low'"),
        ("viral_breakdown_json", "viral_breakdown_json TEXT NOT NULL DEFAULT '{}'"),
        ("velocity_label", "velocity_label TEXT NOT NULL DEFAULT 'insufficient_data'"),
        ("stars_per_day_measured", "stars_per_day_measured REAL"),
        ("has_readme", "has_readme INTEGER"),
        ("contributors_count", "contributors_count INTEGER"),
        ("release_count", "release_count INTEGER"),
        ("homepage", "homepage TEXT"),
        ("mirror_signature", "mirror_signature TEXT"),
        ("is_hidden_gem", "is_hidden_gem INTEGER NOT NULL DEFAULT 0"),
        ("gem_score", "gem_score REAL NOT NULL DEFAULT 0.0"),
        ("rejection_reason", "rejection_reason TEXT"),
        ("queue_state", "queue_state TEXT NOT NULL DEFAULT 'discovered'"),
        ("priority", "priority INTEGER NOT NULL DEFAULT 0"),
    ]
    for col, ddl in repo_cols:
        _add_column_if_missing(conn, "repositories", ddl, col)

    _add_column_if_missing(
        conn, "repository_observations", "release_count INTEGER", "release_count"
    )
    _add_column_if_missing(
        conn, "repository_observations", "latest_release_at TEXT", "latest_release_at"
    )
    _add_column_if_missing(conn, "task_queue", "priority INTEGER NOT NULL DEFAULT 0", "priority")
    _add_column_if_missing(
        conn, "task_queue", "lifecycle_state TEXT NOT NULL DEFAULT 'discovered'", "lifecycle_state"
    )

    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS discovery_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            trigger TEXT NOT NULL,
            mode TEXT NOT NULL DEFAULT 'balanced',
            status TEXT NOT NULL,
            queries_executed INTEGER NOT NULL DEFAULT 0,
            scanned_count INTEGER NOT NULL DEFAULT 0,
            discovered_count INTEGER NOT NULL DEFAULT 0,
            rejected_count INTEGER NOT NULL DEFAULT 0,
            duplicate_count INTEGER NOT NULL DEFAULT 0,
            selected_count INTEGER NOT NULL DEFAULT 0,
            screenshots_captured INTEGER NOT NULL DEFAULT 0,
            delivered_count INTEGER NOT NULL DEFAULT 0,
            failed_count INTEGER NOT NULL DEFAULT 0,
            error TEXT
        );

        CREATE TABLE IF NOT EXISTS delivery_queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            github_id INTEGER NOT NULL UNIQUE,
            state TEXT NOT NULL DEFAULT 'discovered',
            priority INTEGER NOT NULL DEFAULT 0,
            attempts INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 5,
            next_run_at TEXT NOT NULL,
            locked_at TEXT,
            worker_id TEXT,
            last_error TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (github_id) REFERENCES repositories(github_id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS delivery_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            github_id INTEGER NOT NULL UNIQUE,
            full_name TEXT NOT NULL,
            url TEXT NOT NULL,
            telegram_chat_id TEXT,
            telegram_message_id INTEGER,
            outcome TEXT NOT NULL DEFAULT 'delivered',
            source TEXT NOT NULL DEFAULT 'discovery',
            delivered_at TEXT NOT NULL,
            recorded_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS screenshot_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            github_id INTEGER NOT NULL,
            full_name TEXT NOT NULL,
            preset TEXT NOT NULL DEFAULT 'default',
            theme TEXT NOT NULL DEFAULT 'dark',
            backend TEXT,
            width INTEGER NOT NULL DEFAULT 0,
            height INTEGER NOT NULL DEFAULT 0,
            size_bytes INTEGER NOT NULL DEFAULT 0,
            file_path TEXT,
            status TEXT NOT NULL,
            error TEXT,
            captured_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS watchlists (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            entry_type TEXT NOT NULL,
            target TEXT NOT NULL,
            notify_new_repos INTEGER NOT NULL DEFAULT 1,
            notify_releases INTEGER NOT NULL DEFAULT 0,
            notify_star_growth INTEGER NOT NULL DEFAULT 1,
            notify_updates INTEGER NOT NULL DEFAULT 0,
            star_growth_threshold INTEGER NOT NULL DEFAULT 50,
            enabled INTEGER NOT NULL DEFAULT 1,
            last_checked_at TEXT,
            notes TEXT,
            created_at TEXT NOT NULL,
            UNIQUE (entry_type, target)
        );

        CREATE TABLE IF NOT EXISTS watchlist_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            watchlist_id INTEGER NOT NULL,
            github_id INTEGER NOT NULL,
            full_name TEXT NOT NULL,
            url TEXT NOT NULL,
            event_type TEXT NOT NULL,
            event_key TEXT NOT NULL UNIQUE,
            summary TEXT NOT NULL,
            notified INTEGER NOT NULL DEFAULT 0,
            detected_at TEXT NOT NULL,
            FOREIGN KEY (watchlist_id) REFERENCES watchlists(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS favorites (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            github_id INTEGER NOT NULL UNIQUE,
            full_name TEXT NOT NULL,
            url TEXT NOT NULL,
            note TEXT,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS blocklists (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            list_kind TEXT NOT NULL DEFAULT 'blocklist',
            entry_type TEXT NOT NULL,
            value TEXT NOT NULL,
            reason TEXT,
            created_at TEXT NOT NULL,
            UNIQUE (list_kind, entry_type, value)
        );

        CREATE TABLE IF NOT EXISTS scheduler_state (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS application_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS update_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            from_version TEXT NOT NULL,
            to_version TEXT NOT NULL,
            channel TEXT NOT NULL DEFAULT 'stable',
            status TEXT NOT NULL,
            signature_verified INTEGER NOT NULL DEFAULT 0,
            rolled_back INTEGER NOT NULL DEFAULT 0,
            backup_path TEXT,
            message TEXT,
            recorded_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS health_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            component TEXT NOT NULL,
            severity TEXT NOT NULL,
            message TEXT NOT NULL,
            recovery_action TEXT,
            recovery_succeeded INTEGER,
            recorded_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS rejected_repositories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            github_id INTEGER NOT NULL,
            full_name TEXT NOT NULL,
            reason TEXT NOT NULL,
            discovery_mode TEXT,
            rejected_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS processed_telegram_updates (
            update_id INTEGER PRIMARY KEY,
            kind TEXT NOT NULL,
            processed_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_repos_viral_score
            ON repositories(viral_score DESC);
        CREATE INDEX IF NOT EXISTS idx_repos_owner
            ON repositories(owner);
        CREATE INDEX IF NOT EXISTS idx_repos_category
            ON repositories(discovery_category);
        CREATE INDEX IF NOT EXISTS idx_repos_mirror_sig
            ON repositories(mirror_signature);
        CREATE INDEX IF NOT EXISTS idx_repos_hidden_gem
            ON repositories(is_hidden_gem, gem_score DESC);
        CREATE INDEX IF NOT EXISTS idx_repos_velocity
            ON repositories(stars_per_day_measured DESC);
        CREATE INDEX IF NOT EXISTS idx_obs_observed_at
            ON repository_observations(observed_at);
        CREATE INDEX IF NOT EXISTS idx_dq_state_priority
            ON delivery_queue(state, priority DESC, next_run_at ASC);
        CREATE INDEX IF NOT EXISTS idx_dh_delivered_at
            ON delivery_history(delivered_at DESC);
        CREATE INDEX IF NOT EXISTS idx_sh_github_time
            ON screenshot_history(github_id, captured_at DESC);
        CREATE INDEX IF NOT EXISTS idx_wl_events_notified
            ON watchlist_events(notified, detected_at DESC);
        CREATE INDEX IF NOT EXISTS idx_blocklists_kind_type
            ON blocklists(list_kind, entry_type);
        CREATE INDEX IF NOT EXISTS idx_health_events_time
            ON health_events(recorded_at DESC);
        CREATE INDEX IF NOT EXISTS idx_rejected_time
            ON rejected_repositories(rejected_at DESC);
        CREATE INDEX IF NOT EXISTS idx_rejected_gid
            ON rejected_repositories(github_id);
        CREATE INDEX IF NOT EXISTS idx_task_queue_priority
            ON task_queue(task_type, status, priority DESC, next_run_at ASC);
        """
    )

    now = utc_now_iso()
    # Backfill delivery_history from v1.0.0 repositories (preserves all delivered IDs permanently).
    conn.execute(
        """
        INSERT OR IGNORE INTO delivery_history (
            github_id, full_name, url, telegram_chat_id, telegram_message_id,
            outcome, source, delivered_at, recorded_at
        )
        SELECT github_id, full_name, url, telegram_chat_id, telegram_message_id,
               delivery_status, 'discovery', COALESCE(delivered_at, last_seen_at), ?
        FROM repositories
        WHERE delivery_status IN ('delivered', 'uncertain')
        """,
        (now,),
    )

    # Backfill screenshot_history for already-captured screenshots.
    conn.execute(
        """
        INSERT INTO screenshot_history (
            github_id, full_name, preset, theme, backend, width, height,
            size_bytes, file_path, status, captured_at
        )
        SELECT github_id, full_name, 'default', 'dark', 'migrated', 1080, 1920,
               0, screenshot_path, screenshot_status, COALESCE(screenshot_captured_at, last_seen_at)
        FROM repositories
        WHERE screenshot_status IN ('captured', 'cleaned')
          AND NOT EXISTS (
              SELECT 1 FROM screenshot_history sh WHERE sh.github_id = repositories.github_id
          )
        """
    )

    # Backfill discovery_runs from v1.0.0 scan_runs.
    conn.execute(
        """
        INSERT INTO discovery_runs (
            started_at, finished_at, trigger, mode, status, discovered_count,
            duplicate_count, selected_count, screenshots_captured, delivered_count,
            failed_count, error
        )
        SELECT started_at, finished_at, trigger, 'balanced', status, discovered_count,
               duplicate_count, selected_count, screenshots_captured, delivered_count,
               failed_count, error
        FROM scan_runs
        WHERE NOT EXISTS (SELECT 1 FROM discovery_runs LIMIT 1)
        """
    )

    # Backfill delivery_queue from active v1.0.0 task_queue rows.
    conn.execute(
        """
        INSERT OR IGNORE INTO delivery_queue (
            github_id, state, priority, attempts, max_attempts,
            next_run_at, locked_at, worker_id, last_error, created_at, updated_at
        )
        SELECT github_id,
               CASE
                   WHEN task_type = 'screenshot' AND status = 'pending' THEN 'awaiting_screenshot'
                   WHEN task_type = 'screenshot' AND status = 'in_progress' THEN 'awaiting_screenshot'
                   WHEN task_type = 'delivery' AND status = 'pending' THEN 'awaiting_delivery'
                   WHEN task_type = 'delivery' AND status = 'in_progress' THEN 'sending'
                   WHEN task_type = 'delivery' AND status = 'completed' THEN 'delivered'
                   WHEN status = 'uncertain' THEN 'delivery_uncertain'
                   WHEN status = 'failed' THEN 'failed'
                   ELSE 'discovered'
               END,
               0, attempts, max_attempts, next_run_at, locked_at, worker_id,
               last_error, created_at, updated_at
        FROM task_queue
        WHERE status IN ('pending', 'in_progress', 'uncertain', 'failed')
        """
    )

    # Copy scheduler-relevant app_state keys into scheduler_state without removing app_state.
    conn.execute(
        """
        INSERT OR IGNORE INTO scheduler_state (key, value, updated_at)
        SELECT key, value, updated_at FROM app_state
        WHERE key IN ('paused', 'last_scan_at', 'next_scan_at', 'service_started_at', 'pending_scan_request')
        """
    )

    # Backfill repositories.queue_state from legacy v1.0.0 status columns.
    conn.execute(
        """
        UPDATE repositories
        SET queue_state = CASE
            WHEN delivery_status = 'delivered' THEN 'delivered'
            WHEN delivery_status = 'uncertain' THEN 'delivery_uncertain'
            WHEN delivery_status = 'in_progress' THEN 'sending'
            WHEN delivery_status = 'pending' THEN 'awaiting_delivery'
            WHEN delivery_status = 'failed' OR screenshot_status = 'failed' THEN 'failed'
            WHEN screenshot_status IN ('pending', 'in_progress') THEN 'awaiting_screenshot'
            WHEN screenshot_status = 'captured' THEN 'screenshot_ready'
            WHEN ranking_score IS NOT NULL AND ranking_score > 0 THEN 'ranked'
            ELSE 'discovered'
        END
        WHERE queue_state IS NULL OR queue_state = 'discovered'
        """
    )


MIGRATIONS: list[Migration] = [
    Migration(version=1, name="initial_schema", apply=_migration_001_initial),
    Migration(version=2, name="v1_1_0_advanced_schema", apply=_migration_002_v1_1_0),
]

LATEST_SCHEMA_VERSION = MIGRATIONS[-1].version


def get_schema_version(conn: sqlite3.Connection) -> int:
    """Return the highest applied migration version, or 0 if uninitialized."""
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
    ).fetchone()
    if row is None:
        return 0
    val = conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()
    return int(val[0]) if val else 0


def apply_migrations(
    conn: sqlite3.Connection,
    migrations: list[Migration] | None = None,
    *,
    before_upgrade: Callable[[int, int], None] | None = None,
) -> list[int]:
    """Apply all pending forward migrations transactionally and return applied versions."""
    active = sorted(migrations if migrations is not None else MIGRATIONS, key=lambda m: m.version)
    current = get_schema_version(conn)
    pending = [m for m in active if m.version > current]
    if not pending:
        return []

    if current > 0 and before_upgrade is not None:
        before_upgrade(current, pending[-1].version)

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            applied_at TEXT NOT NULL
        )
        """
    )
    if conn.in_transaction:
        conn.commit()
    applied_rows = conn.execute("SELECT version FROM schema_migrations").fetchall()
    applied_set = {int(r[0]) for r in applied_rows}
    newly_applied: list[int] = []

    for migration in active:
        if migration.version in applied_set:
            continue
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
        try:
            migration.apply(conn)
            conn.execute(
                "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                (migration.version, migration.name, utc_now_iso()),
            )
            if conn.in_transaction:
                conn.commit()
        except Exception:
            if conn.in_transaction:
                conn.rollback()
            raise
        newly_applied.append(migration.version)
    return newly_applied
