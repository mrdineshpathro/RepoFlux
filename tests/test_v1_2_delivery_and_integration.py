"""Comprehensive v1.2.0 tests for Telegram Smart Folder Delivery V3, migrations, CLI, commands, and Termux policies."""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest
import yaml
from repoflux import BANNER_EDITION, EDITION, get_version
from repoflux.banner import render_plain_banner
from repoflux.capture.capture_resume import recover_interrupted_captures
from repoflux.cli import main as cli_main
from repoflux.config import (
    CURRENT_CONFIG_VERSION,
    ConfigManager,
    RepoFluxConfig,
    migrate_config_dict,
    validate_config,
)
from repoflux.dashboard import build_dashboard_renderable
from repoflux.database import PIPELINE_STAGES, Database
from repoflux.delivery.delivery_queue import DeliveryQueueManager
from repoflux.delivery.telegram_sender import SmartTelegramSender
from repoflux.delivery.upload_resume import build_delivery_plan
from repoflux.fluxguard import FluxGuard
from repoflux.health import collect_status_snapshot
from repoflux.migrations import LATEST_SCHEMA_VERSION, _migration_001_initial, _migration_002_v1_1_0
from repoflux.packaging.folder_manager import FolderManager
from repoflux.packaging.zip_builder import ZipBuilder
from repoflux.scheduler import Scheduler
from repoflux.telegram_bot import TelegramDeliveryResult
from repoflux.telegram_commands import SUPPORTED_COMMANDS, TelegramCommandHandler

from tests.test_v1_2_capture_and_packaging import _write_varied_png


def _seed_repo(db: Database, github_id: int = 301, full_name: str = "alice/demo") -> None:
    owner, name = full_name.split("/", 1)
    db.upsert_repository(
        {
            "github_id": github_id,
            "full_name": full_name,
            "owner": owner,
            "name": name,
            "url": f"https://github.com/{full_name}",
            "description": "Demo repo",
            "stars": 150,
            "forks": 10,
            "open_issues": 2,
            "watchers": 150,
            "size_kb": 120,
            "is_fork": False,
            "is_archived": False,
            "is_disabled": False,
            "repo_created_at": "2026-01-01T00:00:00Z",
            "repo_updated_at": "2026-12-01T00:00:00Z",
            "repo_pushed_at": "2026-12-01T00:00:00Z",
        },
        category="cybersecurity",
    )


class _MockTelegramV3Bot:
    def __init__(
        self, *, fail_on_call: int | None = None, uncertain_on_call: int | None = None
    ) -> None:
        self.chat_id = "987654321"
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._fail_on = fail_on_call
        self._uncertain_on = uncertain_on_call
        self._next_mid = 100

    def _next_result(self, *, count: int = 1, nbytes: int = 10) -> TelegramDeliveryResult:
        idx = len(self.calls)
        if self._uncertain_on == idx:
            return TelegramDeliveryResult(
                outcome="uncertain", retryable=False, error="Read timeout after upload"
            )
        if self._fail_on == idx:
            return TelegramDeliveryResult(
                outcome="failed", retryable=True, http_status=503, error="Temporary 503"
            )
        ids = tuple(range(self._next_mid, self._next_mid + count))
        self._next_mid += count
        return TelegramDeliveryResult(
            outcome="delivered",
            message_id=ids[0],
            message_ids=ids if count > 1 else (),
            http_status=200,
            retryable=False,
            bytes_sent=nbytes,
        )

    def send_repository_link(self, url: str, **kw: Any) -> TelegramDeliveryResult:
        self.calls.append(("link", {"url": url, **kw}))
        return self._next_result(nbytes=len(url))

    def send_document(self, path: Path | str, **kw: Any) -> TelegramDeliveryResult:
        self.calls.append(("document", {"name": Path(path).name, **kw}))
        return self._next_result(nbytes=Path(path).stat().st_size)

    def send_media_group(self, paths: list[Path | str], **kw: Any) -> TelegramDeliveryResult:
        self.calls.append(("media_group", {"names": [Path(p).name for p in paths], **kw}))
        return self._next_result(
            count=len(paths), nbytes=sum(Path(p).stat().st_size for p in paths)
        )

    def send_text(self, chat_id: str, text: str, **_kw: Any) -> dict[str, Any]:
        self.calls.append(("text", {"chat_id": chat_id, "text": text}))
        self._next_mid += 1
        return {"message_id": self._next_mid - 1}

    def close(self) -> None:
        return None

    def __enter__(self) -> _MockTelegramV3Bot:
        return self

    def __exit__(self, *args: Any) -> None:
        return None


