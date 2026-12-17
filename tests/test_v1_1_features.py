"""Comprehensive tests for RepoFlux v1.1.0 features and v1.0.0 -> v1.1.0 migration."""

from __future__ import annotations

import shutil
import sqlite3
import tarfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from repoflux import EDITION, get_version
from repoflux.backup import BackupError, create_backup, list_backups, restore_backup
from repoflux.cli import main
from repoflux.config import (
    CURRENT_CONFIG_VERSION,
    ConfigManager,
    RepoFluxConfig,
    migrate_config_dict,
)
from repoflux.dashboard import build_dashboard_renderable
from repoflux.database import Database
from repoflux.discovery import DiscoveryEngine
from repoflux.exports import build_daily_report, export_history_csv, export_history_json
from repoflux.fluxguard import FluxGuard
from repoflux.health import collect_status_snapshot
from repoflux.hidden_gems import evaluate_hidden_gem
from repoflux.migrations import LATEST_SCHEMA_VERSION, _migration_001_initial
from repoflux.quality_filter import QualityFilter, compute_mirror_signature
from repoflux.scheduler import Scheduler
from repoflux.screenshot import ScreenshotEngine, resolve_screenshot_preset
from repoflux.security import (
    SecurityError,
    decrypt_bytes,
    encrypt_bytes,
    has_authenticated_encryption,
    redact_text,
)
from repoflux.storage import StorageManager
from repoflux.telegram_bot import TelegramBot, TelegramDeliveryResult
from repoflux.telegram_commands import SUPPORTED_COMMANDS, TelegramCommandHandler
from repoflux.velocity import analyze_observations
from repoflux.viral_score import ViralScoreEngine, classify_viral_score
from repoflux.watchlist import WatchlistError, WatchlistManager, normalize_watchlist_entry


