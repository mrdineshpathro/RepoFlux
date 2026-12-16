"""Tests for end-to-end scheduler pipeline, queue persistence, and recovery."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from repoflux.config import ConfigManager, RepoFluxConfig
from repoflux.database import Database
from repoflux.scheduler import Scheduler
from repoflux.screenshot import ScreenshotResult
from repoflux.telegram_bot import TelegramDeliveryResult

from tests.conftest import make_raw_github_repo, make_test_png


class StubGH:
    authenticated = True

    def __init__(self, items: list[dict[str, Any]]) -> None:
        self._items = items

    def search_repositories(self, _q: str, **_kw: Any) -> list[dict[str, Any]]:
        return list(self._items)

    def get_latest_release(self, _o: str, _r: str) -> None:
        return None


class StubShot:
    def __init__(self, fail_first: bool = False) -> None:
        self.fail_first = fail_first
        self.calls = 0

    def capture(self, _url: str, output_path: Path | str, **_kw: Any) -> ScreenshotResult:
        self.calls += 1
        if self.fail_first and self.calls == 1:
            return ScreenshotResult(False, error="temporary browser glitch", retryable=True)
        dest = Path(output_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(make_test_png(120, 200))
        return ScreenshotResult(
            True, path=dest, backend="mock", width=1080, height=1920, size_bytes=dest.stat().st_size
        )


class StubBot:
    def __init__(self, outcome: str = "delivered") -> None:
        self.outcome = outcome
        self.sent: list[tuple[str, str, str]] = []

    def send_repository(
        self, chat_id: str, screenshot_path: str, repo_url: str, **_kw: Any
    ) -> TelegramDeliveryResult:
        self.sent.append((str(chat_id), str(screenshot_path), repo_url))
        if self.outcome == "delivered":
            return TelegramDeliveryResult(
                "delivered", message_id=900 + len(self.sent), http_status=200, retryable=False
            )
        if self.outcome == "uncertain":
            return TelegramDeliveryResult("uncertain", error="read timeout", retryable=False)
        if self.outcome == "rate_limited":
            return TelegramDeliveryResult("rate_limited", retry_after=15, retryable=True)
        return TelegramDeliveryResult("failed", error="offline", retryable=True)


def test_full_scan_pipeline_and_folder_structure(
    config: RepoFluxConfig, config_manager: ConfigManager, db: Database
) -> None:
    config.discovery["modes"] = ["daily_trending"]
    config.telegram["delivery_delay_seconds"] = 0
    gh = StubGH([make_raw_github_repo(123456, owner="alice", name="cool-repo", stars=300)])
    shot = StubShot()
    bot = StubBot("delivered")

    sched = Scheduler(
        config,
        config_manager,
        db,
        github=gh,  # type: ignore[arg-type]
        screenshot_engine=shot,  # type: ignore[arg-type]
        telegram_bot=bot,  # type: ignore[arg-type]
        connectivity_check=lambda: True,
        sleep_fn=lambda _: None,
    )
    summary = sched.run_scan(trigger="manual", max_repositories=5)
    assert summary.status == "completed"
    assert summary.selected == 1
    assert summary.screenshots_captured == 1
    assert summary.delivered == 1

    folder = config.paths.repositories_dir / "alice_cool-repo_123456"
    assert (folder / "screenshot.png").is_file()
    assert (folder / "github_link.txt").read_text(
        encoding="utf-8"
    ) == "https://github.com/alice/cool-repo\n"
    assert len(bot.sent) == 1

    # Second scan must skip already-delivered repository (duplicate prevention).
    summary2 = sched.run_scan(trigger="manual", max_repositories=5)
    assert summary2.duplicates_skipped == 1
    assert summary2.selected == 0
    assert len(bot.sent) == 1


def test_offline_and_uncertain_delivery_persistence(
    config: RepoFluxConfig, config_manager: ConfigManager, db: Database
) -> None:
    config.discovery["modes"] = ["daily_trending"]
    config.telegram["delivery_delay_seconds"] = 0
    gh = StubGH([make_raw_github_repo(555, owner="bob", name="net-tool", stars=100)])

    offline_sched = Scheduler(
        config,
        config_manager,
        db,
        github=gh,
        screenshot_engine=StubShot(),
        telegram_bot=StubBot(),
        connectivity_check=lambda: False,  # type: ignore[arg-type]
    )
    off = offline_sched.run_scan()
    assert off.status == "offline"

    # Now online, screenshot succeeds, Telegram returns uncertain -> must NOT resend on next queue drain.
    bot_unc = StubBot("uncertain")
    sched = Scheduler(
        config,
        config_manager,
        db,
        github=gh,
        screenshot_engine=StubShot(),
        telegram_bot=bot_unc,
        connectivity_check=lambda: True,
        sleep_fn=lambda _: None,  # type: ignore[arg-type]
    )
    res = sched.run_scan()
    assert res.delivery_uncertain == 1
    assert len(bot_unc.sent) == 1

    # Re-create scheduler instance (simulating restart) and try draining queue.
    sched2 = Scheduler(
        config,
        config_manager,
        db,
        github=gh,
        screenshot_engine=StubShot(),
        telegram_bot=bot_unc,
        connectivity_check=lambda: True,
        sleep_fn=lambda _: None,  # type: ignore[arg-type]
    )
    d_ok, d_fail, d_unc = sched2.process_delivery_queue()
    assert (d_ok, d_fail, d_unc) == (0, 0, 0)
    assert len(bot_unc.sent) == 1


def test_scheduler_persists_next_scan_and_respects_pause(
    config: RepoFluxConfig, config_manager: ConfigManager, db: Database
) -> None:
    config.updates["automatic_check"] = False
    db.set_state("paused", "true")
    stop = threading.Event()
    sched = Scheduler(
        config, config_manager, db, github=StubGH([]), connectivity_check=lambda: True
    )  # type: ignore[arg-type]
    t = threading.Thread(target=sched.run_forever, args=(stop,), daemon=True)
    t.start()
    stop.set()
    t.join(timeout=3)
    assert db.get_state("next_scan_at") is not None
    assert db.get_state("last_scan_at") is None