def _build_demo_package(
    config: RepoFluxConfig, db: Database, gid: int = 301, slug: str = "alice/demo"
):
    _seed_repo(db, gid, slug)
    owner, name = slug.split("/", 1)
    fm = FolderManager(config.paths.repositories_dir, date_wise=True)
    rf = fm.resolve_folder(owner, name, gid, create=True)
    fm.write_github_link(rf, f"https://github.com/{slug}")
    _write_varied_png(rf.full_screenshot_file, 200, 300, seed=1)
    for i in range(1, 4):
        _write_varied_png(rf.screenshots_dir / f"screenshot_{i:03d}.png", 200, 300, seed=i + 5)
    pkg = ZipBuilder(config, db=db).build_package(rf, github_id=gid, full_name=slug)
    assert pkg.success is True
    return rf, pkg


def test_telegram_v3_folder_delivery_link_only_and_reply(
    config: RepoFluxConfig, db: Database
) -> None:
    rf, pkg = _build_demo_package(config, db, 301, "alice/demo")
    bot = _MockTelegramV3Bot()
    sender = SmartTelegramSender(config, bot, db=db, sleep_fn=lambda _s: None)
    res = sender.deliver_repository(
        github_id=301,
        repo_url="https://github.com/alice/demo",
        folder=rf,
        parts=pkg.parts,
        package_id=pkg.package_id,
        delivery_mode="folder",
        chat_id="987654321",
    )
    assert res.success is True
    assert len(bot.calls) == 2
    # Msg 1: canonical URL only, no generated caption/metadata.
    assert bot.calls[0][0] == "link"
    assert bot.calls[0][1]["url"] == "https://github.com/alice/demo"
    # Msg 2: ZIP document replying to Msg 1.
    assert bot.calls[1][0] == "document"
    assert bot.calls[1][1]["name"] == f"{rf.folder_name}.zip"
    assert bot.calls[1][1]["reply_to_message_id"] == res.link_message_id
    assert db.get_repository(301)["pipeline_stage"] == "fully_delivered"


def test_telegram_v3_all_delivery_modes(config: RepoFluxConfig, db: Database) -> None:
    rf, pkg = _build_demo_package(config, db, 302, "alice/modes")
    url = "https://github.com/alice/modes"
    assert [
        s.component_type
        for s in build_delivery_plan(
            canonical_url=url, delivery_mode="folder", folder=rf, parts=pkg.parts
        )
    ] == ["link", "archive"]
    assert [
        s.component_type
        for s in build_delivery_plan(
            canonical_url=url,
            delivery_mode="folder",
            folder=rf,
            parts=pkg.parts,
            send_preview_media=True,
        )
    ] == ["link", "archive", "preview_group"]
    assert [
        s.component_type
        for s in build_delivery_plan(canonical_url=url, delivery_mode="screenshots", folder=rf)
    ] == ["link", "preview_group"]
    assert [
        s.component_type
        for s in build_delivery_plan(canonical_url=url, delivery_mode="full", folder=rf)
    ] == ["link", "full_image"]
    assert [
        s.component_type
        for s in build_delivery_plan(
            canonical_url=url, delivery_mode="complete", folder=rf, parts=pkg.parts
        )
    ] == ["link", "archive", "full_image", "preview_group"]
    assert [
        s.component_type
        for s in build_delivery_plan(canonical_url=url, delivery_mode="preview", folder=rf)
    ] == ["link", "screenshot"]


