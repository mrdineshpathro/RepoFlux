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
