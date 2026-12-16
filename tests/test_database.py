"""Tests for SQLite persistence, transactions, migrations, deduplication, and atomic queues."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from repoflux.database import Database
from repoflux.discovery import normalize_github_repo
from repoflux.migrations import Migration, apply_migrations

from tests.conftest import make_raw_github_repo


def _norm(gid: int = 101, **kw) -> dict:
    repo = normalize_github_repo(make_raw_github_repo(gid, **kw))
    assert repo is not None
    return repo


def test_migrations_are_idempotent_and_forward_only(tmp_path: Path) -> None:
    conn = sqlite3.connect(str(tmp_path / "m.db"))
    try:
        m1 = Migration(1, "init", lambda c: c.execute("CREATE TABLE t1 (id INTEGER PRIMARY KEY)"))
        m2 = Migration(2, "add_col", lambda c: c.execute("ALTER TABLE t1 ADD COLUMN name TEXT"))
        assert apply_migrations(conn, [m1]) == [1]
        assert apply_migrations(conn, [m1]) == []
        assert apply_migrations(conn, [m1, m2]) == [2]
        cols = [r[1] for r in conn.execute("PRAGMA table_info(t1)").fetchall()]
        assert cols == ["id", "name"]
    finally:
        conn.close()


def test_transaction_rolls_back_on_error(db: Database) -> None:
    with pytest.raises(RuntimeError), db.transaction() as conn:
        conn.execute(
            "INSERT INTO app_state (key, value, updated_at) VALUES ('k', 'v', '2026-01-01T00:00:00Z')"
        )
        raise RuntimeError("boom")
    assert db.get_state("k") is None


def test_deduplication_and_rename_tracking(db: Database) -> None:
    db.upsert_repository(_norm(777, owner="old", name="repo-a"), category="osint")
    _, is_new, renamed = db.upsert_repository(
        _norm(777, owner="new", name="repo-b"), category="cybersecurity"
    )
    assert is_new is False
    assert renamed is True
    row = db.get_repository(777)
    assert row is not None
    assert row["full_name"] == "new/repo-b"
    assert len(db.get_aliases(777)) == 2
    assert db.select_and_enqueue_screenshot(777) is True
    assert db.select_and_enqueue_screenshot(777) is False
    assert db.is_duplicate_handled(777) is True


def test_queue_lifecycle_and_stale_recovery(db: Database) -> None:
    db.upsert_repository(_norm(1), category="osint")
    db.upsert_repository(_norm(2), category="osint")
    db.select_and_enqueue_screenshot(1)
    db.select_and_enqueue_screenshot(2)

    t1 = db.claim_next_task("screenshot", "w1")
    t2 = db.claim_next_task("screenshot", "w1")
    assert t1 is not None and t2 is not None
    assert db.claim_next_task("screenshot", "w2") is None

    # Complete t1 screenshot -> automatically enqueues delivery.
    db.complete_screenshot_task(
        t1["id"], 1, folder_path="/tmp/f1", screenshot_path="/tmp/f1/screenshot.png"
    )
    d1 = db.claim_next_task("delivery", "w1")
    assert d1 is not None

    # Simulate crash by backdating locked_at for in-flight screenshot (2) and delivery (1).
    with db.transaction() as conn:
        conn.execute(
            "UPDATE task_queue SET locked_at = '2020-01-01T00:00:00Z' WHERE status = 'in_progress'"
        )

    rec = db.recover_stale_tasks(stale_seconds=60)
    assert rec == {"screenshot_requeued": 1, "delivery_uncertain": 1}

    r1 = db.get_repository(1)
    r2 = db.get_repository(2)
    assert r1 is not None and r1["delivery_status"] == "uncertain"
    assert r2 is not None and r2["screenshot_status"] == "pending"

    # Manual reconciliation of uncertain delivery.
    assert db.resolve_uncertain_delivery(1, "delivered") is True
    r1_after = db.get_repository(1)
    assert r1_after is not None and r1_after["delivery_status"] == "delivered"


def test_online_backup_and_integrity(db: Database, tmp_path: Path) -> None:
    db.upsert_repository(_norm(55), category="osint")
    db.record_observation(55, stars=99, forks=12)
    ok, detail = db.check_integrity()
    assert ok and detail == "ok"

    snap = tmp_path / "snap.db"
    db.backup_to(snap)
    db2 = Database(snap)
    try:
        assert db2.get_repository(55) is not None
        assert db2.get_latest_observation(55)["stars"] == 99  # type: ignore[index]
    finally:
        db2.close()
