"""Persistent SQLite storage, deduplication, history, and atomic task queues."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from datetime import timedelta
from pathlib import Path
from typing import Any

from repoflux.migrations import apply_migrations, get_schema_version
from repoflux.security import ensure_private_dir
from repoflux.utils import to_iso, utc_now, utc_now_iso

# Delivery/selection statuses that count as already handled to prevent duplicates.
HANDLED_DELIVERY_STATUSES = frozenset({"pending", "in_progress", "delivered", "uncertain"})

# Intelligent delivery queue v1.1.0 lifecycle states.
QUEUE_STATES = frozenset(
    {
        "discovered",
        "ranked",
        "awaiting_screenshot",
        "screenshot_ready",
        "awaiting_delivery",
        "sending",
        "delivered",
        "retry_scheduled",
        "delivery_uncertain",
        "failed",
        "blocked",
    }
)


# Persistent multi-stage capture/packaging/delivery lifecycle states (v1.2.0).
PIPELINE_STAGES = frozenset(
    {
        "discovered",
        "awaiting_browser",
        "page_loading",
        "auto_scrolling",
        "full_page_capture",
        "vertical_screenshot_generation",
        "screenshot_validation",
        "folder_creation",
        "zip_packaging",
        "link_delivery_pending",
        "link_delivered",
        "archive_delivery_pending",
        "archive_delivered",
        "preview_delivery_pending",
        "fully_delivered",
        "retry_scheduled",
        "delivery_uncertain",
        "failed",
    }
)


class DatabaseError(RuntimeError):
    """Raised on persistent storage errors."""


class Database:
    """Thread-safe SQLite manager with WAL mode and atomic ``BEGIN IMMEDIATE`` transactions."""

    def __init__(self, db_path: Path | str, *, timeout: float = 15.0) -> None:
        self.db_path = Path(db_path)
        self.timeout = timeout
        self._local = threading.local()
        self._lock = threading.RLock()
        self._conns: list[sqlite3.Connection] = []

    def _connect(self) -> sqlite3.Connection:
        conn: sqlite3.Connection | None = getattr(self._local, "conn", None)
        if conn is not None:
            return conn
        ensure_private_dir(self.db_path.parent, mode=0o700)
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=self.timeout,
            isolation_level=None,  # Explicit transaction control.
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute(f"PRAGMA busy_timeout = {int(self.timeout * 1000)}")
        with suppress(OSError):
            os.chmod(self.db_path, 0o600)
        self._local.conn = conn
        with self._lock:
            self._conns.append(conn)
        return conn

    def initialize(self, *, backup_before_migration: bool = True) -> list[int]:
        """Open database and run all pending migrations.

        When upgrading an existing database (schema >= 1 -> newer), creates a verified
        online SQLite snapshot in ``../backups/`` (or alongside the DB) before applying.
        """
        existed = self.db_path.is_file() and self.db_path.stat().st_size > 0
        conn = self._connect()
        self.last_migration_backup: Path | None = None

        def _pre_upgrade(from_ver: int, to_ver: int) -> None:
            if not (backup_before_migration and existed):
                return
            stamp = utc_now().strftime("%Y%m%dT%H%M%SZ")
            backup_dir = (
                self.db_path.parent.parent / "backups"
                if self.db_path.parent.name == "data"
                else self.db_path.parent
            )
            ensure_private_dir(backup_dir, mode=0o700)
            target = backup_dir / f"pre-migration-v{from_ver}-to-v{to_ver}-{stamp}.db"
            self.backup_to(target)
            # Verify the snapshot before running DDL migrations.
            chk_conn = sqlite3.connect(str(target))
            try:
                rows = chk_conn.execute("PRAGMA integrity_check").fetchall()
                if [str(r[0]) for r in rows] != ["ok"]:
                    raise DatabaseError(f"Pre-migration backup failed integrity check: {target}")
            finally:
                chk_conn.close()
            self.last_migration_backup = target

        return apply_migrations(conn, before_upgrade=_pre_upgrade)

    def close(self) -> None:
        """Close all open SQLite connections managed by this instance."""
        with self._lock:
            for conn in list(self._conns):
                with suppress(sqlite3.Error):
                    conn.close()
            self._conns.clear()
        if hasattr(self._local, "conn"):
            delattr(self._local, "conn")

    @contextmanager
    def transaction(self, *, immediate: bool = True) -> Iterator[sqlite3.Connection]:
        """Execute a block inside an atomic SQLite transaction."""
        conn = self._connect()
        if conn.in_transaction:
            yield conn
            return
        begin_sql = "BEGIN IMMEDIATE" if immediate else "BEGIN"
        conn.execute(begin_sql)
        try:
            yield conn
            conn.execute("COMMIT")
        except Exception:
            with suppress(sqlite3.Error):
                conn.execute("ROLLBACK")
            raise

    @contextmanager
    def readonly(self) -> Iterator[sqlite3.Connection]:
        """Provide a connection for read queries."""
        yield self._connect()

    def schema_version(self) -> int:
        with self.readonly() as conn:
            return get_schema_version(conn)

    def check_integrity(self) -> tuple[bool, str]:
        """Run ``PRAGMA integrity_check`` and return ``(ok, detail)``."""
        try:
            with self.readonly() as conn:
                rows = conn.execute("PRAGMA integrity_check").fetchall()
                messages = [str(r[0]) for r in rows]
                ok = messages == ["ok"]
                return ok, "; ".join(messages)
        except sqlite3.Error as exc:
            return False, str(exc)

    def backup_to(self, dest_path: Path | str) -> Path:
        """Create a consistent snapshot using SQLite's online backup API."""
        target = Path(dest_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            target.unlink()
        src = self._connect()
        dst = sqlite3.connect(str(target))
        try:
            src.backup(dst)
            dst.commit()
        finally:
            dst.close()
        with suppress(OSError):
            os.chmod(target, 0o600)
        return target

    # ------------------------------------------------------------------
    # Repository persistence & deduplication
    # ------------------------------------------------------------------

    def get_repository(self, github_id: int) -> dict[str, Any] | None:
        with self.readonly() as conn:
            row = conn.execute(
                "SELECT * FROM repositories WHERE github_id = ?",
                (int(github_id),),
            ).fetchone()
            return dict(row) if row is not None else None

    def _get_repo_mirror_fields(self, repo: dict[str, Any]) -> tuple[Any, ...]:
        return (
            float(repo["viral_score"]) if repo.get("viral_score") is not None else None,
            repo.get("viral_tier"),
            json.dumps(repo["viral_breakdown"])
            if repo.get("viral_breakdown") is not None
            else None,
            repo.get("velocity_label"),
            float(repo["stars_per_day_measured"])
            if repo.get("stars_per_day_measured") is not None
            else None,
            int(bool(repo["has_readme"])) if repo.get("has_readme") is not None else None,
            int(repo["contributors_count"]) if repo.get("contributors_count") is not None else None,
            int(repo["release_count"]) if repo.get("release_count") is not None else None,
            repo.get("homepage"),
            repo.get("mirror_signature"),
            int(bool(repo.get("is_hidden_gem", False))),
            float(repo["gem_score"]) if repo.get("gem_score") is not None else None,
            repo.get("rejection_reason"),
            repo.get("queue_state"),
            float(repo.get("priority", 0.0)),
        )

    def _sync_delivery_queue(
        self,
        conn: sqlite3.Connection,
        github_id: int,
        *,
        state: str,
        priority: float | None = None,
        attempts: int | None = None,
        max_attempts: int = 5,
        next_run_at: str | None = None,
        locked_at: str | None = None,
        worker_id: str | None = None,
        last_error: str | None = None,
        now: str | None = None,
    ) -> None:
        if state not in QUEUE_STATES:
            return
        ts = now or utc_now_iso()
        existing = conn.execute(
            "SELECT priority, attempts, max_attempts FROM delivery_queue WHERE github_id = ?",
            (int(github_id),),
        ).fetchone()
        prio = (
            float(priority)
            if priority is not None
            else (float(existing["priority"]) if existing else 0.0)
        )
        att = (
            int(attempts)
            if attempts is not None
            else (int(existing["attempts"]) if existing else 0)
        )
        m_att = int(existing["max_attempts"]) if existing else int(max_attempts)
        n_run = next_run_at or ts
        conn.execute(
            """
            INSERT INTO delivery_queue (
                github_id, state, priority, attempts, max_attempts,
                next_run_at, locked_at, worker_id, last_error, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(github_id) DO UPDATE SET
                state = excluded.state,
                priority = CASE WHEN excluded.priority > delivery_queue.priority THEN excluded.priority ELSE delivery_queue.priority END,
                attempts = MAX(delivery_queue.attempts, excluded.attempts),
                next_run_at = excluded.next_run_at,
                locked_at = excluded.locked_at,
                worker_id = excluded.worker_id,
                last_error = excluded.last_error,
                updated_at = excluded.updated_at
            """,
            (
                int(github_id),
                state,
                prio,
                att,
                m_att,
                n_run,
                locked_at,
                worker_id,
                last_error,
                ts,
                ts,
            ),
        )
        conn.execute(
            "UPDATE repositories SET queue_state = ?, priority = ? WHERE github_id = ?",
            (state, prio, int(github_id)),
        )

    def upsert_repository(
        self,
        repo: dict[str, Any],
        *,
        category: str,
        categories: list[str] | None = None,
        discovery_mode: str = "category",
    ) -> tuple[dict[str, Any], bool, bool]:
        """Insert or update a repository keyed by unique ``github_id``.

        Returns ``(row_dict, is_new, was_renamed)``.
        """
        now = utc_now_iso()
        github_id = int(repo["github_id"])
        cat_list = sorted(set(categories or [category]))
        topics_json = json.dumps(repo.get("topics", []), ensure_ascii=False)

        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT * FROM repositories WHERE github_id = ?",
                (github_id,),
            ).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO repositories (
                        github_id, full_name, owner, name, url, description, language,
                        topics_json, stars, forks, open_issues, watchers, size_kb,
                        is_fork, is_archived, is_disabled, license_spdx, default_branch,
                        repo_created_at, repo_updated_at, repo_pushed_at,
                        latest_release_tag, latest_release_at,
                        discovery_category, discovery_categories_json, discovery_mode,
                        discovered_at, first_seen_at, last_seen_at
                    ) VALUES (
                        ?, ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?,
                        ?, ?, ?,
                        ?, ?,
                        ?, ?, ?,
                        ?, ?, ?
                    )
                    """,
                    (
                        github_id,
                        repo["full_name"],
                        repo["owner"],
                        repo["name"],
                        repo["url"],
                        repo.get("description"),
                        repo.get("language"),
                        topics_json,
                        int(repo.get("stars", 0)),
                        int(repo.get("forks", 0)),
                        int(repo.get("open_issues", 0)),
                        int(repo.get("watchers", 0)),
                        int(repo.get("size_kb", 0)),
                        1 if repo.get("is_fork") else 0,
                        1 if repo.get("is_archived") else 0,
                        1 if repo.get("is_disabled") else 0,
                        repo.get("license_spdx"),
                        repo.get("default_branch"),
                        repo.get("repo_created_at"),
                        repo.get("repo_updated_at"),
                        repo.get("repo_pushed_at"),
                        repo.get("latest_release_tag"),
                        repo.get("latest_release_at"),
                        category,
                        json.dumps(cat_list, ensure_ascii=False),
                        discovery_mode,
                        now,
                        now,
                        now,
                    ),
                )
                conn.execute(
                    """
                    INSERT OR IGNORE INTO repository_aliases (github_id, full_name, url, recorded_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (github_id, repo["full_name"], repo["url"], now),
                )
                row = conn.execute(
                    "SELECT * FROM repositories WHERE github_id = ?", (github_id,)
                ).fetchone()
                return dict(row), True, False

            prev_cats = set(json.loads(existing["discovery_categories_json"] or "[]"))
            merged_cats = sorted(prev_cats.union(cat_list))
            was_renamed = existing["full_name"] != repo["full_name"]
            if was_renamed:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO repository_aliases (github_id, full_name, url, recorded_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (github_id, repo["full_name"], repo["url"], now),
                )
            conn.execute(
                """
                UPDATE repositories SET
                    full_name = ?,
                    owner = ?,
                    name = ?,
                    url = ?,
                    description = ?,
                    language = ?,
                    topics_json = ?,
                    stars = ?,
                    forks = ?,
                    open_issues = ?,
                    watchers = ?,
                    size_kb = ?,
                    is_fork = ?,
                    is_archived = ?,
                    is_disabled = ?,
                    license_spdx = ?,
                    default_branch = ?,
                    repo_updated_at = ?,
                    repo_pushed_at = ?,
                    latest_release_tag = COALESCE(?, latest_release_tag),
                    latest_release_at = COALESCE(?, latest_release_at),
                    discovery_categories_json = ?,
                    last_seen_at = ?
                WHERE github_id = ?
                """,
                (
                    repo["full_name"],
                    repo["owner"],
                    repo["name"],
                    repo["url"],
                    repo.get("description"),
                    repo.get("language"),
                    topics_json,
                    int(repo.get("stars", 0)),
                    int(repo.get("forks", 0)),
                    int(repo.get("open_issues", 0)),
                    int(repo.get("watchers", 0)),
                    int(repo.get("size_kb", 0)),
                    1 if repo.get("is_fork") else 0,
                    1 if repo.get("is_archived") else 0,
                    1 if repo.get("is_disabled") else 0,
                    repo.get("license_spdx"),
                    repo.get("default_branch"),
                    repo.get("repo_updated_at"),
                    repo.get("repo_pushed_at"),
                    repo.get("latest_release_tag"),
                    repo.get("latest_release_at"),
                    json.dumps(merged_cats, ensure_ascii=False),
                    now,
                    github_id,
                ),
            )
            row = conn.execute(
                "SELECT * FROM repositories WHERE github_id = ?", (github_id,)
            ).fetchone()
            return dict(row), False, was_renamed

    def record_observation(
        self,
        github_id: int,
        *,
        stars: int,
        forks: int,
        open_issues: int = 0,
        watchers: int = 0,
        pushed_at: str | None = None,
        latest_release_tag: str | None = None,
        observed_at: str | None = None,
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO repository_observations (
                    github_id, observed_at, stars, forks, open_issues, watchers,
                    pushed_at, latest_release_tag
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(github_id),
                    observed_at or utc_now_iso(),
                    int(stars),
                    int(forks),
                    int(open_issues),
                    int(watchers),
                    pushed_at,
                    latest_release_tag,
                ),
            )

    def get_latest_observation(self, github_id: int) -> dict[str, Any] | None:
        with self.readonly() as conn:
            row = conn.execute(
                """
                SELECT * FROM repository_observations
                WHERE github_id = ?
                ORDER BY observed_at DESC, id DESC
                LIMIT 1
                """,
                (int(github_id),),
            ).fetchone()
            return dict(row) if row is not None else None

    def get_observations(self, github_id: int, limit: int = 20) -> list[dict[str, Any]]:
        with self.readonly() as conn:
            rows = conn.execute(
                """
                SELECT * FROM repository_observations
                WHERE github_id = ?
                ORDER BY observed_at DESC, id DESC
                LIMIT ?
                """,
                (int(github_id), int(limit)),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_aliases(self, github_id: int) -> list[dict[str, Any]]:
        with self.readonly() as conn:
            rows = conn.execute(
                "SELECT * FROM repository_aliases WHERE github_id = ? ORDER BY recorded_at ASC",
                (int(github_id),),
            ).fetchall()
            return [dict(r) for r in rows]

    def is_duplicate_handled(self, github_id: int) -> bool:
        """Return True if *github_id* has already been selected, delivered, uncertain, or queued."""
        with self.readonly() as conn:
            row = conn.execute(
                "SELECT selected, delivery_status FROM repositories WHERE github_id = ?",
                (int(github_id),),
            ).fetchone()
            if row is None:
                return False
            if row["delivery_status"] in HANDLED_DELIVERY_STATUSES:
                return True
            if int(row["selected"]) == 1:
                return True
            q = conn.execute(
                """
                SELECT 1 FROM task_queue
                WHERE github_id = ? AND status IN ('pending', 'in_progress', 'completed', 'uncertain')
                LIMIT 1
                """,
                (int(github_id),),
            ).fetchone()
            return q is not None

    def update_ranking(
        self,
        github_id: int,
        *,
        score: float,
        breakdown: dict[str, Any],
        primary_category: str | None = None,
        latest_release_tag: str | None = None,
        latest_release_at: str | None = None,
        viral_score: float | None = None,
        viral_tier: str | None = None,
        viral_breakdown: dict[str, Any] | None = None,
        velocity_label: str | None = None,
        stars_per_day_measured: float | None = None,
        is_hidden_gem: bool | None = None,
        gem_score: float | None = None,
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                UPDATE repositories SET
                    ranking_score = ?,
                    ranking_breakdown_json = ?,
                    discovery_category = COALESCE(?, discovery_category),
                    latest_release_tag = COALESCE(?, latest_release_tag),
                    latest_release_at = COALESCE(?, latest_release_at),
                    viral_score = COALESCE(?, viral_score),
                    viral_tier = COALESCE(?, viral_tier),
                    viral_breakdown_json = COALESCE(?, viral_breakdown_json),
                    velocity_label = COALESCE(?, velocity_label),
                    stars_per_day_measured = COALESCE(?, stars_per_day_measured),
                    is_hidden_gem = COALESCE(?, is_hidden_gem),
                    gem_score = COALESCE(?, gem_score),
                    queue_state = CASE
                        WHEN queue_state IS NULL OR queue_state = 'discovered' THEN 'ranked'
                        ELSE queue_state
                    END
                WHERE github_id = ?
                """,
                (
                    float(score),
                    json.dumps(breakdown, ensure_ascii=False),
                    primary_category,
                    latest_release_tag,
                    latest_release_at,
                    float(viral_score) if viral_score is not None else None,
                    viral_tier,
                    json.dumps(viral_breakdown, ensure_ascii=False)
                    if viral_breakdown is not None
                    else None,
                    velocity_label,
                    float(stars_per_day_measured) if stars_per_day_measured is not None else None,
                    int(bool(is_hidden_gem)) if is_hidden_gem is not None else None,
                    float(gem_score) if gem_score is not None else None,
                    int(github_id),
                ),
            )

    def select_and_enqueue_screenshot(
        self,
        github_id: int,
        *,
        max_attempts: int = 5,
        enqueue_screenshot: bool = True,
        priority: float | None = None,
    ) -> bool:
        """Atomically mark a repository selected and enqueue screenshot capture if not already handled."""
        now = utc_now_iso()
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT selected, delivery_status, viral_score, ranking_score FROM repositories WHERE github_id = ?",
                (int(github_id),),
            ).fetchone()
            if row is None:
                return False
            if int(row["selected"]) == 1 or row["delivery_status"] in HANDLED_DELIVERY_STATUSES:
                return False
            prio = float(
                priority
                if priority is not None
                else (
                    row["viral_score"]
                    if row["viral_score"] is not None
                    else (row["ranking_score"] or 0.0)
                )
            )
            shot_status = "pending" if enqueue_screenshot else "skipped"
            conn.execute(
                """
                UPDATE repositories SET
                    selected = 1,
                    selected_at = ?,
                    screenshot_status = ?,
                    priority = ?,
                    last_error = NULL
                WHERE github_id = ?
                """,
                (now, shot_status, prio, int(github_id)),
            )
            if enqueue_screenshot:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO task_queue (
                        github_id, task_type, status, attempts, max_attempts,
                        next_run_at, created_at, updated_at, priority, lifecycle_state
                    ) VALUES (?, 'screenshot', 'pending', 0, ?, ?, ?, ?, ?, 'awaiting_screenshot')
                    """,
                    (int(github_id), int(max_attempts), now, now, now, prio),
                )
                self._sync_delivery_queue(
                    conn, int(github_id), state="awaiting_screenshot", priority=prio, now=now
                )
            return True

    # ------------------------------------------------------------------
    # Persistent atomic task queue
    # ------------------------------------------------------------------

    def enqueue_task(
        self,
        github_id: int,
        task_type: str,
        *,
        max_attempts: int = 5,
        delay_seconds: float = 0.0,
        reset_if_exists: bool = False,
    ) -> bool:
        now_dt = utc_now()
        now = to_iso(now_dt) or utc_now_iso()
        next_run = to_iso(now_dt + timedelta(seconds=max(0.0, delay_seconds))) or now
        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT id, status FROM task_queue WHERE github_id = ? AND task_type = ?",
                (int(github_id), task_type),
            ).fetchone()
            if existing is not None:
                if not reset_if_exists:
                    return False
                conn.execute(
                    """
                    UPDATE task_queue SET
                        status = 'pending',
                        next_run_at = ?,
                        locked_at = NULL,
                        worker_id = NULL,
                        max_attempts = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (next_run, int(max_attempts), now, int(existing["id"])),
                )
                return True
            conn.execute(
                """
                INSERT INTO task_queue (
                    github_id, task_type, status, attempts, max_attempts,
                    next_run_at, created_at, updated_at
                ) VALUES (?, ?, 'pending', 0, ?, ?, ?, ?)
                """,
                (int(github_id), task_type, int(max_attempts), next_run, now, now),
            )
            return True

    def claim_next_task(self, task_type: str, worker_id: str) -> dict[str, Any] | None:
        """Atomically claim the next due pending task for *task_type*."""
        now = utc_now_iso()
        with self.transaction() as conn:
            row = conn.execute(
                """
                SELECT q.*, r.full_name, r.owner, r.name, r.url,
                       r.screenshot_path, r.folder_path, r.delivery_status,
                       r.screenshot_status, r.stars, r.ranking_score, r.viral_score
                FROM task_queue q
                JOIN repositories r ON r.github_id = q.github_id
                WHERE q.task_type = ?
                  AND q.status = 'pending'
                  AND q.next_run_at <= ?
                ORDER BY q.priority DESC, q.next_run_at ASC, q.id ASC
                LIMIT 1
                """,
                (task_type, now),
            ).fetchone()
            if row is None:
                return None
            updated = conn.execute(
                """
                UPDATE task_queue SET
                    status = 'in_progress',
                    locked_at = ?,
                    worker_id = ?,
                    updated_at = ?
                WHERE id = ? AND status = 'pending'
                """,
                (now, worker_id, now, int(row["id"])),
            )
            if updated.rowcount != 1:
                return None
            if task_type == "screenshot":
                conn.execute(
                    "UPDATE repositories SET screenshot_status = 'in_progress' WHERE github_id = ?",
                    (int(row["github_id"]),),
                )
            elif task_type == "delivery":
                conn.execute(
                    "UPDATE repositories SET delivery_status = 'in_progress' WHERE github_id = ?",
                    (int(row["github_id"]),),
                )
                self._sync_delivery_queue(
                    conn,
                    int(row["github_id"]),
                    state="sending",
                    attempts=int(row["attempts"]) + 1,
                    now=now,
                )
            data = dict(row)
            data["status"] = "in_progress"
            return data

    def complete_screenshot_task(
        self,
        task_id: int,
        github_id: int,
        *,
        folder_path: str,
        screenshot_path: str,
        enqueue_delivery: bool = True,
        max_delivery_attempts: int = 5,
    ) -> None:
        now = utc_now_iso()
        with self.transaction() as conn:
            conn.execute(
                """
                UPDATE task_queue SET
                    status = 'completed',
                    locked_at = NULL,
                    worker_id = NULL,
                    last_error = NULL,
                    updated_at = ?
                WHERE id = ?
                """,
                (now, int(task_id)),
            )
            delivery_status = "pending" if enqueue_delivery else "skipped"
            conn.execute(
                """
                UPDATE repositories SET
                    folder_path = ?,
                    screenshot_status = 'captured',
                    screenshot_path = ?,
                    screenshot_captured_at = ?,
                    delivery_status = CASE
                        WHEN delivery_status IN ('delivered', 'uncertain') THEN delivery_status
                        ELSE ?
                    END,
                    last_error = NULL
                WHERE github_id = ?
                """,
                (folder_path, screenshot_path, now, delivery_status, int(github_id)),
            )
            if enqueue_delivery:
                prio_row = conn.execute(
                    "SELECT COALESCE(NULLIF(priority, 0), viral_score, ranking_score, 0.0) FROM repositories WHERE github_id = ?",
                    (int(github_id),),
                ).fetchone()
                prio = float(prio_row[0]) if prio_row else 0.0
                conn.execute(
                    """
                    INSERT OR IGNORE INTO task_queue (
                        github_id, task_type, status, attempts, max_attempts,
                        next_run_at, created_at, updated_at, priority, lifecycle_state
                    ) VALUES (?, 'delivery', 'pending', 0, ?, ?, ?, ?, ?, 'awaiting_delivery')
                    """,
                    (int(github_id), int(max_delivery_attempts), now, now, now, prio),
                )
                self._sync_delivery_queue(
                    conn,
                    int(github_id),
                    state="awaiting_delivery",
                    priority=prio,
                    now=now,
                )
            else:
                self._sync_delivery_queue(
                    conn,
                    int(github_id),
                    state="screenshot_ready",
                    now=now,
                )

    def complete_delivery_task(
        self,
        task_id: int,
        github_id: int,
        *,
        message_id: int | None,
        chat_id: str,
    ) -> None:
        now = utc_now_iso()
        with self.transaction() as conn:
            conn.execute(
                """
                UPDATE task_queue SET
                    status = 'completed',
                    locked_at = NULL,
                    worker_id = NULL,
                    last_error = NULL,
                    lifecycle_state = 'delivered',
                    updated_at = ?
                WHERE id = ?
                """,
                (now, int(task_id)),
            )
            conn.execute(
                """
                UPDATE repositories SET
                    delivery_status = 'delivered',
                    telegram_message_id = ?,
                    telegram_chat_id = ?,
                    delivered_at = ?,
                    last_error = NULL
                WHERE github_id = ?
                """,
                (message_id, str(chat_id), now, int(github_id)),
            )
            self._sync_delivery_queue(conn, int(github_id), state="delivered", now=now)
            repo_row = conn.execute(
                "SELECT full_name, url FROM repositories WHERE github_id = ?",
                (int(github_id),),
            ).fetchone()
            conn.execute(
                """
                INSERT INTO delivery_history (
                    github_id, full_name, url, telegram_chat_id, telegram_message_id,
                    outcome, source, delivered_at, recorded_at
                ) VALUES (?, ?, ?, ?, ?, 'delivered', 'discovery', ?, ?)
                """,
                (
                    int(github_id),
                    repo_row["full_name"] if repo_row else str(github_id),
                    repo_row["url"] if repo_row else "",
                    str(chat_id),
                    message_id,
                    now,
                    now,
                ),
            )

    def mark_delivery_uncertain(self, task_id: int, github_id: int, error: str) -> None:
        """Record an ambiguous delivery outcome so RepoFlux does not blindly resend."""
        now = utc_now_iso()
        with self.transaction() as conn:
            conn.execute(
                """
                UPDATE task_queue SET
                    status = 'uncertain',
                    attempts = attempts + 1,
                    locked_at = NULL,
                    worker_id = NULL,
                    last_error = ?,
                    lifecycle_state = 'delivery_uncertain',
                    updated_at = ?
                WHERE id = ?
                """,
                (error[:1000], now, int(task_id)),
            )
            conn.execute(
                """
                UPDATE repositories SET
                    delivery_status = 'uncertain',
                    retry_attempts = retry_attempts + 1,
                    last_error = ?
                WHERE github_id = ?
                """,
                (error[:1000], int(github_id)),
            )
            self._sync_delivery_queue(
                conn,
                int(github_id),
                state="delivery_uncertain",
                last_error=error[:1000],
                now=now,
            )

    def fail_task(
        self,
        task_id: int,
        github_id: int,
        task_type: str,
        *,
        error: str,
        retryable: bool = True,
        retry_delay_seconds: float = 60.0,
        count_attempt: bool = True,
    ) -> str:
        """Schedule retry or mark task permanently failed; returns new task status."""
        now_dt = utc_now()
        now = to_iso(now_dt) or utc_now_iso()
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT attempts, max_attempts FROM task_queue WHERE id = ?",
                (int(task_id),),
            ).fetchone()
            attempts = int(row["attempts"]) if row else 0
            max_attempts = int(row["max_attempts"]) if row else 5
            new_attempts = attempts + (1 if count_attempt else 0)
            if retryable and new_attempts < max_attempts:
                new_status = "pending"
                next_run = to_iso(now_dt + timedelta(seconds=max(1.0, retry_delay_seconds))) or now
            else:
                new_status = "failed"
                next_run = now
            conn.execute(
                """
                UPDATE task_queue SET
                    status = ?,
                    attempts = ?,
                    next_run_at = ?,
                    locked_at = NULL,
                    worker_id = NULL,
                    last_error = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (new_status, new_attempts, next_run, error[:1000], now, int(task_id)),
            )
            col = "screenshot_status" if task_type == "screenshot" else "delivery_status"
            repo_status = "pending" if new_status == "pending" else "failed"
            conn.execute(
                f"UPDATE repositories SET {col} = ?, retry_attempts = retry_attempts + ?, last_error = ? WHERE github_id = ?",  # noqa: S608  # nosec B608
                (repo_status, 1 if count_attempt else 0, error[:1000], int(github_id)),
            )
            q_state = "retry_scheduled" if new_status == "pending" else "failed"
            self._sync_delivery_queue(
                conn,
                int(github_id),
                state=q_state,
                attempts=new_attempts,
                next_run_at=next_run,
                last_error=error[:1000],
                now=now,
            )
            return new_status

    def recover_stale_tasks(self, stale_seconds: int = 600) -> dict[str, int]:
        """Recover tasks left ``in_progress`` after an unexpected crash or reboot.

        Screenshot tasks are safely re-queued. Delivery tasks are marked ``uncertain``
        because Telegram may have already received the request before the crash.
        """
        cutoff = to_iso(utc_now() - timedelta(seconds=max(30, stale_seconds))) or utc_now_iso()
        now = utc_now_iso()
        counts = {"screenshot_requeued": 0, "delivery_uncertain": 0}
        with self.transaction() as conn:
            rows = conn.execute(
                """
                SELECT id, github_id, task_type FROM task_queue
                WHERE status = 'in_progress' AND locked_at IS NOT NULL AND locked_at <= ?
                """,
                (cutoff,),
            ).fetchall()
            for row in rows:
                tid = int(row["id"])
                gid = int(row["github_id"])
                if row["task_type"] == "screenshot":
                    conn.execute(
                        """
                        UPDATE task_queue SET
                            status = 'pending', locked_at = NULL, worker_id = NULL,
                            next_run_at = ?, last_error = 'Recovered after stale lock', updated_at = ?
                        WHERE id = ?
                        """,
                        (now, now, tid),
                    )
                    conn.execute(
                        "UPDATE repositories SET screenshot_status = 'pending' WHERE github_id = ?",
                        (gid,),
                    )
                    self._sync_delivery_queue(
                        conn,
                        gid,
                        state="retry_scheduled",
                        next_run_at=now,
                        last_error="Recovered after stale lock",
                        now=now,
                    )
                    counts["screenshot_requeued"] += 1
                elif row["task_type"] == "delivery":
                    msg = "Process terminated while Telegram delivery was in flight; verify before resending."
                    conn.execute(
                        """
                        UPDATE task_queue SET
                            status = 'uncertain', locked_at = NULL, worker_id = NULL,
                            last_error = ?, lifecycle_state = 'delivery_uncertain', updated_at = ?
                        WHERE id = ?
                        """,
                        (msg, now, tid),
                    )
                    conn.execute(
                        "UPDATE repositories SET delivery_status = 'uncertain', last_error = ? WHERE github_id = ?",
                        (msg, gid),
                    )
                    self._sync_delivery_queue(
                        conn, gid, state="delivery_uncertain", last_error=msg, now=now
                    )
                    counts["delivery_uncertain"] += 1
        return counts

    def list_queue(
        self,
        *,
        task_type: str | None = None,
        statuses: tuple[str, ...] = ("pending", "in_progress", "failed", "uncertain"),
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        placeholders = ",".join("?" for _ in statuses)
        params: list[Any] = list(statuses)
        where = f"q.status IN ({placeholders})"
        if task_type:
            where += " AND q.task_type = ?"
            params.append(task_type)
        params.append(int(limit))
        with self.readonly() as conn:
            rows = conn.execute(
                f"""
                SELECT q.*, r.full_name, r.url
                FROM task_queue q
                JOIN repositories r ON r.github_id = q.github_id
                WHERE {where}
                ORDER BY q.updated_at DESC, q.id DESC
                LIMIT ?
                """,  # noqa: S608  # nosec B608
                params,
            ).fetchall()
            return [dict(r) for r in rows]

    def retry_failed_tasks(self, github_id: int | None = None) -> int:
        now = utc_now_iso()
        with self.transaction() as conn:
            if github_id is not None:
                rows = conn.execute(
                    "SELECT id, github_id, task_type FROM task_queue WHERE github_id = ? AND status = 'failed'",
                    (int(github_id),),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, github_id, task_type FROM task_queue WHERE status = 'failed'"
                ).fetchall()
            for row in rows:
                conn.execute(
                    """
                    UPDATE task_queue SET
                        status = 'pending', attempts = 0, next_run_at = ?,
                        locked_at = NULL, worker_id = NULL, updated_at = ?
                    WHERE id = ?
                    """,
                    (now, now, int(row["id"])),
                )
                col = "screenshot_status" if row["task_type"] == "screenshot" else "delivery_status"
                conn.execute(
                    f"UPDATE repositories SET {col} = 'pending' WHERE github_id = ?",  # noqa: S608  # nosec B608
                    (int(row["github_id"]),),
                )
                q_state = (
                    "awaiting_screenshot"
                    if row["task_type"] == "screenshot"
                    else "awaiting_delivery"
                )
                self._sync_delivery_queue(
                    conn, int(row["github_id"]), state=q_state, next_run_at=now, now=now
                )
            return len(rows)

    def resolve_uncertain_delivery(self, github_id: int, resolution: str) -> bool:
        """Manually resolve an uncertain delivery as ``delivered``, ``retry``, or ``skip``."""
        now = utc_now_iso()
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT id FROM task_queue WHERE github_id = ? AND task_type = 'delivery'",
                (int(github_id),),
            ).fetchone()
            if row is None:
                return False
            if resolution == "delivered":
                conn.execute(
                    "UPDATE task_queue SET status = 'completed', lifecycle_state = 'delivered', last_error = NULL, updated_at = ? WHERE id = ?",
                    (now, int(row["id"])),
                )
                conn.execute(
                    "UPDATE repositories SET delivery_status = 'delivered', queue_state = 'delivered', delivered_at = COALESCE(delivered_at, ?), last_error = NULL WHERE github_id = ?",
                    (now, int(github_id)),
                )
                self._sync_delivery_queue(conn, int(github_id), state="delivered", last_error=None)
                conn.execute(
                    """
                    INSERT INTO delivery_history (
                        github_id, full_name, url, telegram_chat_id, telegram_message_id,
                        outcome, source, delivered_at, recorded_at
                    )
                    SELECT github_id, full_name, url, telegram_chat_id, telegram_message_id,
                           'delivered', 'manual_resolve', COALESCE(delivered_at, ?), ?
                    FROM repositories WHERE github_id = ?
                    ON CONFLICT(github_id) DO UPDATE SET
                        outcome = 'delivered',
                        delivered_at = COALESCE(delivery_history.delivered_at, excluded.delivered_at),
                        recorded_at = excluded.recorded_at
                    """,
                    (now, now, int(github_id)),
                )
            elif resolution == "retry":
                conn.execute(
                    "UPDATE task_queue SET status = 'pending', lifecycle_state = 'awaiting_delivery', attempts = 0, next_run_at = ?, updated_at = ? WHERE id = ?",
                    (now, now, int(row["id"])),
                )
                conn.execute(
                    "UPDATE repositories SET delivery_status = 'pending', queue_state = 'awaiting_delivery', last_error = NULL WHERE github_id = ?",
                    (int(github_id),),
                )
                self._sync_delivery_queue(
                    conn,
                    int(github_id),
                    state="awaiting_delivery",
                    attempts=0,
                    next_run_at=now,
                    last_error=None,
                )
            elif resolution == "skip":
                conn.execute(
                    "UPDATE task_queue SET status = 'failed', lifecycle_state = 'failed', last_error = 'Manually skipped', updated_at = ? WHERE id = ?",
                    (now, int(row["id"])),
                )
                conn.execute(
                    "UPDATE repositories SET delivery_status = 'skipped', queue_state = 'failed', last_error = 'Manually skipped' WHERE github_id = ?",
                    (int(github_id),),
                )
                self._sync_delivery_queue(
                    conn,
                    int(github_id),
                    state="failed",
                    last_error="Manually skipped",
                )
            else:
                raise ValueError(f"Unsupported resolution: {resolution!r}")
            return True

    def clear_failed_tasks(self) -> int:
        with self.transaction() as conn:
            cur = conn.execute("DELETE FROM task_queue WHERE status = 'failed'")
            return int(cur.rowcount)

    def next_due_task_time(self) -> str | None:
        with self.readonly() as conn:
            row = conn.execute(
                "SELECT MIN(next_run_at) FROM task_queue WHERE status = 'pending'"
            ).fetchone()
            return str(row[0]) if row and row[0] else None

    # ------------------------------------------------------------------
    # Scan runs, HTTP cache, app state, cleanup queries, stats
    # ------------------------------------------------------------------

    def start_scan_run(self, trigger: str) -> int:
        with self.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO scan_runs (started_at, trigger, status) VALUES (?, ?, 'running')",
                (utc_now_iso(), trigger),
            )
            return int(cur.lastrowid)

    def finish_scan_run(
        self,
        run_id: int,
        *,
        status: str,
        discovered_count: int = 0,
        duplicate_count: int = 0,
        selected_count: int = 0,
        screenshots_captured: int = 0,
        delivered_count: int = 0,
        failed_count: int = 0,
        error: str | None = None,
    ) -> None:
        now = utc_now_iso()
        with self.transaction() as conn:
            conn.execute(
                """
                UPDATE scan_runs SET
                    finished_at = ?, status = ?, discovered_count = ?, duplicate_count = ?,
                    selected_count = ?, screenshots_captured = ?, delivered_count = ?,
                    failed_count = ?, error = ?
                WHERE id = ?
                """,
                (
                    now,
                    status,
                    int(discovered_count),
                    int(duplicate_count),
                    int(selected_count),
                    int(screenshots_captured),
                    int(delivered_count),
                    int(failed_count),
                    error[:1000] if error else None,
                    int(run_id),
                ),
            )

    def get_http_cache(self, cache_key: str) -> dict[str, Any] | None:
        with self.readonly() as conn:
            row = conn.execute(
                "SELECT * FROM http_cache WHERE cache_key = ?", (cache_key,)
            ).fetchone()
            return dict(row) if row is not None else None

    def set_http_cache(
        self,
        cache_key: str,
        *,
        response_json: str,
        etag: str | None = None,
        last_modified: str | None = None,
        ttl_seconds: int = 1800,
    ) -> None:
        now_dt = utc_now()
        now = to_iso(now_dt) or utc_now_iso()
        expires = to_iso(now_dt + timedelta(seconds=max(0, ttl_seconds))) or now
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO http_cache (cache_key, etag, last_modified, response_json, cached_at, expires_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    etag = excluded.etag,
                    last_modified = excluded.last_modified,
                    response_json = excluded.response_json,
                    cached_at = excluded.cached_at,
                    expires_at = excluded.expires_at
                """,
                (cache_key, etag, last_modified, response_json, now, expires),
            )

    def purge_expired_http_cache(self) -> int:
        # Keep recently expired entries briefly (24h) for ETag conditional revalidation.
        cutoff = to_iso(utc_now() - timedelta(hours=24)) or utc_now_iso()
        with self.transaction() as conn:
            cur = conn.execute("DELETE FROM http_cache WHERE expires_at < ?", (cutoff,))
            return int(cur.rowcount)

    def set_state(self, key: str, value: Any) -> None:
        encoded = value if isinstance(value, str) else json.dumps(value)
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO app_state (key, value, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (key, encoded, utc_now_iso()),
            )

    def get_state(self, key: str, default: Any = None) -> Any:
        with self.readonly() as conn:
            row = conn.execute("SELECT value FROM app_state WHERE key = ?", (key,)).fetchone()
            return row["value"] if row is not None else default

    def get_state_json(self, key: str, default: Any = None) -> Any:
        raw = self.get_state(key)
        if raw is None:
            return default
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return default

    def delete_state(self, key: str) -> None:
        with self.transaction() as conn:
            conn.execute("DELETE FROM app_state WHERE key = ?", (key,))

    def increment_state_int(self, key: str, delta: int = 1) -> int:
        with self.transaction() as conn:
            row = conn.execute("SELECT value FROM app_state WHERE key = ?", (key,)).fetchone()
            current = int(row["value"]) if row and str(row["value"]).lstrip("-").isdigit() else 0
            new_val = current + int(delta)
            conn.execute(
                """
                INSERT INTO app_state (key, value, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (key, str(new_val), utc_now_iso()),
            )
            return new_val

    def get_delivered_screenshots_before(self, cutoff_iso: str) -> list[dict[str, Any]]:
        """Return ONLY delivered repositories with screenshots older than *cutoff_iso*."""
        with self.readonly() as conn:
            rows = conn.execute(
                """
                SELECT github_id, full_name, folder_path, screenshot_path, delivered_at
                FROM repositories
                WHERE delivery_status = 'delivered'
                  AND delivered_at IS NOT NULL
                  AND delivered_at < ?
                  AND screenshot_path IS NOT NULL
                ORDER BY delivered_at ASC
                """,
                (cutoff_iso,),
            ).fetchall()
            return [dict(r) for r in rows]

    def mark_screenshot_cleaned(self, github_id: int) -> None:
        """Clear screenshot path after cleanup while preserving duplicate history row."""
        with self.transaction() as conn:
            conn.execute(
                """
                UPDATE repositories SET
                    screenshot_status = 'cleaned',
                    screenshot_path = NULL
                WHERE github_id = ? AND delivery_status = 'delivered'
                """,
                (int(github_id),),
            )

    def get_latest_delivered(self) -> dict[str, Any] | None:
        with self.readonly() as conn:
            row = conn.execute(
                """
                SELECT * FROM repositories
                WHERE delivery_status = 'delivered'
                ORDER BY delivered_at DESC, id DESC
                LIMIT 1
                """
            ).fetchone()
            return dict(row) if row is not None else None

    def get_stats(self) -> dict[str, Any]:
        today_prefix = utc_now().strftime("%Y-%m-%d")
        with self.readonly() as conn:
            total = int(conn.execute("SELECT COUNT(*) FROM repositories").fetchone()[0])
            today = int(
                conn.execute(
                    "SELECT COUNT(*) FROM repositories WHERE discovered_at LIKE ?",
                    (f"{today_prefix}%",),
                ).fetchone()[0]
            )
            selected = int(
                conn.execute("SELECT COUNT(*) FROM repositories WHERE selected = 1").fetchone()[0]
            )
            screenshots_captured = int(
                conn.execute(
                    "SELECT COUNT(*) FROM repositories WHERE screenshot_status IN ('captured', 'cleaned')"
                ).fetchone()[0]
            )
            delivered = int(
                conn.execute(
                    "SELECT COUNT(*) FROM repositories WHERE delivery_status = 'delivered'"
                ).fetchone()[0]
            )
            delivered_today = int(
                conn.execute(
                    "SELECT COUNT(*) FROM repositories WHERE delivery_status = 'delivered' AND delivered_at LIKE ?",
                    (f"{today_prefix}%",),
                ).fetchone()[0]
            )
            uncertain = int(
                conn.execute(
                    "SELECT COUNT(*) FROM repositories WHERE delivery_status = 'uncertain'"
                ).fetchone()[0]
            )
            failed_ops = int(
                conn.execute("SELECT COUNT(*) FROM task_queue WHERE status = 'failed'").fetchone()[
                    0
                ]
            )
            pending_screenshots = int(
                conn.execute(
                    "SELECT COUNT(*) FROM task_queue WHERE task_type = 'screenshot' AND status IN ('pending', 'in_progress')"
                ).fetchone()[0]
            )
            pending_deliveries = int(
                conn.execute(
                    "SELECT COUNT(*) FROM task_queue WHERE task_type = 'delivery' AND status IN ('pending', 'in_progress')"
                ).fetchone()[0]
            )
            total_scans = int(conn.execute("SELECT COUNT(*) FROM scan_runs").fetchone()[0])
            observations = int(
                conn.execute("SELECT COUNT(*) FROM repository_observations").fetchone()[0]
            )
            dup_row = conn.execute(
                "SELECT value FROM app_state WHERE key = 'duplicates_skipped_total'"
            ).fetchone()
            duplicates_skipped = int(dup_row[0]) if dup_row and str(dup_row[0]).isdigit() else 0
            rejected_total = int(
                conn.execute("SELECT COUNT(*) FROM rejected_repositories").fetchone()[0]
            )
            favorites_count = int(conn.execute("SELECT COUNT(*) FROM favorites").fetchone()[0])
            watchlist_count = int(
                conn.execute("SELECT COUNT(*) FROM watchlists WHERE enabled = 1").fetchone()[0]
            )
            blocklist_count = int(
                conn.execute(
                    "SELECT COUNT(*) FROM blocklists WHERE list_kind = 'block'"
                ).fetchone()[0]
            )

        return {
            "discovered_today": today,
            "discovered_overall": total,
            "selected_overall": selected,
            "screenshots_captured": screenshots_captured,
            "messages_delivered": delivered,
            "delivered_today": delivered_today,
            "duplicates_skipped": duplicates_skipped,
            "rejected_total": rejected_total,
            "failed_operations": failed_ops,
            "uncertain_deliveries": uncertain,
            "pending_screenshots": pending_screenshots,
            "pending_deliveries": pending_deliveries,
            "total_scans": total_scans,
            "observations_recorded": observations,
            "favorites_count": favorites_count,
            "watchlist_count": watchlist_count,
            "blocklist_count": blocklist_count,
        }

    # ------------------------------------------------------------------
    # v1.1.0 — Enrichment, mirrors, observations, queue & analytics
    # ------------------------------------------------------------------

    def update_repository_enrichment(
        self,
        github_id: int,
        *,
        has_readme: bool | None = None,
        contributors_count: int | None = None,
        release_count: int | None = None,
        homepage: str | None = None,
        mirror_signature: str | None = None,
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                UPDATE repositories SET
                    has_readme = COALESCE(?, has_readme),
                    contributors_count = COALESCE(?, contributors_count),
                    release_count = COALESCE(?, release_count),
                    homepage = COALESCE(?, homepage),
                    mirror_signature = COALESCE(?, mirror_signature)
                WHERE github_id = ?
                """,
                (
                    int(bool(has_readme)) if has_readme is not None else None,
                    int(contributors_count) if contributors_count is not None else None,
                    int(release_count) if release_count is not None else None,
                    homepage,
                    mirror_signature,
                    int(github_id),
                ),
            )

    def find_potential_mirror(
        self, mirror_signature: str, *, exclude_github_id: int | None = None
    ) -> dict[str, Any] | None:
        if not mirror_signature:
            return None
        with self.readonly() as conn:
            if exclude_github_id is not None:
                row = conn.execute(
                    """
                    SELECT github_id, full_name, url, stars, delivery_status
                    FROM repositories
                    WHERE mirror_signature = ? AND github_id != ?
                    ORDER BY stars DESC, id ASC
                    LIMIT 1
                    """,
                    (mirror_signature, int(exclude_github_id)),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT github_id, full_name, url, stars, delivery_status
                    FROM repositories
                    WHERE mirror_signature = ?
                    ORDER BY stars DESC, id ASC
                    LIMIT 1
                    """,
                    (mirror_signature,),
                ).fetchone()
            return dict(row) if row is not None else None

    def prune_old_observations(self, retention_days: int = 90) -> int:
        """Delete stale repository observations while retaining the latest observation per repo."""
        cutoff = to_iso(utc_now() - timedelta(days=max(1, int(retention_days)))) or utc_now_iso()
        with self.transaction() as conn:
            cur = conn.execute(
                """
                DELETE FROM repository_observations
                WHERE observed_at < ?
                  AND id NOT IN (
                      SELECT MAX(id) FROM repository_observations GROUP BY github_id
                  )
                """,
                (cutoff,),
            )
            return int(cur.rowcount)

    def get_delivery_queue(
        self, *, state: str | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        with self.readonly() as conn:
            if state:
                rows = conn.execute(
                    """
                    SELECT dq.*, r.full_name, r.url, r.stars, r.viral_score, r.viral_tier
                    FROM delivery_queue dq
                    JOIN repositories r ON r.github_id = dq.github_id
                    WHERE dq.state = ?
                    ORDER BY dq.priority DESC, dq.updated_at DESC
                    LIMIT ?
                    """,
                    (state, int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT dq.*, r.full_name, r.url, r.stars, r.viral_score, r.viral_tier
                    FROM delivery_queue dq
                    JOIN repositories r ON r.github_id = dq.github_id
                    ORDER BY dq.priority DESC, dq.updated_at DESC
                    LIMIT ?
                    """,
                    (int(limit),),
                ).fetchall()
            return [dict(r) for r in rows]

    def count_delivered_today(self) -> int:
        prefix = utc_now().strftime("%Y-%m-%d")
        with self.readonly() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM repositories WHERE delivery_status = 'delivered' AND delivered_at LIKE ?",
                (f"{prefix}%",),
            ).fetchone()
            return int(row[0]) if row else 0

    def record_screenshot_event(
        self,
        *,
        github_id: int,
        full_name: str,
        preset: str = "default",
        theme: str = "dark",
        backend: str = "chromium",
        width: int = 0,
        height: int = 0,
        size_bytes: int = 0,
        file_path: str | None = None,
        status: str = "captured",
        error: str | None = None,
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO screenshot_history (
                    github_id, full_name, preset, theme, backend, width, height,
                    size_bytes, file_path, status, error, captured_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(github_id),
                    full_name,
                    preset,
                    theme,
                    backend,
                    int(width),
                    int(height),
                    int(size_bytes),
                    file_path,
                    status,
                    error[:500] if error else None,
                    utc_now_iso(),
                ),
            )

    def record_rejection(
        self,
        github_id: int,
        full_name: str,
        reason: str,
        *,
        discovery_mode: str = "discovery",
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO rejected_repositories (github_id, full_name, reason, discovery_mode, rejected_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (int(github_id), full_name, reason[:500], discovery_mode, utc_now_iso()),
            )
            conn.execute(
                "UPDATE repositories SET rejection_reason = ? WHERE github_id = ?",
                (reason[:500], int(github_id)),
            )

    def start_discovery_run(self, *, trigger: str, mode: str) -> int:
        with self.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO discovery_runs (started_at, trigger, mode, status)
                VALUES (?, ?, ?, 'running')
                """,
                (utc_now_iso(), trigger, mode),
            )
            return int(cur.lastrowid or 0)

    def finish_discovery_run(
        self,
        run_id: int,
        *,
        status: str = "completed",
        queries_executed: int = 0,
        scanned_count: int = 0,
        discovered_count: int = 0,
        rejected_count: int = 0,
        duplicate_count: int = 0,
        selected_count: int = 0,
        screenshots_captured: int = 0,
        delivered_count: int = 0,
        failed_count: int = 0,
        error: str | None = None,
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                UPDATE discovery_runs SET
                    finished_at = ?,
                    status = ?,
                    queries_executed = ?,
                    scanned_count = ?,
                    discovered_count = ?,
                    rejected_count = ?,
                    duplicate_count = ?,
                    selected_count = ?,
                    screenshots_captured = ?,
                    delivered_count = ?,
                    failed_count = ?,
                    error = ?
                WHERE id = ?
                """,
                (
                    utc_now_iso(),
                    status,
                    int(queries_executed),
                    int(scanned_count),
                    int(discovered_count),
                    int(rejected_count),
                    int(duplicate_count),
                    int(selected_count),
                    int(screenshots_captured),
                    int(delivered_count),
                    int(failed_count),
                    error[:1000] if error else None,
                    int(run_id),
                ),
            )

    # ------------------------------------------------------------------
    # Watchlists
    # ------------------------------------------------------------------

    def add_watchlist_entry(
        self,
        entry_type: str,
        target: str,
        *,
        notify_new_repos: bool = True,
        notify_releases: bool = False,
        notify_star_growth: bool = True,
        notify_updates: bool = False,
        star_growth_threshold: int = 50,
        notes: str | None = None,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO watchlists (
                    entry_type, target, notify_new_repos, notify_releases,
                    notify_star_growth, notify_updates, star_growth_threshold,
                    enabled, notes, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                ON CONFLICT(entry_type, target) DO UPDATE SET
                    notify_new_repos = excluded.notify_new_repos,
                    notify_releases = excluded.notify_releases,
                    notify_star_growth = excluded.notify_star_growth,
                    notify_updates = excluded.notify_updates,
                    star_growth_threshold = excluded.star_growth_threshold,
                    enabled = 1,
                    notes = COALESCE(excluded.notes, watchlists.notes)
                """,
                (
                    entry_type,
                    target,
                    int(bool(notify_new_repos)),
                    int(bool(notify_releases)),
                    int(bool(notify_star_growth)),
                    int(bool(notify_updates)),
                    int(star_growth_threshold),
                    notes,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM watchlists WHERE entry_type = ? AND target = ?",
                (entry_type, target),
            ).fetchone()
            return dict(row)

    def remove_watchlist_entry(self, entry_type: str, target: str) -> bool:
        with self.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM watchlists WHERE entry_type = ? AND LOWER(target) = LOWER(?)",
                (entry_type, target),
            )
            return cur.rowcount > 0

    def remove_watchlist_by_id(self, watchlist_id: int) -> bool:
        with self.transaction() as conn:
            cur = conn.execute("DELETE FROM watchlists WHERE id = ?", (int(watchlist_id),))
            return cur.rowcount > 0

    def list_watchlist(self, *, enabled_only: bool = False) -> list[dict[str, Any]]:
        with self.readonly() as conn:
            sql = "SELECT * FROM watchlists"
            if enabled_only:
                sql += " WHERE enabled = 1"
            sql += " ORDER BY id ASC"
            return [dict(r) for r in conn.execute(sql).fetchall()]

    def touch_watchlist_checked(self, watchlist_id: int) -> None:
        with self.transaction() as conn:
            conn.execute(
                "UPDATE watchlists SET last_checked_at = ? WHERE id = ?",
                (utc_now_iso(), int(watchlist_id)),
            )

    def record_watchlist_event(
        self,
        *,
        watchlist_id: int,
        github_id: int | None,
        full_name: str,
        url: str,
        event_type: str,
        event_key: str,
        summary: str,
    ) -> bool:
        with self.transaction() as conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO watchlist_events (
                    watchlist_id, github_id, full_name, url, event_type,
                    event_key, summary, notified, detected_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (
                    int(watchlist_id),
                    int(github_id) if github_id is not None else None,
                    full_name,
                    url,
                    event_type,
                    event_key,
                    summary[:500],
                    utc_now_iso(),
                ),
            )
            return cur.rowcount > 0

    def list_watchlist_events(
        self, *, unnotified_only: bool = False, limit: int = 50
    ) -> list[dict[str, Any]]:
        with self.readonly() as conn:
            sql = "SELECT * FROM watchlist_events"
            if unnotified_only:
                sql += " WHERE notified = 0"
            sql += " ORDER BY id DESC LIMIT ?"
            return [dict(r) for r in conn.execute(sql, (int(limit),)).fetchall()]

    def mark_watchlist_event_notified(self, event_key: str) -> None:
        with self.transaction() as conn:
            conn.execute(
                "UPDATE watchlist_events SET notified = 1 WHERE event_key = ?",
                (event_key,),
            )

    # ------------------------------------------------------------------
    # Favorites & Allow/Blocklists
    # ------------------------------------------------------------------

    def add_favorite(
        self,
        github_id: int,
        full_name: str,
        url: str,
        *,
        note: str | None = None,
    ) -> dict[str, Any]:
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO favorites (github_id, full_name, url, note, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(github_id) DO UPDATE SET
                    full_name = excluded.full_name,
                    url = excluded.url,
                    note = COALESCE(excluded.note, favorites.note)
                """,
                (int(github_id), full_name, url, note, utc_now_iso()),
            )
            row = conn.execute(
                "SELECT * FROM favorites WHERE github_id = ?", (int(github_id),)
            ).fetchone()
            return dict(row)

    def remove_favorite(self, github_id: int) -> bool:
        with self.transaction() as conn:
            cur = conn.execute("DELETE FROM favorites WHERE github_id = ?", (int(github_id),))
            return cur.rowcount > 0

    def is_favorite(self, github_id: int) -> bool:
        with self.readonly() as conn:
            row = conn.execute(
                "SELECT 1 FROM favorites WHERE github_id = ? LIMIT 1", (int(github_id),)
            ).fetchone()
            return row is not None

    def list_favorites(self, *, limit: int = 100) -> list[dict[str, Any]]:
        with self.readonly() as conn:
            rows = conn.execute(
                """
                SELECT f.*, r.stars, r.language, r.viral_score, r.viral_tier, r.discovery_category
                FROM favorites f
                LEFT JOIN repositories r ON r.github_id = f.github_id
                ORDER BY f.id DESC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
            return [dict(r) for r in rows]

    def add_blocklist_entry(
        self,
        entry_type: str,
        value: str,
        *,
        list_kind: str = "block",
        reason: str | None = None,
    ) -> dict[str, Any]:
        kind = "allow" if str(list_kind).lower() == "allow" else "block"
        etype = str(entry_type).strip().lower()
        val = str(value).strip()
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO blocklists (list_kind, entry_type, value, reason, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(list_kind, entry_type, value) DO UPDATE SET
                    reason = COALESCE(excluded.reason, blocklists.reason)
                """,
                (kind, etype, val, reason, utc_now_iso()),
            )
            if kind == "block" and etype in {"repository", "github_id"}:
                if etype == "github_id" and val.isdigit():
                    self._sync_delivery_queue(conn, int(val), state="blocked")
                elif etype == "repository":
                    r = conn.execute(
                        "SELECT github_id FROM repositories WHERE LOWER(full_name) = LOWER(?)",
                        (val,),
                    ).fetchone()
                    if r:
                        self._sync_delivery_queue(conn, int(r["github_id"]), state="blocked")
            row = conn.execute(
                "SELECT * FROM blocklists WHERE list_kind = ? AND entry_type = ? AND value = ?",
                (kind, etype, val),
            ).fetchone()
            return dict(row)

    def remove_blocklist_entry(
        self, entry_type: str, value: str, *, list_kind: str = "block"
    ) -> bool:
        kind = "allow" if str(list_kind).lower() == "allow" else "block"
        with self.transaction() as conn:
            cur = conn.execute(
                """
                DELETE FROM blocklists
                WHERE list_kind = ? AND LOWER(entry_type) = LOWER(?) AND LOWER(value) = LOWER(?)
                """,
                (kind, entry_type.strip(), value.strip()),
            )
            return cur.rowcount > 0

    def list_blocklist(self, *, list_kind: str | None = None) -> list[dict[str, Any]]:
        with self.readonly() as conn:
            if list_kind:
                rows = conn.execute(
                    "SELECT * FROM blocklists WHERE list_kind = ? ORDER BY id ASC",
                    (list_kind,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM blocklists ORDER BY list_kind, id ASC"
                ).fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Health events, update history, scheduler state, Telegram dedup
    # ------------------------------------------------------------------

    def record_health_event(
        self,
        *,
        component: str,
        severity: str,
        message: str,
        recovery_action: str | None = None,
        recovery_succeeded: bool | None = None,
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO health_events (
                    component, severity, message, recovery_action, recovery_succeeded, recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    component[:80],
                    severity[:20],
                    message[:1000],
                    recovery_action[:80] if recovery_action else None,
                    int(bool(recovery_succeeded)) if recovery_succeeded is not None else None,
                    utc_now_iso(),
                ),
            )

    def list_health_events(self, *, limit: int = 50) -> list[dict[str, Any]]:
        with self.readonly() as conn:
            rows = conn.execute(
                "SELECT * FROM health_events ORDER BY id DESC LIMIT ?", (int(limit),)
            ).fetchall()
            return [dict(r) for r in rows]

    def count_recent_recoveries(self, since_iso: str) -> int:
        with self.readonly() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) FROM health_events
                WHERE recovery_action IS NOT NULL
                  AND recovery_action != 'doctor_fix'
                  AND recorded_at >= ?
                """,
                (since_iso,),
            ).fetchone()
            return int(row[0]) if row else 0

    def record_update_event(
        self,
        *,
        from_version: str,
        to_version: str,
        channel: str = "stable",
        status: str = "completed",
        signature_verified: bool = False,
        rolled_back: bool = False,
        backup_path: str | None = None,
        message: str | None = None,
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO update_history (
                    from_version, to_version, channel, status, signature_verified,
                    rolled_back, backup_path, message, recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    from_version,
                    to_version,
                    channel,
                    status,
                    int(bool(signature_verified)),
                    int(bool(rolled_back)),
                    backup_path,
                    message[:1000] if message else None,
                    utc_now_iso(),
                ),
            )

    def list_update_history(self, *, limit: int = 50) -> list[dict[str, Any]]:
        with self.readonly() as conn:
            rows = conn.execute(
                "SELECT * FROM update_history ORDER BY id DESC LIMIT ?", (int(limit),)
            ).fetchall()
            return [dict(r) for r in rows]

    def set_scheduler_state(self, key: str, value: Any) -> None:
        raw = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO scheduler_state (key, value, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (key, raw, utc_now_iso()),
            )

    def get_scheduler_state(self, key: str, default: Any = None) -> Any:
        with self.readonly() as conn:
            row = conn.execute("SELECT value FROM scheduler_state WHERE key = ?", (key,)).fetchone()
            if row is None:
                return default
            raw = row["value"]
            try:
                return json.loads(raw)
            except (TypeError, ValueError):
                return raw

    def is_telegram_update_processed(self, update_id: int) -> bool:
        with self.readonly() as conn:
            row = conn.execute(
                "SELECT 1 FROM processed_telegram_updates WHERE update_id = ? LIMIT 1",
                (int(update_id),),
            ).fetchone()
            return row is not None

    def mark_telegram_update_processed(self, update_id: int, kind: str = "message") -> bool:
        with self.transaction() as conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO processed_telegram_updates (update_id, kind, processed_at)
                VALUES (?, ?, ?)
                """,
                (int(update_id), kind[:40], utc_now_iso()),
            )
            # Keep table bounded to last 5000 updates.
            conn.execute(
                """
                DELETE FROM processed_telegram_updates
                WHERE update_id NOT IN (
                    SELECT update_id FROM processed_telegram_updates ORDER BY update_id DESC LIMIT 5000
                )
                """
            )
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Search, history & leaderboard queries
    # ------------------------------------------------------------------

    def get_repository_by_name(self, full_name: str) -> dict[str, Any] | None:
        with self.readonly() as conn:
            row = conn.execute(
                "SELECT * FROM repositories WHERE LOWER(full_name) = LOWER(?) LIMIT 1",
                (full_name.strip(),),
            ).fetchone()
            return dict(row) if row is not None else None

    def search_repositories(
        self,
        *,
        query: str | None = None,
        owner: str | None = None,
        category: str | None = None,
        min_stars: int | None = None,
        max_stars: int | None = None,
        min_viral_score: float | None = None,
        delivery_status: str | None = None,
        since_iso: str | None = None,
        hidden_gems_only: bool = False,
        order_by: str = "discovered_at",
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = ["1=1"]
        params: list[Any] = []
        if query:
            like = f"%{query.strip()}%"
            clauses.append("(full_name LIKE ? OR description LIKE ? OR topics_json LIKE ?)")
            params.extend([like, like, like])
        if owner:
            clauses.append("LOWER(owner) = LOWER(?)")
            params.append(owner.strip())
        if category:
            clauses.append("(discovery_category = ? OR discovery_categories_json LIKE ?)")
            params.extend([category.strip(), f'%"{category.strip()}"%'])
        if min_stars is not None:
            clauses.append("stars >= ?")
            params.append(int(min_stars))
        if max_stars is not None:
            clauses.append("stars <= ?")
            params.append(int(max_stars))
        if min_viral_score is not None:
            clauses.append("COALESCE(viral_score, 0) >= ?")
            params.append(float(min_viral_score))
        if delivery_status:
            clauses.append("delivery_status = ?")
            params.append(delivery_status.strip())
        if since_iso:
            clauses.append("discovered_at >= ?")
            params.append(since_iso)
        if hidden_gems_only:
            clauses.append("is_hidden_gem = 1")
        order_map = {
            "discovered_at": "discovered_at DESC, id DESC",
            "viral_score": "COALESCE(viral_score, 0) DESC, stars DESC",
            "ranking_score": "COALESCE(ranking_score, 0) DESC, stars DESC",
            "stars": "stars DESC, id DESC",
            "velocity": "COALESCE(stars_per_day_measured, -1) DESC, COALESCE(viral_score, 0) DESC",
            "delivered_at": "delivered_at DESC, id DESC",
        }
        order_sql = order_map.get(order_by, "discovered_at DESC, id DESC")
        params.append(int(limit))
        with self.readonly() as conn:
            rows = conn.execute(
                f"SELECT * FROM repositories WHERE {' AND '.join(clauses)} ORDER BY {order_sql} LIMIT ?",  # noqa: S608  # nosec B608
                params,
            ).fetchall()
            return [dict(r) for r in rows]

    def get_top_ranked(self, *, limit: int = 10) -> list[dict[str, Any]]:
        return self.search_repositories(order_by="viral_score", limit=limit)

    def get_fastest_growing(self, *, limit: int = 10) -> list[dict[str, Any]]:
        with self.readonly() as conn:
            rows = conn.execute(
                """
                SELECT * FROM repositories
                WHERE stars_per_day_measured IS NOT NULL AND stars_per_day_measured > 0
                ORDER BY stars_per_day_measured DESC, COALESCE(viral_score, 0) DESC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_delivered_screenshots_all(self) -> list[dict[str, Any]]:
        """Return delivered repositories that still have a screenshot file on disk (oldest first)."""
        with self.readonly() as conn:
            rows = conn.execute(
                """
                SELECT github_id, full_name, folder_path, screenshot_path, delivered_at
                FROM repositories
                WHERE delivery_status = 'delivered' AND screenshot_path IS NOT NULL
                ORDER BY COALESCE(delivered_at, discovered_at) ASC
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def prune_old_health_events(self, retention_days: int = 90) -> int:
        cutoff = to_iso(utc_now() - timedelta(days=max(1, int(retention_days)))) or utc_now_iso()
        with self.transaction() as conn:
            cur = conn.execute("DELETE FROM health_events WHERE recorded_at < ?", (cutoff,))
            return int(cur.rowcount)

    def prune_old_rejections(self, retention_days: int = 30) -> int:
        cutoff = to_iso(utc_now() - timedelta(days=max(1, int(retention_days)))) or utc_now_iso()
        with self.transaction() as conn:
            cur = conn.execute("DELETE FROM rejected_repositories WHERE rejected_at < ?", (cutoff,))
            return int(cur.rowcount)

    # ------------------------------------------------------------------
    # v1.2.0 — FluxCapture V3, FluxPack & Multi-Stage Delivery helpers
    # ------------------------------------------------------------------

    def set_pipeline_stage(
        self,
        github_id: int,
        stage: str,
        *,
        error: str | None = None,
        capture_mode: str | None = None,
        folder_path: str | None = None,
        full_screenshot_path: str | None = None,
        screenshot_path: str | None = None,
        package_path: str | None = None,
        screenshot_count: int | None = None,
        link_message_id: int | None = None,
        archive_message_id: int | None = None,
    ) -> None:
        """Update the v1.2.0 pipeline stage and optional artifact paths for a repository."""
        if stage not in PIPELINE_STAGES:
            raise DatabaseError(f"Unsupported pipeline stage: {stage!r}")
        now = utc_now_iso()
        fields: list[str] = ["pipeline_stage = ?"]
        params: list[Any] = [stage]
        if error is not None:
            fields.append("last_error = ?")
            params.append(error[:1000])
        elif stage == "fully_delivered":
            fields.append("last_error = NULL")
        if capture_mode is not None:
            fields.append("capture_mode = ?")
            params.append(capture_mode)
        if folder_path is not None:
            fields.append("folder_path = ?")
            params.append(folder_path)
        if full_screenshot_path is not None:
            fields.append("full_screenshot_path = ?")
            params.append(full_screenshot_path)
        if screenshot_path is not None:
            fields.append("screenshot_path = ?")
            params.append(screenshot_path)
        if package_path is not None:
            fields.append("package_path = ?")
            params.append(package_path)
        if screenshot_count is not None:
            fields.append("screenshot_count = ?")
            params.append(int(screenshot_count))
        if link_message_id is not None:
            fields.append("link_message_id = ?")
            params.append(int(link_message_id))
        if archive_message_id is not None:
            fields.append("archive_message_id = ?")
            params.append(int(archive_message_id))
        params.append(int(github_id))
        with self.transaction() as conn:
            conn.execute(
                f"UPDATE repositories SET {', '.join(fields)} WHERE github_id = ?",  # noqa: S608  # nosec B608
                tuple(params),
            )
            if stage in {"fully_delivered", "delivery_uncertain", "failed", "retry_scheduled"}:
                q_state = "delivered" if stage == "fully_delivered" else stage
                conn.execute(
                    "UPDATE delivery_queue SET state = ?, updated_at = ? WHERE github_id = ?",
                    (q_state, now, int(github_id)),
                )

    def create_capture_job(
        self,
        *,
        github_id: int,
        full_name: str,
        url: str,
        capture_mode: str,
        theme: str = "dark",
        viewport_width: int = 1080,
        viewport_height: int = 1920,
        folder_path: str | None = None,
    ) -> int:
        now = utc_now_iso()
        with self.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO capture_jobs (
                    github_id, full_name, url, capture_mode, theme, status, stage,
                    viewport_width, viewport_height, folder_path, started_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'in_progress', 'awaiting_browser', ?, ?, ?, ?, ?)
                """,
                (
                    int(github_id),
                    full_name,
                    url,
                    capture_mode,
                    theme,
                    int(viewport_width),
                    int(viewport_height),
                    folder_path,
                    now,
                    now,
                ),
            )
            return int(cur.lastrowid or 0)

    def update_capture_job(
        self,
        job_id: int,
        *,
        status: str | None = None,
        stage: str | None = None,
        page_height: int | None = None,
        expected_screenshots: int | None = None,
        captured_screenshots: int | None = None,
        full_page_path: str | None = None,
        full_page_available: bool | None = None,
        incomplete: bool | None = None,
        incomplete_reason: str | None = None,
        folder_path: str | None = None,
        content_fingerprint: str | None = None,
        attempts: int | None = None,
        last_error: str | None = None,
        finished: bool = False,
    ) -> None:
        now = utc_now_iso()
        fields = ["updated_at = ?"]
        params: list[Any] = [now]
        mapping: list[tuple[str, Any]] = [
            ("status", status),
            ("stage", stage),
            ("page_height", int(page_height) if page_height is not None else None),
            (
                "expected_screenshots",
                int(expected_screenshots) if expected_screenshots is not None else None,
            ),
            (
                "captured_screenshots",
                int(captured_screenshots) if captured_screenshots is not None else None,
            ),
            ("full_page_path", full_page_path),
            (
                "full_page_available",
                (1 if full_page_available else 0) if full_page_available is not None else None,
            ),
            ("incomplete", (1 if incomplete else 0) if incomplete is not None else None),
            ("incomplete_reason", incomplete_reason),
            ("folder_path", folder_path),
            ("content_fingerprint", content_fingerprint),
            ("attempts", int(attempts) if attempts is not None else None),
            ("last_error", last_error[:1000] if last_error is not None else None),
        ]
        for col, val in mapping:
            if val is not None:
                fields.append(f"{col} = ?")
                params.append(val)
        if finished:
            fields.append("finished_at = ?")
            params.append(now)
        params.append(int(job_id))
        with self.transaction() as conn:
            conn.execute(
                f"UPDATE capture_jobs SET {', '.join(fields)} WHERE id = ?",  # noqa: S608  # nosec B608
                tuple(params),
            )

    def get_capture_job(self, job_id: int) -> dict[str, Any] | None:
        with self.readonly() as conn:
            row = conn.execute("SELECT * FROM capture_jobs WHERE id = ?", (int(job_id),)).fetchone()
            return dict(row) if row is not None else None

    def get_latest_capture_job(self, github_id: int) -> dict[str, Any] | None:
        with self.readonly() as conn:
            row = conn.execute(
                "SELECT * FROM capture_jobs WHERE github_id = ? ORDER BY id DESC LIMIT 1",
                (int(github_id),),
            ).fetchone()
            return dict(row) if row is not None else None

    def list_capture_jobs(
        self, *, status: str | None = None, github_id: int | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if github_id is not None:
            clauses.append("github_id = ?")
            params.append(int(github_id))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, int(limit)))
        with self.readonly() as conn:
            rows = conn.execute(
                f"SELECT * FROM capture_jobs {where} ORDER BY id DESC LIMIT ?",  # noqa: S608  # nosec B608
                tuple(params),
            ).fetchall()
            return [dict(r) for r in rows]

    def record_capture_page(
        self,
        *,
        job_id: int,
        github_id: int,
        page_kind: str,
        url: str,
        final_url: str | None = None,
        http_status: int | None = None,
        page_height: int = 0,
        width: int = 0,
        full_page_path: str | None = None,
        full_page_available: bool = False,
        segment_count: int = 0,
        status: str = "captured",
        incomplete: bool = False,
        error: str | None = None,
    ) -> int:
        with self.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO capture_pages (
                    job_id, github_id, page_kind, url, final_url, http_status,
                    page_height, width, full_page_path, full_page_available,
                    segment_count, status, incomplete, error, captured_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(job_id),
                    int(github_id),
                    page_kind,
                    url,
                    final_url,
                    http_status,
                    int(page_height),
                    int(width),
                    full_page_path,
                    1 if full_page_available else 0,
                    int(segment_count),
                    status,
                    1 if incomplete else 0,
                    error,
                    utc_now_iso(),
                ),
            )
            return int(cur.lastrowid or 0)

    def record_screenshot_segment(
        self,
        *,
        job_id: int,
        github_id: int,
        sequence_num: int,
        file_path: str,
        width: int,
        height: int,
        size_bytes: int = 0,
        y_offset: int = 0,
        overlap_px: int = 0,
        sha256: str | None = None,
        dhash: str | None = None,
        page_id: int | None = None,
        page_kind: str = "landing",
        segment_kind: str = "slice",
        status: str = "captured",
    ) -> int:
        with self.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO screenshot_segments (
                    job_id, page_id, github_id, page_kind, segment_kind, sequence_num,
                    file_path, width, height, size_bytes, y_offset, overlap_px,
                    sha256, dhash, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(job_id),
                    page_id,
                    int(github_id),
                    page_kind,
                    segment_kind,
                    int(sequence_num),
                    file_path,
                    int(width),
                    int(height),
                    int(size_bytes),
                    int(y_offset),
                    int(overlap_px),
                    sha256,
                    dhash,
                    status,
                    utc_now_iso(),
                ),
            )
            return int(cur.lastrowid or 0)

    def list_screenshot_segments(
        self,
        *,
        job_id: int | None = None,
        github_id: int | None = None,
        segment_kind: str | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if job_id is not None:
            clauses.append("job_id = ?")
            params.append(int(job_id))
        if github_id is not None:
            clauses.append("github_id = ?")
            params.append(int(github_id))
        if segment_kind:
            clauses.append("segment_kind = ?")
            params.append(segment_kind)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, int(limit)))
        with self.readonly() as conn:
            rows = conn.execute(
                f"SELECT * FROM screenshot_segments {where} ORDER BY job_id DESC, sequence_num ASC LIMIT ?",  # noqa: S608  # nosec B608
                tuple(params),
            ).fetchall()
            return [dict(r) for r in rows]

    def record_screenshot_validation(
        self,
        *,
        github_id: int,
        file_path: str,
        valid: bool,
        width: int = 0,
        height: int = 0,
        size_bytes: int = 0,
        stddev: float = 0.0,
        mean_luminance: float | None = None,
        unique_colors: int = 0,
        sha256: str | None = None,
        dhash: str | None = None,
        similarity_prev: float | None = None,
        reason: str = "ok",
        job_id: int | None = None,
        segment_id: int | None = None,
    ) -> int:
        with self.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO screenshot_validation (
                    job_id, github_id, segment_id, file_path, valid, width, height,
                    size_bytes, stddev, mean_luminance, unique_colors, sha256, dhash,
                    similarity_prev, reason, checked_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    int(github_id),
                    segment_id,
                    file_path,
                    1 if valid else 0,
                    int(width),
                    int(height),
                    int(size_bytes),
                    float(stddev),
                    mean_luminance,
                    int(unique_colors),
                    sha256,
                    dhash,
                    similarity_prev,
                    reason,
                    utc_now_iso(),
                ),
            )
            return int(cur.lastrowid or 0)

    def upsert_capture_checkpoint(
        self,
        *,
        github_id: int,
        page_kind: str,
        url: str,
        content_fingerprint: str | None,
        last_y_offset: int,
        last_segment_num: int,
        page_height: int,
        viewport_width: int,
        viewport_height: int,
        theme: str,
        capture_mode: str,
        state: dict[str, Any] | None = None,
        job_id: int | None = None,
    ) -> None:
        now = utc_now_iso()
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO capture_checkpoints (
                    github_id, job_id, page_kind, url, content_fingerprint,
                    last_y_offset, last_segment_num, page_height, viewport_width,
                    viewport_height, theme, capture_mode, state_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(github_id, page_kind) DO UPDATE SET
                    job_id = excluded.job_id,
                    url = excluded.url,
                    content_fingerprint = excluded.content_fingerprint,
                    last_y_offset = excluded.last_y_offset,
                    last_segment_num = excluded.last_segment_num,
                    page_height = excluded.page_height,
                    viewport_width = excluded.viewport_width,
                    viewport_height = excluded.viewport_height,
                    theme = excluded.theme,
                    capture_mode = excluded.capture_mode,
                    state_json = excluded.state_json,
                    updated_at = excluded.updated_at
                """,
                (
                    int(github_id),
                    job_id,
                    page_kind,
                    url,
                    content_fingerprint,
                    int(last_y_offset),
                    int(last_segment_num),
                    int(page_height),
                    int(viewport_width),
                    int(viewport_height),
                    theme,
                    capture_mode,
                    json.dumps(state or {}, separators=(",", ":")),
                    now,
                ),
            )

    def get_capture_checkpoint(
        self, github_id: int, page_kind: str = "landing"
    ) -> dict[str, Any] | None:
        with self.readonly() as conn:
            row = conn.execute(
                "SELECT * FROM capture_checkpoints WHERE github_id = ? AND page_kind = ?",
                (int(github_id), page_kind),
            ).fetchone()
            if row is None:
                return None
            out = dict(row)
            try:
                out["state"] = json.loads(out.get("state_json") or "{}")
            except ValueError:
                out["state"] = {}
            return out

    def delete_capture_checkpoint(self, github_id: int, page_kind: str | None = None) -> None:
        with self.transaction() as conn:
            if page_kind is None:
                conn.execute(
                    "DELETE FROM capture_checkpoints WHERE github_id = ?", (int(github_id),)
                )
            else:
                conn.execute(
                    "DELETE FROM capture_checkpoints WHERE github_id = ? AND page_kind = ?",
                    (int(github_id), page_kind),
                )

    def list_capture_checkpoints(self) -> list[dict[str, Any]]:
        with self.readonly() as conn:
            rows = conn.execute(
                "SELECT * FROM capture_checkpoints ORDER BY updated_at DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    def record_repository_package(
        self,
        *,
        github_id: int,
        full_name: str,
        folder_path: str,
        package_path: str,
        total_size_bytes: int,
        file_count: int,
        part_count: int = 1,
        sha256: str | None = None,
        verified: bool = False,
        status: str = "ready",
        error: str | None = None,
        job_id: int | None = None,
        fmt: str = "zip",
        parts: list[dict[str, Any]] | None = None,
    ) -> int:
        now = utc_now_iso()
        with self.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO repository_packages (
                    github_id, job_id, full_name, folder_path, package_path, format,
                    total_size_bytes, file_count, part_count, sha256, verified,
                    status, error, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(github_id),
                    job_id,
                    full_name,
                    folder_path,
                    package_path,
                    fmt,
                    int(total_size_bytes),
                    int(file_count),
                    int(part_count),
                    sha256,
                    1 if verified else 0,
                    status,
                    error,
                    now,
                    now,
                ),
            )
            pkg_id = int(cur.lastrowid or 0)
            for idx, part in enumerate(parts or [], start=1):
                conn.execute(
                    """
                    INSERT OR REPLACE INTO package_parts (
                        package_id, github_id, part_number, total_parts, file_path,
                        size_bytes, sha256, file_count, status, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        pkg_id,
                        int(github_id),
                        int(part.get("part_number", idx)),
                        int(part.get("total_parts", part_count)),
                        str(part["file_path"]),
                        int(part.get("size_bytes", 0)),
                        part.get("sha256"),
                        int(part.get("file_count", 0)),
                        str(part.get("status", "ready")),
                        now,
                        now,
                    ),
                )
            return pkg_id

    def get_latest_package(self, github_id: int) -> dict[str, Any] | None:
        with self.readonly() as conn:
            row = conn.execute(
                "SELECT * FROM repository_packages WHERE github_id = ? ORDER BY id DESC LIMIT 1",
                (int(github_id),),
            ).fetchone()
            if row is None:
                return None
            pkg = dict(row)
            parts = conn.execute(
                "SELECT * FROM package_parts WHERE package_id = ? ORDER BY part_number ASC",
                (int(pkg["id"]),),
            ).fetchall()
            pkg["parts"] = [dict(p) for p in parts]
            return pkg

    def list_packages(
        self, *, status: str | None = None, github_id: int | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if github_id is not None:
            clauses.append("github_id = ?")
            params.append(int(github_id))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, int(limit)))
        with self.readonly() as conn:
            rows = conn.execute(
                f"SELECT * FROM repository_packages {where} ORDER BY id DESC LIMIT ?",  # noqa: S608  # nosec B608
                tuple(params),
            ).fetchall()
            return [dict(r) for r in rows]

    def update_package_part_status(
        self,
        package_id: int,
        part_number: int,
        *,
        status: str,
        telegram_message_id: int | None = None,
        last_error: str | None = None,
        increment_attempts: bool = False,
    ) -> None:
        now = utc_now_iso()
        att_sql = "attempts = attempts + 1," if increment_attempts else ""
        with self.transaction() as conn:
            conn.execute(
                f"""
                UPDATE package_parts
                SET status = ?,
                    telegram_message_id = COALESCE(?, telegram_message_id),
                    {att_sql}
                    last_error = ?,
                    updated_at = ?
                WHERE package_id = ? AND part_number = ?
                """,  # noqa: S608  # nosec B608
                (status, telegram_message_id, last_error, now, int(package_id), int(part_number)),
            )

    def ensure_delivery_component(
        self,
        *,
        github_id: int,
        component_type: str,
        component_key: str,
        sequence_num: int,
        file_path: str | None = None,
        size_bytes: int = 0,
        sha256: str | None = None,
        job_id: int | None = None,
        package_id: int | None = None,
    ) -> int:
        """Insert a delivery component if missing; never overwrite an already-delivered component."""
        now = utc_now_iso()
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO delivery_components (
                    github_id, job_id, package_id, component_type, component_key,
                    sequence_num, file_path, size_bytes, sha256, status, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                """,
                (
                    int(github_id),
                    job_id,
                    package_id,
                    component_type,
                    component_key,
                    int(sequence_num),
                    file_path,
                    int(size_bytes),
                    sha256,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT id FROM delivery_components WHERE github_id = ? AND component_key = ?",
                (int(github_id), component_key),
            ).fetchone()
            return int(row["id"]) if row is not None else 0

    def list_delivery_components(self, github_id: int) -> list[dict[str, Any]]:
        with self.readonly() as conn:
            rows = conn.execute(
                "SELECT * FROM delivery_components WHERE github_id = ? ORDER BY sequence_num ASC, id ASC",
                (int(github_id),),
            ).fetchall()
            return [dict(r) for r in rows]

    def update_delivery_component(
        self,
        component_id: int,
        *,
        status: str,
        telegram_chat_id: str | None = None,
        telegram_message_id: int | None = None,
        reply_to_message_id: int | None = None,
        last_error: str | None = None,
        increment_attempts: bool = False,
        file_path: str | None = None,
        sha256: str | None = None,
        size_bytes: int | None = None,
    ) -> None:
        now = utc_now_iso()
        delivered_at = now if status == "delivered" else None
        att_sql = "attempts = attempts + 1," if increment_attempts else ""
        with self.transaction() as conn:
            conn.execute(
                f"""
                UPDATE delivery_components
                SET status = ?,
                    telegram_chat_id = COALESCE(?, telegram_chat_id),
                    telegram_message_id = COALESCE(?, telegram_message_id),
                    reply_to_message_id = COALESCE(?, reply_to_message_id),
                    file_path = COALESCE(?, file_path),
                    sha256 = COALESCE(?, sha256),
                    size_bytes = COALESCE(?, size_bytes),
                    {att_sql}
                    last_error = ?,
                    delivered_at = COALESCE(delivered_at, ?),
                    updated_at = ?
                WHERE id = ?
                """,  # noqa: S608  # nosec B608
                (
                    status,
                    telegram_chat_id,
                    telegram_message_id,
                    reply_to_message_id,
                    file_path,
                    sha256,
                    size_bytes,
                    last_error,
                    delivered_at,
                    now,
                    int(component_id),
                ),
            )

    def reset_delivery_components_for_resend(self, github_id: int) -> int:
        with self.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM delivery_components WHERE github_id = ?", (int(github_id),)
            )
            return int(cur.rowcount)

    def record_upload_history(
        self,
        *,
        github_id: int,
        component_type: str,
        outcome: str,
        component_id: int | None = None,
        component_key: str | None = None,
        file_path: str | None = None,
        size_bytes: int = 0,
        telegram_chat_id: str | None = None,
        telegram_message_id: int | None = None,
        http_status: int | None = None,
        error: str | None = None,
    ) -> int:
        with self.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO upload_history (
                    github_id, component_id, component_type, component_key, file_path,
                    size_bytes, telegram_chat_id, telegram_message_id, outcome,
                    http_status, error, recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(github_id),
                    component_id,
                    component_type,
                    component_key,
                    file_path,
                    int(size_bytes),
                    telegram_chat_id,
                    telegram_message_id,
                    outcome,
                    http_status,
                    error,
                    utc_now_iso(),
                ),
            )
            return int(cur.lastrowid or 0)

    def get_capture_and_package_stats(self) -> dict[str, Any]:
        """Return aggregate v1.2.0 capture, package, and component-delivery counters."""
        with self.readonly() as conn:

            def _cnt(sql: str, params: tuple[Any, ...] = ()) -> int:
                row = conn.execute(sql, params).fetchone()
                return int(row[0]) if row and row[0] is not None else 0

            return {
                "jobs_total": _cnt("SELECT COUNT(*) FROM capture_jobs"),
                "jobs_completed": _cnt(
                    "SELECT COUNT(*) FROM capture_jobs WHERE status = 'completed'"
                ),
                "jobs_incomplete": _cnt(
                    "SELECT COUNT(*) FROM capture_jobs WHERE status = 'incomplete' OR incomplete = 1"
                ),
                "jobs_failed": _cnt("SELECT COUNT(*) FROM capture_jobs WHERE status = 'failed'"),
                "jobs_in_progress": _cnt(
                    "SELECT COUNT(*) FROM capture_jobs WHERE status = 'in_progress'"
                ),
                "segments_total": _cnt(
                    "SELECT COUNT(*) FROM screenshot_segments WHERE segment_kind = 'slice'"
                ),
                "checkpoints_active": _cnt("SELECT COUNT(*) FROM capture_checkpoints"),
                "packages_total": _cnt("SELECT COUNT(*) FROM repository_packages"),
                "packages_verified": _cnt(
                    "SELECT COUNT(*) FROM repository_packages WHERE verified = 1"
                ),
                "packages_bytes": _cnt(
                    "SELECT COALESCE(SUM(total_size_bytes), 0) FROM repository_packages"
                ),
                "components_pending": _cnt(
                    "SELECT COUNT(*) FROM delivery_components WHERE status IN ('pending', 'failed')"
                ),
                "components_delivered": _cnt(
                    "SELECT COUNT(*) FROM delivery_components WHERE status = 'delivered'"
                ),
                "components_uncertain": _cnt(
                    "SELECT COUNT(*) FROM delivery_components WHERE status = 'uncertain'"
                ),
                "uploads_bytes_delivered": _cnt(
                    "SELECT COALESCE(SUM(size_bytes), 0) FROM upload_history WHERE outcome = 'delivered'"
                ),
            }

    # ------------------------------------------------------------------
    # v1.3.0 — Web dashboard queries, analytics, auth, sessions & audit
    # ------------------------------------------------------------------

    def query_repositories(
        self,
        *,
        query: str | None = None,
        owner: str | None = None,
        category: str | None = None,
        language: str | None = None,
        min_stars: int | None = None,
        max_stars: int | None = None,
        min_viral_score: float | None = None,
        max_viral_score: float | None = None,
        delivery_status: str | None = None,
        screenshot_status: str | None = None,
        package_status: str | None = None,
        since_iso: str | None = None,
        until_iso: str | None = None,
        hidden_gems_only: bool = False,
        favorites_only: bool = False,
        watchlist_only: bool = False,
        order_by: str = "discovered_at",
        page: int = 1,
        page_size: int = 25,
    ) -> tuple[list[dict[str, Any]], int]:
        """Return ``(items, total_count)`` for paginated repository library views."""
        clauses: list[str] = ["1=1"]
        params: list[Any] = []
        if query and query.strip():
            like = f"%{query.strip()}%"
            clauses.append("(r.full_name LIKE ? OR r.description LIKE ? OR r.topics_json LIKE ?)")
            params.extend([like, like, like])
        if owner and owner.strip():
            clauses.append("LOWER(r.owner) = LOWER(?)")
            params.append(owner.strip())
        if category and category.strip():
            clauses.append("(r.discovery_category = ? OR r.discovery_categories_json LIKE ?)")
            params.extend([category.strip(), f'%"{category.strip()}"%'])
        if language and language.strip():
            clauses.append("LOWER(COALESCE(r.language, '')) = LOWER(?)")
            params.append(language.strip())
        if min_stars is not None:
            clauses.append("r.stars >= ?")
            params.append(int(min_stars))
        if max_stars is not None:
            clauses.append("r.stars <= ?")
            params.append(int(max_stars))
        if min_viral_score is not None:
            clauses.append("COALESCE(r.viral_score, 0) >= ?")
            params.append(float(min_viral_score))
        if max_viral_score is not None:
            clauses.append("COALESCE(r.viral_score, 0) <= ?")
            params.append(float(max_viral_score))
        if delivery_status and delivery_status.strip():
            clauses.append("r.delivery_status = ?")
            params.append(delivery_status.strip())
        if screenshot_status and screenshot_status.strip():
            clauses.append("r.screenshot_status = ?")
            params.append(screenshot_status.strip())
        if package_status and package_status.strip():
            ps = package_status.strip().lower()
            if ps == "missing":
                clauses.append(
                    "NOT EXISTS (SELECT 1 FROM repository_packages p WHERE p.github_id = r.github_id)"
                )
            elif ps == "verified":
                clauses.append(
                    "EXISTS (SELECT 1 FROM repository_packages p WHERE p.github_id = r.github_id AND p.verified = 1)"
                )
            else:
                clauses.append(
                    "EXISTS (SELECT 1 FROM repository_packages p WHERE p.github_id = r.github_id AND p.status = ?)"
                )
                params.append(ps)
        if since_iso:
            clauses.append("r.discovered_at >= ?")
            params.append(since_iso)
        if until_iso:
            clauses.append("r.discovered_at <= ?")
            params.append(until_iso)
        if hidden_gems_only:
            clauses.append("r.is_hidden_gem = 1")
        if favorites_only:
            clauses.append("f.github_id IS NOT NULL")
        if watchlist_only:
            clauses.append(
                "EXISTS (SELECT 1 FROM watchlist_events we WHERE we.github_id = r.github_id)"
            )

        order_map = {
            "discovered_at": "r.discovered_at DESC, r.id DESC",
            "stars": "r.stars DESC, r.id DESC",
            "velocity": "COALESCE(r.stars_per_day_measured, -1) DESC, COALESCE(r.viral_score, 0) DESC",
            "viral_score": "COALESCE(r.viral_score, 0) DESC, r.stars DESC",
            "ranking_score": "COALESCE(r.ranking_score, 0) DESC, r.stars DESC",
            "repo_created_at": "COALESCE(r.repo_created_at, '') DESC, r.id DESC",
            "repo_updated_at": "COALESCE(r.repo_updated_at, r.repo_pushed_at, '') DESC, r.id DESC",
            "delivered_at": "COALESCE(r.delivered_at, '') DESC, r.id DESC",
        }
        order_sql = order_map.get(order_by, "r.discovered_at DESC, r.id DESC")
        where_sql = " AND ".join(clauses)
        safe_page = max(1, int(page))
        safe_size = max(1, min(200, int(page_size)))
        offset = (safe_page - 1) * safe_size

        with self.readonly() as conn:
            total_row = conn.execute(
                f"SELECT COUNT(*) FROM repositories r LEFT JOIN favorites f ON f.github_id = r.github_id WHERE {where_sql}",  # noqa: S608  # nosec B608
                params,
            ).fetchone()
            total = int(total_row[0]) if total_row else 0
            rows = conn.execute(
                f"""
                SELECT r.*,
                       CASE WHEN f.github_id IS NOT NULL THEN 1 ELSE 0 END AS is_favorite,
                       (SELECT p.status FROM repository_packages p
                        WHERE p.github_id = r.github_id ORDER BY p.id DESC LIMIT 1) AS package_status,
                       (SELECT p.verified FROM repository_packages p
                        WHERE p.github_id = r.github_id ORDER BY p.id DESC LIMIT 1) AS package_verified,
                       (SELECT p.part_count FROM repository_packages p
                        WHERE p.github_id = r.github_id ORDER BY p.id DESC LIMIT 1) AS package_parts
                FROM repositories r
                LEFT JOIN favorites f ON f.github_id = r.github_id
                WHERE {where_sql}
                ORDER BY {order_sql}
                LIMIT ? OFFSET ?
                """,  # noqa: S608  # nosec B608
                [*params, safe_size, offset],
            ).fetchall()
            return [dict(r) for r in rows], total

    def list_distinct_languages(self) -> list[str]:
        with self.readonly() as conn:
            rows = conn.execute(
                "SELECT DISTINCT language FROM repositories WHERE language IS NOT NULL AND TRIM(language) != '' ORDER BY LOWER(language) ASC"
            ).fetchall()
            return [str(r[0]) for r in rows]

    def list_rejections(self, *, limit: int = 100) -> list[dict[str, Any]]:
        with self.readonly() as conn:
            rows = conn.execute(
                "SELECT * FROM rejected_repositories ORDER BY id DESC LIMIT ?",
                (max(1, min(500, int(limit))),),
            ).fetchall()
            return [dict(r) for r in rows]

    def list_discovery_runs(self, *, limit: int = 50) -> list[dict[str, Any]]:
        with self.readonly() as conn:
            rows = conn.execute(
                "SELECT * FROM discovery_runs ORDER BY id DESC LIMIT ?",
                (max(1, min(200, int(limit))),),
            ).fetchall()
            return [dict(r) for r in rows]

    def list_scan_runs(self, *, limit: int = 50) -> list[dict[str, Any]]:
        with self.readonly() as conn:
            rows = conn.execute(
                "SELECT * FROM scan_runs ORDER BY id DESC LIMIT ?",
                (max(1, min(200, int(limit))),),
            ).fetchall()
            return [dict(r) for r in rows]

    def list_delivery_history(self, *, limit: int = 100) -> list[dict[str, Any]]:
        with self.readonly() as conn:
            rows = conn.execute(
                "SELECT * FROM delivery_history ORDER BY id DESC LIMIT ?",
                (max(1, min(500, int(limit))),),
            ).fetchall()
            return [dict(r) for r in rows]

    def list_upload_history(self, *, limit: int = 100) -> list[dict[str, Any]]:
        with self.readonly() as conn:
            rows = conn.execute(
                "SELECT * FROM upload_history ORDER BY id DESC LIMIT ?",
                (max(1, min(500, int(limit))),),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_task(self, task_id: int) -> dict[str, Any] | None:
        with self.readonly() as conn:
            row = conn.execute(
                """
                SELECT t.*, r.full_name, r.url, r.delivery_status, r.screenshot_status, r.pipeline_stage
                FROM task_queue t
                LEFT JOIN repositories r ON r.github_id = t.github_id
                WHERE t.id = ?
                """,
                (int(task_id),),
            ).fetchone()
            return dict(row) if row else None

    def list_queue_enriched(
        self,
        *,
        task_type: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses = ["1=1"]
        params: list[Any] = []
        if task_type:
            clauses.append("t.task_type = ?")
            params.append(task_type)
        if status:
            clauses.append("t.status = ?")
            params.append(status)
        params.append(max(1, min(500, int(limit))))
        with self.readonly() as conn:
            rows = conn.execute(
                f"""
                SELECT t.*, r.full_name, r.url, r.stars, r.delivery_status,
                       r.screenshot_status, r.pipeline_stage
                FROM task_queue t
                LEFT JOIN repositories r ON r.github_id = t.github_id
                WHERE {" AND ".join(clauses)}
                ORDER BY CASE t.status
                    WHEN 'in_progress' THEN 0
                    WHEN 'pending' THEN 1
                    WHEN 'retry_scheduled' THEN 2
                    WHEN 'uncertain' THEN 3
                    WHEN 'failed' THEN 4
                    ELSE 5
                END, COALESCE(t.priority, 0) DESC, t.id ASC
                LIMIT ?
                """,  # noqa: S608  # nosec B608
                params,
            ).fetchall()
            return [dict(r) for r in rows]

    def cancel_task(self, task_id: int) -> bool:
        """Cancel a pending/retry-scheduled task (never alters delivered or uncertain rows)."""
        with self.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM task_queue WHERE id = ? AND status IN ('pending', 'retry_scheduled')",
                (int(task_id),),
            )
            return int(cur.rowcount) > 0

    def update_task_priority(self, task_id: int, priority: int) -> bool:
        """Update priority of a queued task."""
        now = utc_now_iso()
        with self.transaction() as conn:
            cur = conn.execute(
                "UPDATE task_queue SET priority = ?, updated_at = ? WHERE id = ?",
                (max(-100, min(1000, int(priority))), now, int(task_id)),
            )
            return int(cur.rowcount) > 0

    def get_overview_counts(self) -> dict[str, Any]:
        """Return real observed overview counts from SQLite."""
        now = utc_now()
        today_iso = (
            now.replace(hour=0, minute=0, second=0, microsecond=0)
            .isoformat()
            .replace("+00:00", "Z")
        )
        week_iso = (now - timedelta(days=7)).isoformat().replace("+00:00", "Z")
        base = self.get_stats()
        cap_pkg = self.get_capture_and_package_stats()
        with self.readonly() as conn:

            def _cnt(sql: str, params: tuple[Any, ...] = ()) -> int:
                row = conn.execute(sql, params).fetchone()
                return int(row[0]) if row and row[0] is not None else 0

            discovered_today = _cnt(
                "SELECT COUNT(*) FROM repositories WHERE discovered_at >= ?", (today_iso,)
            )
            discovered_week = _cnt(
                "SELECT COUNT(*) FROM repositories WHERE discovered_at >= ?", (week_iso,)
            )
            duplicates_prevented = _cnt(
                "SELECT COALESCE(SUM(duplicate_count), 0) FROM discovery_runs"
            ) + _cnt("SELECT COALESCE(SUM(duplicate_count), 0) FROM scan_runs")
            if duplicates_prevented == 0:
                raw_dup = self.get_state("duplicates_prevented", "0")
                duplicates_prevented = int(raw_dup) if str(raw_dup).isdigit() else 0
            pending_captures = _cnt(
                "SELECT COUNT(*) FROM task_queue WHERE task_type = 'screenshot' AND status IN ('pending', 'in_progress')"
            )
            pending_uploads = _cnt(
                "SELECT COUNT(*) FROM task_queue WHERE task_type = 'delivery' AND status IN ('pending', 'in_progress')"
            )
            uncertain_deliveries = _cnt(
                "SELECT COUNT(*) FROM repositories WHERE delivery_status = 'uncertain'"
            )
            failed_ops = _cnt("SELECT COUNT(*) FROM task_queue WHERE status = 'failed'") + _cnt(
                "SELECT COUNT(*) FROM repositories WHERE delivery_status = 'failed'"
            )
            total_screenshots = max(
                int(cap_pkg.get("segments_total", 0)),
                _cnt("SELECT COALESCE(SUM(screenshot_count), 0) FROM repositories"),
                _cnt("SELECT COUNT(*) FROM screenshot_history WHERE status = 'captured'"),
            )
            active_task = conn.execute(
                """
                SELECT r.full_name, t.task_type, t.status, r.pipeline_stage
                FROM task_queue t JOIN repositories r ON r.github_id = t.github_id
                WHERE t.status = 'in_progress' ORDER BY t.locked_at DESC LIMIT 1
                """
            ).fetchone()
            favorites_count = _cnt("SELECT COUNT(*) FROM favorites")
            watchlist_count = _cnt("SELECT COUNT(*) FROM watchlists WHERE enabled = 1")
            hidden_gems_count = _cnt("SELECT COUNT(*) FROM repositories WHERE is_hidden_gem = 1")
        return {
            **base,
            **cap_pkg,
            "total_repositories": int(base.get("discovered_overall", 0)),
            "delivered": int(base.get("messages_delivered", 0)),
            "discovered_today": discovered_today,
            "discovered_week": discovered_week,
            "duplicates_prevented": duplicates_prevented,
            "total_screenshots": total_screenshots,
            "total_packages": int(cap_pkg.get("packages_total", 0)),
            "pending_captures": pending_captures,
            "pending_uploads": pending_uploads,
            "uncertain_deliveries": uncertain_deliveries,
            "failed_operations": failed_ops,
            "favorites_count": favorites_count,
            "watchlist_count": watchlist_count,
            "hidden_gems_count": hidden_gems_count,
            "current_repository": dict(active_task) if active_task else None,
        }

    def get_analytics_summary(self, since_iso: str, until_iso: str) -> dict[str, Any]:
        """Compute analytics time series strictly from stored database rows (no fabrication)."""
        with self.readonly() as conn:
            daily_disc = [
                {"label": r[0], "value": int(r[1])}
                for r in conn.execute(
                    """
                    SELECT SUBSTR(discovered_at, 1, 10) AS d, COUNT(*)
                    FROM repositories
                    WHERE discovered_at >= ? AND discovered_at <= ?
                    GROUP BY d ORDER BY d ASC
                    """,
                    (since_iso, until_iso),
                ).fetchall()
                if r[0]
            ]
            weekly_disc = [
                {"label": r[0], "value": int(r[1])}
                for r in conn.execute(
                    """
                    SELECT STRFTIME('%Y-W%W', discovered_at) AS w, COUNT(*)
                    FROM repositories
                    WHERE discovered_at >= ? AND discovered_at <= ?
                    GROUP BY w ORDER BY w ASC
                    """,
                    (since_iso, until_iso),
                ).fetchall()
                if r[0]
            ]
            monthly_disc = [
                {"label": r[0], "value": int(r[1])}
                for r in conn.execute(
                    """
                    SELECT SUBSTR(discovered_at, 1, 7) AS m, COUNT(*)
                    FROM repositories
                    WHERE discovered_at >= ? AND discovered_at <= ?
                    GROUP BY m ORDER BY m ASC
                    """,
                    (since_iso, until_iso),
                ).fetchall()
                if r[0]
            ]
            categories = [
                {"label": r[0] or "uncategorized", "value": int(r[1])}
                for r in conn.execute(
                    """
                    SELECT discovery_category, COUNT(*)
                    FROM repositories
                    WHERE discovered_at >= ? AND discovered_at <= ?
                    GROUP BY discovery_category ORDER BY COUNT(*) DESC LIMIT 12
                    """,
                    (since_iso, until_iso),
                ).fetchall()
            ]
            languages = [
                {"label": r[0] or "Unknown", "value": int(r[1])}
                for r in conn.execute(
                    """
                    SELECT language, COUNT(*)
                    FROM repositories
                    WHERE discovered_at >= ? AND discovered_at <= ?
                    GROUP BY language ORDER BY COUNT(*) DESC LIMIT 12
                    """,
                    (since_iso, until_iso),
                ).fetchall()
            ]
            deliveries = [
                {"label": r[0], "delivered": int(r[1]), "failed": int(r[2]), "uncertain": int(r[3])}
                for r in conn.execute(
                    """
                    SELECT SUBSTR(recorded_at, 1, 10) AS d,
                           SUM(CASE WHEN outcome = 'delivered' THEN 1 ELSE 0 END),
                           SUM(CASE WHEN outcome = 'failed' THEN 1 ELSE 0 END),
                           SUM(CASE WHEN outcome = 'uncertain' THEN 1 ELSE 0 END)
                    FROM delivery_history
                    WHERE recorded_at >= ? AND recorded_at <= ?
                    GROUP BY d ORDER BY d ASC
                    """,
                    (since_iso, until_iso),
                ).fetchall()
                if r[0]
            ]
            screenshots = [
                {"label": r[0], "value": int(r[1])}
                for r in conn.execute(
                    """
                    SELECT SUBSTR(created_at, 1, 10) AS d, COUNT(*)
                    FROM screenshot_segments
                    WHERE created_at >= ? AND created_at <= ?
                    GROUP BY d ORDER BY d ASC
                    """,
                    (since_iso, until_iso),
                ).fetchall()
                if r[0]
            ]
            if not screenshots:
                screenshots = [
                    {"label": r[0], "value": int(r[1])}
                    for r in conn.execute(
                        """
                        SELECT SUBSTR(captured_at, 1, 10) AS d, COUNT(*)
                        FROM screenshot_history
                        WHERE captured_at >= ? AND captured_at <= ? AND status = 'captured'
                        GROUP BY d ORDER BY d ASC
                        """,
                        (since_iso, until_iso),
                    ).fetchall()
                    if r[0]
                ]
            growth = [
                {"label": r[0], "stars": int(r[1] or 0), "forks": int(r[2] or 0)}
                for r in conn.execute(
                    """
                    SELECT SUBSTR(observed_at, 1, 10) AS d,
                           SUM(stars), SUM(forks)
                    FROM repository_observations
                    WHERE observed_at >= ? AND observed_at <= ?
                    GROUP BY d ORDER BY d ASC
                    """,
                    (since_iso, until_iso),
                ).fetchall()
                if r[0]
            ]
            viral_bins = [
                {"label": label, "value": int(cnt)}
                for label, cnt in conn.execute(
                    """
                    SELECT CASE
                        WHEN viral_score >= 90 THEN '90-100'
                        WHEN viral_score >= 75 THEN '75-89'
                        WHEN viral_score >= 50 THEN '50-74'
                        WHEN viral_score >= 25 THEN '25-49'
                        ELSE '0-24'
                    END AS bucket, COUNT(*)
                    FROM repositories
                    WHERE viral_score IS NOT NULL AND discovered_at >= ? AND discovered_at <= ?
                    GROUP BY bucket
                    """,
                    (since_iso, until_iso),
                ).fetchall()
            ]
            storage_growth = [
                {"label": r[0], "bytes": int(r[1] or 0)}
                for r in conn.execute(
                    """
                    SELECT SUBSTR(created_at, 1, 10) AS d, SUM(total_size_bytes)
                    FROM repository_packages
                    WHERE created_at >= ? AND created_at <= ?
                    GROUP BY d ORDER BY d ASC
                    """,
                    (since_iso, until_iso),
                ).fetchall()
                if r[0]
            ]
            disc_tot = conn.execute(
                "SELECT COUNT(*), SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) FROM discovery_runs WHERE started_at >= ? AND started_at <= ?",
                (since_iso, until_iso),
            ).fetchone()
            cap_tot = conn.execute(
                "SELECT COUNT(*), SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END), AVG(CASE WHEN finished_at IS NOT NULL THEN (JULIANDAY(finished_at) - JULIANDAY(started_at)) * 86400.0 END) FROM capture_jobs WHERE started_at >= ? AND started_at <= ?",
                (since_iso, until_iso),
            ).fetchone()
            del_tot = conn.execute(
                "SELECT COUNT(*), SUM(CASE WHEN outcome = 'delivered' THEN 1 ELSE 0 END) FROM delivery_history WHERE recorded_at >= ? AND recorded_at <= ?",
                (since_iso, until_iso),
            ).fetchone()
            star_dist = [
                {"label": r[0], "value": int(r[1])}
                for r in conn.execute(
                    """
                    SELECT CASE
                        WHEN stars >= 10000 THEN '10k+'
                        WHEN stars >= 1000 THEN '1k-9.9k'
                        WHEN stars >= 100 THEN '100-999'
                        WHEN stars >= 25 THEN '25-99'
                        ELSE '0-24'
                    END AS bucket, COUNT(*)
                    FROM repositories
                    WHERE discovered_at >= ? AND discovered_at <= ?
                    GROUP BY bucket
                    """,
                    (since_iso, until_iso),
                ).fetchall()
            ]
            top_owners = [
                {"label": r[0], "value": int(r[1])}
                for r in conn.execute(
                    """
                    SELECT owner, COUNT(*) AS c FROM repositories
                    WHERE discovered_at >= ? AND discovered_at <= ?
                    GROUP BY owner ORDER BY c DESC LIMIT 10
                    """,
                    (since_iso, until_iso),
                ).fetchall()
                if r[0]
            ]
            pipeline_stages = [
                {"label": r[0] or "discovered", "value": int(r[1])}
                for r in conn.execute(
                    """
                    SELECT pipeline_stage, COUNT(*) FROM repositories
                    WHERE discovered_at >= ? AND discovered_at <= ?
                    GROUP BY pipeline_stage ORDER BY COUNT(*) DESC
                    """,
                    (since_iso, until_iso),
                ).fetchall()
            ]
            capture_modes = [
                {"label": r[0] or "combined", "value": int(r[1])}
                for r in conn.execute(
                    """
                    SELECT capture_mode, COUNT(*) FROM capture_jobs
                    WHERE started_at >= ? AND started_at <= ?
                    GROUP BY capture_mode ORDER BY COUNT(*) DESC
                    """,
                    (since_iso, until_iso),
                ).fetchall()
            ]
            delivery_outcomes = [
                {"label": r[0] or "unknown", "value": int(r[1])}
                for r in conn.execute(
                    """
                    SELECT outcome, COUNT(*) FROM delivery_history
                    WHERE recorded_at >= ? AND recorded_at <= ?
                    GROUP BY outcome ORDER BY COUNT(*) DESC
                    """,
                    (since_iso, until_iso),
                ).fetchall()
            ]

            def _rate(ok: Any, total: Any) -> float | None:
                t = int(total or 0)
                return round((int(ok or 0) / t) * 100.0, 1) if t > 0 else None

            return {
                "since": since_iso,
                "until": until_iso,
                "daily_discoveries": daily_disc,
                "weekly_discoveries": weekly_disc,
                "monthly_discoveries": monthly_disc,
                "categories": categories,
                "languages": languages,
                "deliveries": deliveries,
                "screenshots": screenshots,
                "observed_growth": growth,
                "viral_score_distribution": viral_bins,
                "storage_growth": storage_growth,
                "star_distribution": star_dist,
                "top_owners": top_owners,
                "pipeline_stages": pipeline_stages,
                "capture_modes": capture_modes,
                "delivery_outcomes": delivery_outcomes,
                "rates": {
                    "discovery_success_rate": _rate(disc_tot[1], disc_tot[0]) if disc_tot else None,
                    "capture_success_rate": _rate(cap_tot[1], cap_tot[0]) if cap_tot else None,
                    "delivery_success_rate": _rate(del_tot[1], del_tot[0]) if del_tot else None,
                    "avg_capture_duration_seconds": (
                        round(float(cap_tot[2]), 2) if cap_tot and cap_tot[2] is not None else None
                    ),
                },
            }

    # --- Web authentication, sessions & audit ---

    def has_any_web_user(self) -> bool:
        with self.readonly() as conn:
            row = conn.execute("SELECT 1 FROM web_users LIMIT 1").fetchone()
            return row is not None

    def get_web_user(self, username: str) -> dict[str, Any] | None:
        with self.readonly() as conn:
            row = conn.execute(
                "SELECT * FROM web_users WHERE LOWER(username) = LOWER(?) LIMIT 1",
                (username.strip(),),
            ).fetchone()
            return dict(row) if row else None

    def get_web_user_by_id(self, user_id: int) -> dict[str, Any] | None:
        with self.readonly() as conn:
            row = conn.execute(
                "SELECT * FROM web_users WHERE id = ? LIMIT 1", (int(user_id),)
            ).fetchone()
            return dict(row) if row else None

    def create_or_update_web_admin(self, username: str, password_hash: str) -> dict[str, Any]:
        now = utc_now_iso()
        clean_user = username.strip()
        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT id FROM web_users WHERE LOWER(username) = LOWER(?)", (clean_user,)
            ).fetchone()
            if existing is None:
                cur = conn.execute(
                    """
                    INSERT INTO web_users (username, password_hash, role, failed_attempts, locked_until, created_at, updated_at)
                    VALUES (?, ?, 'admin', 0, NULL, ?, ?)
                    """,
                    (clean_user, password_hash, now, now),
                )
                uid = int(cur.lastrowid or 0)
            else:
                uid = int(existing[0])
                conn.execute(
                    """
                    UPDATE web_users
                    SET password_hash = ?, failed_attempts = 0, locked_until = NULL, updated_at = ?
                    WHERE id = ?
                    """,
                    (password_hash, now, uid),
                )
            row = conn.execute("SELECT * FROM web_users WHERE id = ?", (uid,)).fetchone()
            return dict(row)  # type: ignore[arg-type]

    def record_web_login_result(
        self,
        *,
        ip_address: str,
        username: str,
        succeeded: bool,
        user_id: int | None = None,
        failed_attempts: int = 0,
        locked_until: str | None = None,
    ) -> None:
        now = utc_now_iso()
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO web_login_attempts (ip_address, username, succeeded, attempted_at) VALUES (?, ?, ?, ?)",
                (ip_address[:128], username[:64], 1 if succeeded else 0, now),
            )
            if user_id is not None:
                if succeeded:
                    conn.execute(
                        "UPDATE web_users SET failed_attempts = 0, locked_until = NULL, last_login_at = ?, updated_at = ? WHERE id = ?",
                        (now, now, int(user_id)),
                    )
                else:
                    conn.execute(
                        "UPDATE web_users SET failed_attempts = ?, locked_until = ?, updated_at = ? WHERE id = ?",
                        (int(failed_attempts), locked_until, now, int(user_id)),
                    )

    def count_recent_failed_logins(self, ip_address: str, since_iso: str) -> int:
        with self.readonly() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM web_login_attempts WHERE ip_address = ? AND succeeded = 0 AND attempted_at >= ?",
                (ip_address[:128], since_iso),
            ).fetchone()
            return int(row[0]) if row else 0

    def create_web_session(
        self,
        *,
        token_hash: str,
        user_id: int,
        csrf_token: str,
        expires_at: str,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> None:
        now = utc_now_iso()
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO web_sessions (token_hash, user_id, csrf_token, created_at, expires_at, last_seen_at, ip_address, user_agent, revoked)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)
                """,
                (
                    token_hash,
                    int(user_id),
                    csrf_token,
                    now,
                    expires_at,
                    now,
                    (ip_address or "")[:128],
                    (user_agent or "")[:256],
                ),
            )

    def get_web_session_by_hash(self, token_hash: str) -> dict[str, Any] | None:
        with self.readonly() as conn:
            row = conn.execute(
                """
                SELECT s.*, u.username, u.role
                FROM web_sessions s
                JOIN web_users u ON u.id = s.user_id
                WHERE s.token_hash = ? AND s.revoked = 0
                LIMIT 1
                """,
                (token_hash,),
            ).fetchone()
            return dict(row) if row else None

    def touch_web_session(self, token_hash: str, *, new_expires_at: str | None = None) -> None:
        now = utc_now_iso()
        with self.transaction() as conn:
            if new_expires_at:
                conn.execute(
                    "UPDATE web_sessions SET last_seen_at = ?, expires_at = ? WHERE token_hash = ?",
                    (now, new_expires_at, token_hash),
                )
            else:
                conn.execute(
                    "UPDATE web_sessions SET last_seen_at = ? WHERE token_hash = ?",
                    (now, token_hash),
                )

    def revoke_web_session(self, token_hash: str) -> None:
        with self.transaction() as conn:
            conn.execute("UPDATE web_sessions SET revoked = 1 WHERE token_hash = ?", (token_hash,))

    def revoke_all_web_sessions(self, user_id: int | None = None) -> int:
        with self.transaction() as conn:
            if user_id is not None:
                cur = conn.execute(
                    "UPDATE web_sessions SET revoked = 1 WHERE user_id = ? AND revoked = 0",
                    (int(user_id),),
                )
            else:
                cur = conn.execute("UPDATE web_sessions SET revoked = 1 WHERE revoked = 0")
            return int(cur.rowcount)

    def prune_expired_web_sessions(self) -> int:
        now = utc_now_iso()
        with self.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM web_sessions WHERE revoked = 1 OR expires_at <= ?", (now,)
            )
            return int(cur.rowcount)

    def record_web_audit(
        self,
        *,
        action: str,
        username: str | None = None,
        target: str | None = None,
        ip_address: str | None = None,
        outcome: str = "ok",
        detail: str | None = None,
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO web_audit_log (username, action, target, ip_address, outcome, detail, recorded_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    (username or "")[:64] or None,
                    action[:100],
                    (target or "")[:256] or None,
                    (ip_address or "")[:128] or None,
                    outcome[:32],
                    (detail or "")[:1000] or None,
                    utc_now_iso(),
                ),
            )

    def list_web_audit(self, *, limit: int = 100) -> list[dict[str, Any]]:
        with self.readonly() as conn:
            rows = conn.execute(
                "SELECT * FROM web_audit_log ORDER BY id DESC LIMIT ?",
                (max(1, min(500, int(limit))),),
            ).fetchall()
            return [dict(r) for r in rows]
