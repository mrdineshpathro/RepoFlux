"""Tests for config validation, storage cleanup, backup/restore, service lifecycle, and CLI."""

from __future__ import annotations

import io
import json
import os
import stat
import time
from pathlib import Path

import pytest
from repoflux import get_version
from repoflux.backup import BackupError, create_backup, restore_backup, verify_backup
from repoflux.banner import render_plain_banner
from repoflux.cli import main
from repoflux.config import ConfigError, ConfigManager, RepoFluxConfig, migrate_config_dict
from repoflux.database import Database
from repoflux.discovery import normalize_github_repo
from repoflux.service import ServiceManager
from repoflux.storage import StorageManager

from tests.conftest import make_raw_github_repo, make_test_png


def test_config_validation_env_overrides_and_migration(
    rf_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cm = ConfigManager(home=rf_home)
    cm.ensure_initialized()

    monkeypatch.setenv("REPOFLUX_MINIMUM_STARS", "42")
    monkeypatch.setenv("REPOFLUX_SCREENSHOT_THEME", "light")
    cfg = cm.load()
    assert cfg.discovery["minimum_stars"] == 42
    assert cfg.screenshot["theme"] == "light"
    assert cfg.updates["automatic_install"] is False
    assert cfg.telegram["remote_commands"] is False
    assert cfg.to_safe_dict()["_runtime"]["env_file_present"] is True
    assert "GITHUB_TOKEN" not in json.dumps(cfg.to_safe_dict())

    with pytest.raises(ConfigError):
        cm.set_value("discovery.scan_interval_seconds", "10")
    with pytest.raises(ConfigError):
        cm.set_value("screenshot.theme", "neon")

    migrated, changed = migrate_config_dict({"discovery": {"minimum_stars": 77}})
    assert changed is True
    assert migrated["config_version"] == 2
    assert migrated["discovery"]["minimum_stars"] == 77
    assert migrated["screenshot"]["width"] == 1080


def test_storage_cleanup_preserves_unsent_and_duplicate_history(
    config: RepoFluxConfig, db: Database, tmp_path: Path
) -> None:
    storage = StorageManager(config, db)
    for gid, name in ((1, "old-delivered"), (2, "old-unsent")):
        repo = normalize_github_repo(make_raw_github_repo(gid, owner="alice", name=name))
        assert repo is not None
        db.upsert_repository(repo, category="osint")
        db.select_and_enqueue_screenshot(gid)
        folder = storage.get_repo_folder("alice", name, gid)
        folder.screenshot_path.write_bytes(make_test_png(64, 64))
        storage.write_github_link(folder, repo["url"])
        task = db.claim_next_task("screenshot", "w")
        assert task is not None
        db.complete_screenshot_task(
            task["id"],
            gid,
            folder_path=str(folder.folder),
            screenshot_path=str(folder.screenshot_path),
        )

    # Deliver #1 and backdate it past retention; leave #2 pending.
    dt = db.claim_next_task("delivery", "w")
    assert dt is not None and dt["github_id"] == 1
    db.complete_delivery_task(dt["id"], 1, message_id=10, chat_id="99")
    with db.transaction() as conn:
        conn.execute(
            "UPDATE repositories SET delivered_at = '2020-01-01T00:00:00Z' WHERE github_id = 1"
        )
        conn.execute(
            "UPDATE repositories SET screenshot_captured_at = '2020-01-01T00:00:00Z' WHERE github_id = 2"
        )

    zpath, zcount = storage.export_zip(tmp_path / "export.zip")
    assert zpath.is_file() and zcount == 4

    res = storage.cleanup_old_screenshots(retention_days=30, dry_run=False)
    assert res.screenshots_removed == 1
    assert not (config.paths.repositories_dir / "alice_old-delivered_1" / "screenshot.png").exists()
    # Unsent screenshot MUST NOT be deleted.
    assert (config.paths.repositories_dir / "alice_old-unsent_2" / "screenshot.png").is_file()
    # Duplicate history row for #1 MUST be preserved.
    assert db.get_repository(1) is not None
    assert db.is_duplicate_handled(1) is True


def test_backup_verify_tamper_and_restore(
    config: RepoFluxConfig, config_manager: ConfigManager, db: Database, tmp_path: Path
) -> None:
    repo = normalize_github_repo(make_raw_github_repo(888, owner="carol", name="saved"))
    assert repo is not None
    db.upsert_repository(repo, category="osint")
    bkp = create_backup(config, db, include_secrets=False)
    assert bkp.archive_path.is_file()
    assert stat.S_IMODE(os.stat(bkp.archive_path).st_mode) == 0o600
    assert bkp.includes_secrets is False
    meta = verify_backup(bkp.archive_path)
    assert "data/repoflux.db" in meta["files"]

    # Delete row and restore.
    with db.transaction() as conn:
        conn.execute("DELETE FROM repositories WHERE github_id = 888")
    assert db.get_repository(888) is None
    restore_backup(bkp.archive_path, config, config_manager, db)
    assert db.get_repository(888) is not None

    # Corrupt archive fails verification.
    bad = tmp_path / "bad.tar.gz"
    bad.write_bytes(b"not a tar archive")
    with pytest.raises(Exception):
        verify_backup(bad)
    with pytest.raises(BackupError):
        verify_backup(tmp_path / "missing.tar.gz")


def test_service_background_start_restart_stop_and_boot(
    config: RepoFluxConfig,
    config_manager: ConfigManager,
    db: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config_manager.set_value("updates.automatic_check", "false")
    cfg = config_manager.load()
    svc = ServiceManager(cfg, config_manager, db)

    pid = svc.start_background(skip_initial_scan=True)
    assert pid > 0
    time.sleep(0.4)
    st = svc.status()
    assert st["running"] is True

    new_pid = svc.restart(skip_initial_scan=True)
    assert new_pid != pid
    time.sleep(0.3)
    assert svc.stop() is True
    assert svc.status()["running"] is False

    # Termux:Boot script generation into isolated HOME.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("TERMUX_VERSION", "0.118.1")
    boot_path = svc.enable_boot()
    assert boot_path.is_file()
    assert stat.S_IMODE(os.stat(boot_path).st_mode) == 0o700
    body = boot_path.read_text(encoding="utf-8")
    assert "termux-wake-lock" in body
    assert "boot.log" in body
    assert svc.disable_boot() == [boot_path]


def test_setup_wizard_hides_secrets_and_persists(
    rf_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from repoflux import setup_wizard
    from rich.console import Console

    class DummyGH:
        def __init__(self, **_kw) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_a) -> None:
            pass

        def verify_authentication(self) -> dict:
            return {
                "authenticated": True,
                "login": "dinesh",
                "core_remaining": 4999,
                "core_limit": 5000,
            }

    class DummyTG:
        def __init__(self, *_a, **_kw) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_a) -> None:
            pass

        def verify_bot(self) -> dict:
            return {"username": "PostRepo_bot"}

        def verify_chat(self, _cid: str) -> dict:
            return {"type": "private"}

    monkeypatch.setattr(setup_wizard, "GitHubClient", DummyGH)
    monkeypatch.setattr(setup_wizard, "TelegramBot", DummyTG)

    secrets_iter = iter(
        ["ghp_HiddenWizardSecret1234567890123", "123456789:HiddenTgSecret12345678901234567890"]
    )
    inputs_iter = iter(
        [
            "n",  # auto-detect chat ID
            "555555",  # chat ID
            "",  # keep default categories
            "6h",  # interval
            "10",  # limit
            "dark",  # theme
            "",  # default storage dir
            "n",  # boot startup
            "stable",  # channel
            "y",  # auto check
        ]
    )
    buf = io.StringIO()
    console = Console(file=buf, force_terminal=False, no_color=True)
    cm = ConfigManager(home=rf_home)
    cfg = setup_wizard.run_setup_wizard(
        cm,
        console=console,
        input_fn=lambda _p: next(inputs_iter),
        secret_fn=lambda _p: next(secrets_iter),
    )
    rendered = buf.getvalue()
    assert "HiddenWizardSecret" not in rendered
    assert "HiddenTgSecret" not in rendered
    assert "https://github.com/settings/personal-access-tokens/new" in rendered
    assert "https://t.me/BotFather" in rendered
    assert cfg.credentials.telegram_chat_id == "555555"
    assert stat.S_IMODE(os.stat(cfg.paths.env_file).st_mode) == 0o600


def test_banner_and_cli_commands(
    rf_home: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("repoflux.health.check_internet_connectivity", lambda **_kw: False)
    banner = render_plain_banner()
    assert f"Version {get_version()}" in banner
    assert "Advanced Discovery & Automation Edition" in banner
    assert "Dinesh Pathro" in banner
    assert "Discover. Capture. Deliver. Repeat." in banner
    assert "https://buymeacoffee.com/mrdineshpathro" in banner

    assert main(["--quiet", "version", "--json"]) == 0
    ver_out = json.loads(capsys.readouterr().out)
    assert ver_out["version"] == get_version()

    assert main(["--home", str(rf_home), "--quiet", "status", "--json"]) == 0
    st = json.loads(capsys.readouterr().out)
    assert st["version"] == get_version()
    assert st["categories"]["enabled_count"] == 16

    assert main(["--home", str(rf_home), "--quiet", "status", "--plain"]) == 0
    plain = capsys.readouterr().out
    assert "Pending Delivery Queue" in plain

    assert main(["--home", str(rf_home), "--quiet", "dashboard", "--plain"]) == 0
    capsys.readouterr()

    assert main(["--home", str(rf_home), "--quiet", "pause"]) == 0
    assert main(["--home", str(rf_home), "--quiet", "resume"]) == 0
    assert main(["--home", str(rf_home), "--quiet", "stats", "--json"]) == 0
    capsys.readouterr()

    assert main(["--home", str(rf_home), "--quiet", "categories", "disable", "osint"]) == 0
    assert main(["--home", str(rf_home), "--quiet", "categories", "enable", "osint"]) == 0
    assert (
        main(
            [
                "--home",
                str(rf_home),
                "--quiet",
                "categories",
                "add",
                "custom-ai",
                "--name",
                "Custom",
                "--topics",
                "rust",
            ]
        )
        == 0
    )
    assert (
        main(["--home", str(rf_home), "--quiet", "categories", "remove", "custom-ai", "--yes"]) == 0
    )
    assert main(["--home", str(rf_home), "--quiet", "config", "validate"]) == 0
    assert (
        main(["--home", str(rf_home), "--quiet", "config", "set", "discovery.minimum_stars", "20"])
        == 0
    )
    capsys.readouterr()
    assert (
        main(["--home", str(rf_home), "--quiet", "config", "get", "discovery.minimum_stars"]) == 0
    )
    assert capsys.readouterr().out.strip() == "20"

    assert main(["--home", str(rf_home), "--quiet", "queue", "list"]) == 0
    assert main(["--home", str(rf_home), "--quiet", "logs"]) == 0
    assert main(["--home", str(rf_home), "--quiet", "backup"]) == 0
    assert main(["--home", str(rf_home), "--quiet", "cleanup", "--dry-run"]) == 0
    assert main(["--home", str(rf_home), "--quiet", "uninstall", "--purge-data", "--yes"]) == 0
    assert not rf_home.exists()