def _iso_ago(**kwargs: Any) -> str:
    return (datetime.now(timezone.utc) - timedelta(**kwargs)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sample_repo(github_id: int = 1001, **overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "github_id": github_id,
        "full_name": f"secorg/tool-{github_id}",
        "owner": "secorg",
        "name": f"tool-{github_id}",
        "url": f"https://github.com/secorg/tool-{github_id}",
        "description": "Fast open-source security scanner for automated defensive checks.",
        "language": "Python",
        "topics": ["cybersecurity", "scanner", "automation"],
        "stars": 120,
        "forks": 24,
        "open_issues": 5,
        "watchers": 120,
        "size_kb": 420,
        "is_fork": False,
        "is_archived": False,
        "is_disabled": False,
        "license_spdx": "MIT",
        "default_branch": "main",
        "repo_created_at": _iso_ago(days=10),
        "repo_updated_at": _iso_ago(hours=3),
        "repo_pushed_at": _iso_ago(hours=3),
        "latest_release_tag": "v0.3.0",
        "latest_release_at": _iso_ago(days=2),
        "has_readme": True,
        "contributors_count": 4,
        "release_count": 3,
    }
    base.update(overrides)
    return base


def test_version_and_edition() -> None:
    assert get_version() == "1.3.0"
    assert EDITION == "Professional Web Dashboard & Centralized Control"
    assert CURRENT_CONFIG_VERSION == 4
    assert LATEST_SCHEMA_VERSION == 4


def test_velocity_requires_observations_and_computes_deltas() -> None:
    now = datetime.now(timezone.utc)
    empty = analyze_observations(1, [], current_stars=50, now=now)
    assert empty.best_stars_per_day is None
    assert empty.classification in {"insufficient_data", "newly_emerging"}

    obs = [
        {
            "observed_at": (now - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "stars": 100,
            "forks": 10,
        },
        {
            "observed_at": (now - timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "stars": 180,
            "forks": 18,
        },
    ]
    rep = analyze_observations(1, obs, current_stars=260, current_forks=25, now=now)
    assert rep.windows["24h"].sufficient is True
    assert rep.windows["24h"].stars_delta == 160
    assert rep.best_stars_per_day is not None and rep.best_stars_per_day > 100
    assert rep.classification in {
        "spike",
        "rapid_growth",
        "rapidly_increasing",
        "consistent_growth",
    }

    # Declining velocity
    obs_dec = [
        {
            "observed_at": (now - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "stars": 100,
            "forks": 10,
        },
        {
            "observed_at": (now - timedelta(days=6)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "stars": 500,
            "forks": 40,
        },
        {
            "observed_at": (now - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "stars": 502,
            "forks": 40,
        },
    ]
    rep_dec = analyze_observations(1, obs_dec, current_stars=503, current_forks=40, now=now)
    assert rep_dec.windows["7d"].stars_delta == 403
    assert rep_dec.windows["24h"].stars_delta == 1


def test_viral_score_tiers_and_anti_legacy_bias() -> None:
    assert classify_viral_score(95) == "Extreme potential"
    assert classify_viral_score(80) == "High potential"
    assert classify_viral_score(60) == "Promising"
    assert classify_viral_score(30) == "Moderate"
    assert classify_viral_score(10) == "Low"

    engine = ViralScoreEngine()
    now = datetime.now(timezone.utc)
    fast_new = _sample_repo(
        1, stars=350, forks=60, repo_created_at=_iso_ago(days=5), repo_pushed_at=_iso_ago(hours=1)
    )
    vel = analyze_observations(
        1,
        [
            {
                "observed_at": (now - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "stars": 150,
                "forks": 25,
            }
        ],
        current_stars=350,
        current_forks=60,
        now=now,
    )
    stale_giant = _sample_repo(
        2,
        stars=50000,
        forks=5000,
        repo_created_at=_iso_ago(days=2000),
        repo_pushed_at=_iso_ago(days=300),
        latest_release_tag=None,
        latest_release_at=None,
        has_readme=True,
    )
    r_new = engine.score(fast_new, velocity=vel, now=now)
    r_old = engine.score(stale_giant, now=now)
    assert 0 <= r_new.score <= 100
    assert r_new.score > r_old.score
    assert r_new.basis == "measured_and_estimated"
    assert r_old.basis == "public_metadata_estimate"


def test_hidden_gems_rejects_low_quality_and_huge_repos(config: RepoFluxConfig) -> None:
    gem_cfg = config.hidden_gems
    good = _sample_repo(10, stars=85, forks=15, repo_created_at=_iso_ago(days=20), has_readme=True)
    ev_good = evaluate_hidden_gem(good, gem_cfg)
    assert ev_good.qualified is True
    assert ev_good.gem_score > 0

    huge = _sample_repo(11, stars=25000, forks=1000, repo_created_at=_iso_ago(days=20))
    assert evaluate_hidden_gem(huge, gem_cfg).qualified is False

    tiny_empty = _sample_repo(12, stars=10, size_kb=0, description="", has_readme=False)
    assert evaluate_hidden_gem(tiny_empty, gem_cfg).qualified is False


def test_quality_filter_lists_and_mirrors(config: RepoFluxConfig, db: Database) -> None:
    db.add_blocklist_entry("username", "spammer", list_kind="block", reason="test")
    db.add_blocklist_entry("repository", "trustedorg/early-gem", list_kind="allow", reason="vip")
    qf = QualityFilter(config.quality_filter, discovery_config=config.discovery, db=db)

    bad = _sample_repo(20, owner="spammer", full_name="spammer/junk")
    dec_bad = qf.evaluate(bad)
    assert dec_bad.accepted is False
    assert any("block" in r for r in dec_bad.reasons)

    # Allowlist bypasses heuristic filters (e.g., low stars) for non-blocklisted repos.
    allowed = _sample_repo(
        21, owner="trustedorg", name="early-gem", full_name="trustedorg/early-gem", stars=1
    )
    dec_allow = qf.evaluate(allowed, minimum_stars=100)
    assert dec_allow.accepted is True
    assert dec_allow.allowlisted is True

    # Mirror detection: same name + normalized description + language, distinct owner & github_id.
    orig = _sample_repo(
        30,
        owner="alice",
        name="netprobe",
        full_name="alice/netprobe",
        description="Lightweight TCP probe utility for diagnostics.",
    )
    sig = compute_mirror_signature(orig)
    assert sig is not None
    db.upsert_repository(orig, category="cybersecurity")
    db.update_repository_enrichment(30, mirror_signature=sig)

    qf_excl = QualityFilter(
        {**config.quality_filter, "detect_mirrors": True, "exclude_mirrors": True},
        discovery_config=config.discovery,
        db=db,
    )
    mirror = _sample_repo(
        31,
        owner="bob",
        name="netprobe",
        full_name="bob/netprobe",
        description="Lightweight TCP probe utility for diagnostics.",
    )
    dec_mir = qf_excl.evaluate(mirror)
    assert dec_mir.accepted is False
    assert dec_mir.mirror_of_github_id == 30


def test_watchlist_crud_and_opt_in_releases(config: RepoFluxConfig, db: Database) -> None:
    with pytest.raises(WatchlistError):
        normalize_watchlist_entry("invalid", "abc")

    class FakeGH:
        authenticated = True

        def list_user_repos(self, username: str, **_kw: Any) -> list[dict[str, Any]]:
            return [
                {
                    "id": 9001,
                    "owner": {"login": username},
                    "name": "sentinel",
                    "full_name": f"{username}/sentinel",
                    "html_url": f"https://github.com/{username}/sentinel",
                    "description": "Public scanner",
                    "stargazers_count": 200,
                    "forks_count": 10,
                    "open_issues_count": 1,
                    "watchers_count": 200,
                    "size": 100,
                    "created_at": _iso_ago(days=1),
                    "updated_at": _iso_ago(hours=1),
                    "pushed_at": _iso_ago(hours=1),
                }
            ]

        def get_latest_release(self, _o: str, _r: str) -> dict[str, Any]:
            return {"tag_name": "v2.0.0", "published_at": _iso_ago(hours=1)}

        def close(self) -> None:
            pass

    wl = WatchlistManager(config, db, github=FakeGH())  # type: ignore[arg-type]
    wl.add("developer", "alice", notify_releases=True, star_growth_threshold=50)
    assert len(wl.list_entries()) == 1

    # Seed repo already delivered so repeat new-repo alert doesn't fire, only opt-in release change.
    existing = _sample_repo(
        9001,
        owner="alice",
        name="sentinel",
        full_name="alice/sentinel",
        stars=100,
        latest_release_tag="v1.0.0",
    )
    db.upsert_repository(existing, category="cybersecurity")
    db.update_ranking(9001, score=50.0, breakdown={}, latest_release_tag="v1.0.0")
    db.select_and_enqueue_screenshot(9001)
    t = db.claim_next_task("screenshot", "w")
    assert t is not None
    db.complete_screenshot_task(t["id"], 9001, folder_path="/tmp/x", screenshot_path="/tmp/x/s.png")
    td = db.claim_next_task("delivery", "w")
    assert td is not None
    db.complete_delivery_task(td["id"], 9001, message_id=77, chat_id="123")

    summary = wl.scan()
    assert summary.entries_checked == 1
    assert any(e["event_type"] == "new_release" for e in summary.events)
    assert not any(e["event_type"] == "new_repository" for e in summary.events)
    assert wl.remove("developer", "alice") is True


def test_real_v1_0_0_to_v1_1_0_migration_preserves_data_and_creates_backup(tmp_path: Path) -> None:
    home = tmp_path / "upgrade_home"
    data_dir = home / "data"
    data_dir.mkdir(parents=True)
    db_path = data_dir / "repoflux.db"

    baseline_fixture = Path("/tmp/repoflux-v1.0.0-baseline/home/data/repoflux.db")
    if baseline_fixture.is_file():
        shutil.copyfile(baseline_fixture, db_path)
    else:
        conn = sqlite3.connect(str(db_path))
        _migration_001_initial(conn)
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT INTO schema_migrations (version, name, applied_at) VALUES (1, 'initial_schema', '2026-12-10T00:00:00Z')"
        )
        conn.execute(
            """
            INSERT INTO repositories (
                github_id, full_name, owner, name, url, stars, forks, open_issues, watchers,
                size_kb, is_fork, is_archived, is_disabled, discovery_category, discovery_mode,
                discovered_at, first_seen_at, last_seen_at, selected, screenshot_status,
                delivery_status, telegram_message_id, telegram_chat_id, delivered_at
            ) VALUES (424242, 'legacyorg/legacy-tool', 'legacyorg', 'legacy-tool',
                      'https://github.com/legacyorg/legacy-tool', 100, 5, 1, 100,
                      50, 0, 0, 0, 'cybersecurity', 'category',
                      '2026-12-10T00:00:00Z', '2026-12-10T00:00:00Z', '2026-12-10T00:00:00Z',
                      1, 'captured', 'delivered', 999, '111', '2026-12-10T00:05:00Z')
            """
        )
        conn.commit()
        conn.close()

    db = Database(db_path)
    applied = db.initialize(backup_before_migration=True)
    assert applied == [2, 3, 4]
    assert db.schema_version() == 4
    assert db.last_migration_backup is not None and db.last_migration_backup.is_file()

    # Legacy delivered repo ID preserved & still treated as duplicate.
    assert db.is_duplicate_handled(424242) is True
    row = db.get_repository(424242)
    assert row is not None and row["telegram_message_id"] == 999
    assert row["queue_state"] == "delivered"
    # Backfilled delivery_history row exists.
    with db.readonly() as conn:
        hist = conn.execute(
            "SELECT COUNT(*) FROM delivery_history WHERE github_id = 424242"
        ).fetchone()[0]
        assert hist >= 1
    ok, _ = db.check_integrity()
    assert ok is True
    db.close()

    # v1 config with custom interval migrates to latest with mode='custom' and preserves value.
    migrated, changed = migrate_config_dict(
        {"config_version": 1, "discovery": {"scan_interval_seconds": 9000, "minimum_stars": 33}}
    )
    assert changed is True
    assert migrated["config_version"] == 4
    assert migrated["discovery"]["scan_interval_seconds"] == 9000
    assert migrated["discovery"]["minimum_stars"] == 33
    assert migrated["discovery"]["mode"] == "custom"


@pytest.mark.skipif(not has_authenticated_encryption(), reason="cryptography not installed")
def test_encrypted_backup_and_restore(
    config: RepoFluxConfig, config_manager: ConfigManager, db: Database, tmp_path: Path
) -> None:
    config.paths.env_file.write_text(
        "GITHUB_TOKEN=ghp_superSecretTokenValue1234567890\n", encoding="utf-8"
    )
    db.upsert_repository(_sample_repo(777), category="cybersecurity")
    db.add_favorite(777, "secorg/tool-777", "https://github.com/secorg/tool-777", note="keep")

    # Rejects missing/short passphrase when include_secrets=True.
    with pytest.raises(BackupError):
        create_backup(config, db, include_secrets=True, passphrase="short")

    # Default backup excludes credentials.
    plain_bkp = create_backup(config, db)
    with tarfile.open(plain_bkp.archive_path, "r:gz") as tf:
        names = tf.getnames()
    assert "config/.env" not in names and "config/.env.enc" not in names
    assert "data/user-lists.json" in names

    # Secret backup stores encrypted .env.enc only (never plaintext).
    enc_bkp = create_backup(config, db, include_secrets=True, passphrase="correct-horse-battery")
    assert enc_bkp.includes_secrets is True
    with tarfile.open(enc_bkp.archive_path, "r:gz") as tf:
        names = tf.getnames()
        assert "config/.env" not in names
        assert "config/.env.enc" in names
        raw_enc = tf.extractfile("config/.env.enc").read()  # type: ignore[union-attr]
        assert b"superSecretTokenValue" not in raw_enc

    # Wrong passphrase fails restore.
    config.paths.env_file.unlink()
    with pytest.raises(BackupError):
        restore_backup(
            enc_bkp.archive_path,
            config,
            config_manager,
            db,
            restore_secrets=True,
            passphrase="wrong-password",
        )

    # Correct passphrase restores .env cleanly.
    res = restore_backup(
        enc_bkp.archive_path,
        config,
        config_manager,
        db,
        restore_secrets=True,
        passphrase="correct-horse-battery",
    )
    assert res["secrets_restored"] is True
    assert "ghp_superSecretTokenValue1234567890" in config.paths.env_file.read_text(
        encoding="utf-8"
    )
    assert len(list_backups(config)) >= 2

    # Tampered ciphertext rejected.
    ct = bytearray(encrypt_bytes(b"secret", "passphrase123"))
    ct[-1] ^= 0xFF
    with pytest.raises(SecurityError):
        decrypt_bytes(bytes(ct), "passphrase123")


def test_telegram_20_commands_callbacks_and_dedup(
    config: RepoFluxConfig, config_manager: ConfigManager, db: Database
) -> None:
    assert len(SUPPORTED_COMMANDS) == 26
    assert {"/watchlist", "/favorites", "/blocklist", "/report"}.issubset(set(SUPPORTED_COMMANDS))

    db.upsert_repository(_sample_repo(555), category="cybersecurity")
    handler = TelegramCommandHandler(config, config_manager, db)
    chat_id = int(config.credentials.telegram_chat_id)

    # Inline keyboard matches contract and caption stays strictly repo URL.
    kb = TelegramBot.build_repository_keyboard(555, "https://github.com/secorg/tool-555")
    labels = [btn["text"] for row in kb["inline_keyboard"] for btn in row]
    assert set(labels) == {
        "Open Repository",
        "Save to Favorites",
        "Add to Watchlist",
        "Block Repository",
        "Pause Discovery",
        "View Status",
    }

    # Unauthorized callback rejected.
    unauth = {
        "id": "cb-1",
        "from": {"id": 999999},
        "message": {"chat": {"id": chat_id, "type": "private"}},
        "data": "rf:fav:555",
    }
    res_u = handler.handle_callback(unauth)
    assert res_u is not None and res_u[1] == "Unauthorized."
    assert db.is_favorite(555) is False

    # Authorized callback saves favorite & dedups on repeated update_id.
    answered: list[str] = []

    class FakeBot:
        def get_updates(self, **_kw: Any) -> list[dict[str, Any]]:
            return [
                {
                    "update_id": 500,
                    "callback_query": {
                        "id": "cb-2",
                        "from": {"id": chat_id},
                        "message": {"chat": {"id": chat_id, "type": "private"}},
                        "data": "rf:fav:555",
                    },
                }
            ]

        def answer_callback_query(self, cb_id: str, **_kw: Any) -> None:
            answered.append(cb_id)

        def send_text(self, *_a: Any, **_kw: Any) -> None:
            pass

    assert handler.poll_once(FakeBot()) == 1  # type: ignore[arg-type]
    assert db.is_favorite(555) is True
    assert handler.poll_once(FakeBot()) == 0  # type: ignore[arg-type]
    assert answered == ["cb-2"]


def test_storage_protects_favorites_and_compresses_logs(
    config: RepoFluxConfig, db: Database
) -> None:
    storage = StorageManager(config, db)
    repo = _sample_repo(808)
    db.upsert_repository(repo, category="cybersecurity")
    folder = storage.get_repo_folder("secorg", "tool-808", 808)
    folder.screenshot_path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 100)
    db.select_and_enqueue_screenshot(808)
    t = db.claim_next_task("screenshot", "w")
    assert t is not None
    db.complete_screenshot_task(
        t["id"], 808, folder_path=str(folder.folder), screenshot_path=str(folder.screenshot_path)
    )
    td = db.claim_next_task("delivery", "w")
    assert td is not None
    db.complete_delivery_task(td["id"], 808, message_id=1, chat_id="1")
    with db.transaction() as conn:
        conn.execute(
            "UPDATE repositories SET delivered_at = '2020-01-01T00:00:00Z' WHERE github_id = 808"
        )

    db.add_favorite(808, repo["full_name"], repo["url"])
    res = storage.cleanup_old_screenshots(retention_days=1, dry_run=False, include_favorites=False)
    assert res.screenshots_removed == 0
    assert folder.screenshot_path.is_file()

    # Log compression.
    rot = config.paths.logs_dir / "repoflux.log.1"
    rot.write_text("old log line\n" * 10, encoding="utf-8")
    assert storage.compress_archived_logs() == 1
    assert not rot.exists() and (config.paths.logs_dir / "repoflux.log.1.gz").is_file()


def test_screenshot_presets_and_browser_reset(config: RepoFluxConfig) -> None:
    assert resolve_screenshot_preset("light")["theme"] == "light"
    assert resolve_screenshot_preset("readme-focused")["scroll_target"] == "readme"
    assert resolve_screenshot_preset("repository-header")["scroll_target"] == "header"
    assert resolve_screenshot_preset("unknown")["preset"] == "default"
    eng = ScreenshotEngine(config)
    eng.reset_browser()
    eng.close()


def test_scheduler_daily_cap_and_adaptive_modes(
    config: RepoFluxConfig, config_manager: ConfigManager, db: Database
) -> None:
    config_manager.set_mode("eco")
    cfg = config_manager.load()
    assert cfg.discovery["mode"] == "eco"
    assert cfg.discovery["scan_interval_seconds"] == 43200
    cfg.discovery["max_daily_deliveries"] = 1

    storage = StorageManager(cfg, db)
    for gid in (301, 302):
        db.upsert_repository(_sample_repo(gid), category="cybersecurity")
        f = storage.get_repo_folder("secorg", f"tool-{gid}", gid)
        f.screenshot_path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"x" * 20)
        db.select_and_enqueue_screenshot(gid, priority=float(gid))
        ts = db.claim_next_task("screenshot", "w")
        assert ts is not None
        db.complete_screenshot_task(
            ts["id"], gid, folder_path=str(f.folder), screenshot_path=str(f.screenshot_path)
        )

    sent: list[str] = []

    class FakeBot:
        def send_repository(
            self, _chat: Any, _path: Any, url: str, **_kw: Any
        ) -> TelegramDeliveryResult:
            sent.append(url)
            return TelegramDeliveryResult("delivered", message_id=len(sent), http_status=200)

        def close(self) -> None:
            pass

    sched = Scheduler(cfg, config_manager, db, telegram_bot=FakeBot())  # type: ignore[arg-type]
    d_ok, d_fail, d_unc = sched.process_delivery_queue()
    assert (d_ok, d_fail, d_unc) == (1, 0, 0)
    # Higher priority (302) sent first!
    assert sent == ["https://github.com/secorg/tool-302"]
    assert sched.compute_effective_interval() >= 43200


def test_fluxguard_exports_dashboard_views_and_cli(
    rf_home: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("repoflux.health.check_internet_connectivity", lambda **_kw: False)
    cm = ConfigManager(home=rf_home)
    cfg = cm.load()
    db = Database(cfg.paths.db_file)
    db.initialize()
    db.upsert_repository(
        _sample_repo(601, description="=CMD|calc token GITHUB_TOKEN_WORK=secret123"),
        category="cybersecurity",
    )
    db.update_ranking(601, score=88.0, breakdown={}, viral_score=88.5, viral_tier="High potential")

    # Multi-profile token redaction & CSV formula neutralization.
    rows = db.search_repositories(query="tool-601")
    csv_out = export_history_csv(rows)
    json_out = export_history_json(rows)
    assert "secret123" not in csv_out and "secret123" not in json_out
    assert "'=CMD|calc" in csv_out
    assert "GITHUB_TOKEN_WORK=[REDACTED]" in redact_text("GITHUB_TOKEN_WORK=secret123")
    assert "Daily Summary Report" in build_daily_report(db)

    # FluxGuard inspection + safe fixes.
    fg = FluxGuard(cfg, db)
    rep = fg.inspect(deep=False, attempt_recovery=False)
    assert rep.overall in {"ok", "warn", "fail"}
    fixes = fg.run_safe_fixes(yes=True)
    assert any(f["action"] == "SQLite integrity check" for f in fixes)

    # Dashboard 5 views render cleanly.
    snap = collect_status_snapshot(cfg, db)
    for view in ("overview", "discovery", "telegram", "system", "ranking"):
        assert build_dashboard_renderable(snap, view=view) is not None

    # Discovery V2 builds windowed queries & excludes disabled ai-tools by default.
    class EmptyGH:
        authenticated = True
        rate_limits: dict[str, Any] = {}

        def search_repositories(self, *_a: Any, **_kw: Any) -> list[dict[str, Any]]:
            return []

    eng = DiscoveryEngine(cfg, db, EmptyGH())  # type: ignore[arg-type]
    plan = eng.build_queries(
        cfg.categories_registry.load_enabled(),
        modes_override=["trending"],
        windows_override=["6h", "48h"],
    )
    assert {m for m, _, _, _ in plan} == {"trending:6h", "trending:48h"}
    db.close()

    # CLI v1.1.0 smoke commands.
    for argv in (
        ["--home", str(rf_home), "--quiet", "mode", "active"],
        ["--home", str(rf_home), "--quiet", "mode"],
        ["--home", str(rf_home), "--quiet", "rank", "--json"],
        ["--home", str(rf_home), "--quiet", "watchlist", "add", "developer", "octocat"],
        ["--home", str(rf_home), "--quiet", "watchlist", "list", "--json"],
        ["--home", str(rf_home), "--quiet", "favorites", "add", "601"],
        ["--home", str(rf_home), "--quiet", "favorites", "list", "--json"],
        ["--home", str(rf_home), "--quiet", "blocklist", "add", "topic", "spam"],
        ["--home", str(rf_home), "--quiet", "blocklist", "list", "--json"],
        ["--home", str(rf_home), "--quiet", "history", "--today", "--json"],
        ["--home", str(rf_home), "--quiet", "search", "tool-601", "--json"],
        ["--home", str(rf_home), "--quiet", "export", "--format", "csv"],
        ["--home", str(rf_home), "--quiet", "storage", "--json"],
        ["--home", str(rf_home), "--quiet", "github", "status", "--json"],
        ["--home", str(rf_home), "--quiet", "update-history", "--json"],
        ["--home", str(rf_home), "--quiet", "doctor", "--fix", "--yes", "--json"],
        ["--home", str(rf_home), "--quiet", "dashboard", "--once", "--ranking"],
    ):
        rc = main(argv)
        assert rc == 0, f"Command failed ({rc}): {argv}"
        capsys.readouterr()