def test_telegram_v3_resume_never_duplicates_sent_link_and_handles_uncertain(
    config: RepoFluxConfig, db: Database
) -> None:
    rf, pkg = _build_demo_package(config, db, 303, "alice/resume-repo")
    # Attempt 1: link succeeds (call 1), archive fails with retryable 503 (call 2).
    bot1 = _MockTelegramV3Bot(fail_on_call=2)
    r1 = SmartTelegramSender(config, bot1, db=db, sleep_fn=lambda _s: None).deliver_repository(
        github_id=303,
        repo_url="https://github.com/alice/resume-repo",
        folder=rf,
        parts=pkg.parts,
        package_id=pkg.package_id,
        chat_id="987654321",
    )
    assert r1.success is False
    assert r1.link_message_id == 100
    assert r1.failed_components == ["archive"]

    # Attempt 2: MUST skip link and send ONLY archive replying to original link message 100!
    bot2 = _MockTelegramV3Bot()
    r2 = SmartTelegramSender(config, bot2, db=db, sleep_fn=lambda _s: None).deliver_repository(
        github_id=303,
        repo_url="https://github.com/alice/resume-repo",
        folder=rf,
        parts=pkg.parts,
        package_id=pkg.package_id,
        chat_id="987654321",
    )
    assert r2.success is True
    assert r2.skipped_already_sent == ["link"]
    assert len(bot2.calls) == 1 and bot2.calls[0][0] == "document"
    assert bot2.calls[0][1]["reply_to_message_id"] == 100

    # Uncertain outcome blocks blind auto-resend.
    rf_u, pkg_u = _build_demo_package(config, db, 304, "alice/uncertain-repo")
    bot_u = _MockTelegramV3Bot(uncertain_on_call=2)
    ru = SmartTelegramSender(config, bot_u, db=db, sleep_fn=lambda _s: None).deliver_repository(
        github_id=304,
        repo_url="https://github.com/alice/uncertain-repo",
        folder=rf_u,
        parts=pkg_u.parts,
        package_id=pkg_u.package_id,
        chat_id="987654321",
    )
    assert ru.success is False and ru.delivery_uncertain is True
    assert db.get_repository(304)["pipeline_stage"] == "delivery_uncertain"

    bot_u2 = _MockTelegramV3Bot()
    ru2 = SmartTelegramSender(config, bot_u2, db=db, sleep_fn=lambda _s: None).deliver_repository(
        github_id=304,
        repo_url="https://github.com/alice/uncertain-repo",
        folder=rf_u,
        parts=pkg_u.parts,
        package_id=pkg_u.package_id,
        chat_id="987654321",
    )
    assert ru2.delivery_uncertain is True
    assert len(bot_u2.calls) == 0  # never blindly re-sent!


def test_real_v1_1_0_to_v1_2_0_migration_preserves_delivered_repo(tmp_path: Path) -> None:
    assert CURRENT_CONFIG_VERSION == 4
    assert LATEST_SCHEMA_VERSION == 4
    assert len(PIPELINE_STAGES) == 18

    home = tmp_path / "home"
    (home / "data").mkdir(parents=True)
    db_path = home / "data" / "repoflux.db"
    baseline = Path("/tmp/repoflux-v1.1.0-baseline/home/data/repoflux.db")
    if baseline.is_file():
        shutil.copyfile(baseline, db_path)
    else:
        conn = sqlite3.connect(str(db_path))
        _migration_001_initial(conn)
        _migration_002_v1_1_0(conn)
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT INTO schema_migrations VALUES (1, 'initial_schema', '2026-12-10T00:00:00Z')"
        )
        conn.execute("INSERT INTO schema_migrations VALUES (2, 'v1_1_0', '2026-12-12T00:00:00Z')")
        conn.execute(
            """
            INSERT INTO repositories (
                github_id, full_name, owner, name, url, stars, forks, open_issues, watchers,
                size_kb, is_fork, is_archived, is_disabled, discovery_category, discovery_mode,
                discovered_at, first_seen_at, last_seen_at, selected, screenshot_status,
                delivery_status, telegram_message_id, telegram_chat_id, delivered_at
            ) VALUES (515151, 'v11org/v11-tool', 'v11org', 'v11-tool',
                      'https://github.com/v11org/v11-tool', 250, 12, 3, 250, 90,
                      0, 0, 0, 'cybersecurity', 'category',
                      '2026-12-12T00:00:00Z', '2026-12-12T00:00:00Z', '2026-12-12T00:00:00Z',
                      1, 'captured', 'delivered', 888, '12345', '2026-12-12T00:05:00Z')
            """
        )
        conn.commit()
        conn.close()

    db = Database(db_path)
    applied = db.initialize(backup_before_migration=True)
    assert applied == [3, 4]
    repo = db.get_repository(515151)
    assert repo is not None
    assert repo["delivery_status"] == "delivered"
    assert repo["pipeline_stage"] == "fully_delivered"
    assert repo["link_message_id"] == 888
    assert db.is_duplicate_handled(515151) is True

    # Config v2 -> v3 preserves user values and carries wifi_only / charging_only.
    migrated, changed = migrate_config_dict(
        {
            "config_version": 2,
            "discovery": {"minimum_stars": 99},
            "performance": {"wifi_only": True, "charging_only": True},
        }
    )
    assert changed is True and migrated["config_version"] == 4
    assert migrated["discovery"]["minimum_stars"] == 99
    assert migrated["performance"]["wifi_only_upload"] is True
    assert migrated["performance"]["charging_only_capture"] is True
    validate_config(migrated)


def test_telegram_26_commands_and_strict_arg_validation(
    config: RepoFluxConfig, config_manager: ConfigManager, db: Database
) -> None:
    assert len(SUPPORTED_COMMANDS) == 26
    for cmd in (
        "/capturemode",
        "/deliverymode",
        "/screenshots",
        "/packages",
        "/failed",
        "/retry",
        "/storage",
    ):
        assert cmd in SUPPORTED_COMMANDS

    handler = TelegramCommandHandler(config, config_manager, db)
    assert "combined" in handler.dispatch("/capturemode")
    assert "vertical" in handler.dispatch("/capturemode", "vertical")
    assert "Invalid" in handler.dispatch("/capturemode", "rm -rf /")
    assert "folder" in handler.dispatch("/deliverymode")
    assert "complete" in handler.dispatch("/deliverymode", "complete")
    assert "Invalid" in handler.dispatch("/deliverymode", "evil")
    assert "Invalid argument" in handler.dispatch("/retry", "123; ls")
    assert "Packages:" in handler.dispatch("/storage")
    assert "No repository ZIP packages" in handler.dispatch("/packages")
    assert "Screenshots on disk" in handler.dispatch("/screenshots")
    assert "No failed" in handler.dispatch("/failed")


def test_cli_v1_2_commands_local_only_default_and_dashboard_views(
    rf_home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert get_version() == "1.3.0"
    assert "Professional Web Dashboard" in EDITION
    assert BANNER_EDITION in render_plain_banner()

    # capture-mode & delivery-mode
    assert cli_main(["--home", str(rf_home), "--quiet", "capture-mode", "full", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["capture_mode"] == "full"
    assert cli_main(["--home", str(rf_home), "--quiet", "delivery-mode", "preview", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["delivery_mode"] == "preview"
    # Restore defaults.
    assert cli_main(["--home", str(rf_home), "--quiet", "capture-mode", "combined"]) == 0
    assert cli_main(["--home", str(rf_home), "--quiet", "delivery-mode", "folder"]) == 0
    capsys.readouterr()

    # doctor --browser returns clean JSON with ready boolean.
    rc = cli_main(["--home", str(rf_home), "--quiet", "doctor", "--browser", "--quick", "--json"])
    diag = json.loads(capsys.readouterr().out)
    assert rc in {0, 5}
    assert "capture_mode" in diag

    # packages rebuild & verify + screenshots list/validate + queue failed + storage + dashboard views
    cm = ConfigManager(home=rf_home)
    cfg = cm.load()
    db = Database(cfg.paths.db_file)
    db.initialize()
    rf, _ = _build_demo_package(cfg, db, 401, "alice/cli-demo")

    assert cli_main(["--home", str(rf_home), "--quiet", "packages", "list", "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)) >= 1
    assert cli_main(["--home", str(rf_home), "--quiet", "packages", "verify", "401", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["valid"] is True
    assert (
        cli_main(["--home", str(rf_home), "--quiet", "packages", "rebuild", "401", "--json"]) == 0
    )
    assert json.loads(capsys.readouterr().out)["success"] is True
    assert cli_main(["--home", str(rf_home), "--quiet", "screenshots", "list", "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)["folders"]) >= 1
    assert cli_main(["--home", str(rf_home), "--quiet", "queue", "failed", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == []
    assert cli_main(["--home", str(rf_home), "--quiet", "storage", "--json"]) == 0
    st_json = json.loads(capsys.readouterr().out)
    assert st_json["packages_zip_count"] >= 1

    # Manual capture is local-only by default (does NOT invoke TelegramBot when --send omitted).
    sent_flag = {"called": False}

    class _NoSendBot:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            sent_flag["called"] = True

    monkeypatch.setattr("repoflux.telegram_bot.TelegramBot", _NoSendBot)

    from repoflux.capture.capture_manager import CaptureBundleResult

    def _fake_cap(self: Any, url: str, dest: Any, **_kw: Any) -> CaptureBundleResult:
        _write_varied_png(Path(dest) / "full_repository.png", 200, 300, seed=7)
        return CaptureBundleResult(
            True,
            url,
            "full",
            Path(dest),
            full_screenshot_path=Path(dest) / "full_repository.png",
            validation_passed=True,
        )

    monkeypatch.setattr(
        "repoflux.capture.capture_manager.CaptureManager.capture_repository", _fake_cap
    )
    assert (
        cli_main(
            [
                "--home",
                str(rf_home),
                "--quiet",
                "capture",
                "--url",
                "https://github.com/alice/manual",
                "--full",
                "--json",
            ]
        )
        == 0
    )
    cap_out = json.loads(capsys.readouterr().out)
    assert cap_out["capture"]["success"] is True
    assert cap_out["delivery"] is None
    assert sent_flag["called"] is False

    # Dashboard views render without errors.
    snap = collect_status_snapshot(cfg, db, check_network=False)
    for view in ("overview", "capture", "packages", "telegram", "system", "discovery", "ranking"):
        renderable = build_dashboard_renderable(snap, view=view)
        assert renderable is not None


def test_termux_policies_fluxguard_recovery_and_config_example(
    config: RepoFluxConfig,
    config_manager: ConfigManager,
    db: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # config.example.yaml matches schema & validates cleanly.
    ex = yaml.safe_load(Path("config.example.yaml").read_text(encoding="utf-8"))
    assert ex["config_version"] == 4
    validate_config(ex)

    # Termux charging_only_capture & wifi_only_upload policies.
    config.performance["charging_only_capture"] = True
    config.performance["wifi_only_upload"] = True
    from repoflux.platform_env import BatteryStatus

    monkeypatch.setattr(
        "repoflux.platform_env.get_battery_status",
        lambda: BatteryStatus(
            available=True, percentage=50, status="DISCHARGING", plugged="UNPLUGGED", source="test"
        ),
    )
    monkeypatch.setattr("repoflux.platform_env.is_on_wifi", lambda: False)
    sched = Scheduler(config, config_manager, db)
    assert "charging_only_capture" in (sched._should_defer_screenshots(trigger="scheduled") or "")
    assert "wifi_only_upload" in (sched._should_defer_uploads(trigger="scheduled") or "")
    assert sched._should_defer_screenshots(trigger="manual") is None

    # FluxGuard cleans orphaned temp ZIPs & recovers interrupted captures without deleting checkpoints.
    config.paths.packages_dir.mkdir(parents=True, exist_ok=True)
    orphan = config.paths.packages_dir / ".broken.zip.tmp.99999"
    orphan.write_bytes(b"partial")
    jid = db.create_capture_job(
        github_id=900, full_name="a/b", url="https://github.com/a/b", capture_mode="combined"
    )
    with db.transaction() as conn:
        conn.execute(
            "UPDATE capture_jobs SET status='in_progress', updated_at='2020-01-01T00:00:00Z' WHERE id=?",
            (jid,),
        )
    rec = recover_interrupted_captures(db, stale_seconds=60)
    assert rec["interrupted_jobs_recovered"] == 1
    assert db.get_capture_job(jid)["status"] == "interrupted"

    monkeypatch.setattr("repoflux.health.check_internet_connectivity", lambda **_kw: False)
    fg = FluxGuard(config, db)
    fg.inspect(deep=False, attempt_recovery=True)
    assert not orphan.exists()

    # DeliveryQueueManager requeues failed items (skipping delivered/uncertain).
    _seed_repo(db, 901, "alice/fail")
    with db.transaction() as conn:
        conn.execute(
            "UPDATE repositories SET delivery_status='failed', pipeline_stage='failed' WHERE github_id=901"
        )
    qm = DeliveryQueueManager(config, db)
    assert len(qm.list_failed()) >= 1
    assert qm.requeue_failed(github_id=901) == 1


def test_scheduler_v3_end_to_end_and_manual_capture_dedup(
    config: RepoFluxConfig,
    config_manager: ConfigManager,
    db: Database,
    rf_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _seed_repo(db, 601, "alice/e2e-v3")
    db.enqueue_task(601, "screenshot")

    from repoflux.capture.capture_manager import CaptureBundleResult
    from repoflux.capture.vertical_split import SliceInfo

    class _StubCapMgr:
        def capture_repository(self, url: str, dest: Any, **_kw: Any) -> CaptureBundleResult:
            d = Path(dest)
            (d / "screenshots").mkdir(parents=True, exist_ok=True)
            fp = _write_varied_png(d / "full_repository.png", 200, 500, seed=11)
            s1 = _write_varied_png(d / "screenshots" / "screenshot_001.png", 200, 300, seed=12)
            s2 = _write_varied_png(d / "screenshots" / "screenshot_002.png", 200, 300, seed=13)
            return CaptureBundleResult(
                True,
                url,
                "combined",
                d,
                full_screenshot_path=fp,
                screenshots_dir=d / "screenshots",
                slices=[
                    SliceInfo(1, s1, 200, 300, 0, 300, 0, 0, s1.stat().st_size),
                    SliceInfo(2, s2, 200, 300, 200, 300, 100, 0, s2.stat().st_size),
                ],
                validation_passed=True,
                backend="stub-v3",
            )

    bot = _MockTelegramV3Bot()
    sched = Scheduler(
        config,
        config_manager,
        db,
        capture_manager=_StubCapMgr(),
        telegram_bot=bot,  # type: ignore[arg-type]
        sleep_fn=lambda _s: None,
    )
    cap_ok, cap_fail = sched.process_screenshot_queue()
    assert (cap_ok, cap_fail) == (1, 0)
    del_ok, del_fail, del_unc = sched.process_delivery_queue()
    assert (del_ok, del_fail, del_unc) == (1, 0, 0)
    assert len(bot.calls) == 2
    assert bot.calls[0][0] == "link" and bot.calls[1][0] == "document"
    row = db.get_repository(601)
    assert row is not None and row["delivery_status"] == "delivered"
    assert row["pipeline_stage"] == "fully_delivered"

    # Manual CLI capture rejects private/non-GitHub URLs.
    assert (
        cli_main(["--home", str(rf_home), "--quiet", "capture", "--url", "http://127.0.0.1/a/b"])
        == 2
    )
    capsys.readouterr()

    # Manual CLI capture --send respects dedup unless --resend is supplied.
    monkeypatch.setattr(
        "repoflux.capture.capture_manager.CaptureManager.capture_repository",
        lambda self, url, dest, **_kw: _StubCapMgr().capture_repository(url, dest),
    )
    sent_bots: list[_MockTelegramV3Bot] = []

    def _bot_factory(*_a: Any, **_kw: Any) -> _MockTelegramV3Bot:
        b = _MockTelegramV3Bot()
        sent_bots.append(b)
        return b

    monkeypatch.setattr("repoflux.telegram_bot.TelegramBot", _bot_factory)
    assert (
        cli_main(
            [
                "--home",
                str(rf_home),
                "--quiet",
                "capture",
                "--url",
                "https://github.com/alice/e2e-v3",
                "--send",
                "--json",
            ]
        )
        == 0
    )
    out = json.loads(capsys.readouterr().out)
    assert out.get("skipped_duplicate") is True
    assert len(sent_bots) == 0

    assert (
        cli_main(
            [
                "--home",
                str(rf_home),
                "--quiet",
                "capture",
                "--url",
                "https://github.com/alice/e2e-v3",
                "--send",
                "--resend",
                "--json",
            ]
        )
        == 0
    )
    out2 = json.loads(capsys.readouterr().out)
    assert out2["delivery"]["success"] is True
    assert len(sent_bots) == 1


def test_date_wise_storage_export_and_backup_roundtrip(tmp_path: Path) -> None:
    import zipfile

    from repoflux.backup import create_backup, restore_backup
    from repoflux.config import ConfigManager
    from repoflux.database import Database
    from repoflux.storage import StorageManager

    home = tmp_path / "rf"
    cm = ConfigManager(home=home)
    cfg = cm.load()
    db = Database(cfg.paths.db_file)
    db.initialize()

    delivered_dir = cfg.paths.repositories_dir / "2026-12-16" / "alice_dated_701"
    (delivered_dir / "screenshots").mkdir(parents=True)
    (delivered_dir / "github_link.txt").write_text(
        "https://github.com/alice/dated\n", encoding="utf-8"
    )
    (delivered_dir / "full_repository.png").write_bytes(b"\x89PNG\r\n\x1a\nfull")
    (delivered_dir / "screenshots" / "screenshot_001.png").write_bytes(b"\x89PNG\r\n\x1a\ns1")
    (delivered_dir / ".env").write_text("SECRET=1\n", encoding="utf-8")

    pending_dir = cfg.paths.repositories_dir / "2026-12-16" / "bob_unsent_702"
    pending_dir.mkdir(parents=True)
    (pending_dir / "github_link.txt").write_text(
        "https://github.com/bob/unsent\n", encoding="utf-8"
    )

    db.upsert_repository(
        {
            "github_id": 701,
            "owner": "alice",
            "name": "dated",
            "full_name": "alice/dated",
            "url": "https://github.com/alice/dated",
            "html_url": "https://github.com/alice/dated",
            "canonical_url": "https://github.com/alice/dated",
        },
        category="ai",
    )
    db.upsert_repository(
        {
            "github_id": 702,
            "owner": "bob",
            "name": "unsent",
            "full_name": "bob/unsent",
            "url": "https://github.com/bob/unsent",
            "html_url": "https://github.com/bob/unsent",
            "canonical_url": "https://github.com/bob/unsent",
        },
        category="ai",
    )
    with db.transaction() as conn:
        conn.execute(
            "UPDATE repositories SET delivery_status='delivered', folder_path=? WHERE github_id=701",
            (str(delivered_dir),),
        )
        conn.execute(
            "UPDATE repositories SET delivery_status='pending', folder_path=? WHERE github_id=702",
            (str(pending_dir),),
        )

    sm = StorageManager(cfg, db=db)
    zip_out, count = sm.export_zip(tmp_path / "export.zip", only_delivered=True)
    assert count == 3
    with zipfile.ZipFile(zip_out) as zf:
        names = set(zf.namelist())
        assert "repositories/2026-12-16/alice_dated_701/github_link.txt" in names
        assert "repositories/2026-12-16/alice_dated_701/full_repository.png" in names
        assert "repositories/2026-12-16/alice_dated_701/screenshots/screenshot_001.png" in names
        assert not any(".env" in n or "unsent" in n for n in names)
        assert (
            zf.getinfo("repositories/2026-12-16/alice_dated_701/full_repository.png").compress_type
            == zipfile.ZIP_STORED
        )

    backup_info = create_backup(cfg, db, include_screenshots=True)
    restored_home = tmp_path / "rf_restored"
    rcm = ConfigManager(home=restored_home)
    rcfg = rcm.load()
    rdb = Database(rcfg.paths.db_file)
    rdb.initialize()
    restore_backup(backup_info.archive_path, rcfg, rcm, rdb)
    assert (
        restored_home
        / "repositories"
        / "2026-12-16"
        / "alice_dated_701"
        / "screenshots"
        / "screenshot_001.png"
    ).read_bytes() == b"\x89PNG\r\n\x1a\ns1"
    assert not (restored_home / "repositories" / "2026-12-16" / "alice_dated_701" / ".env").exists()
